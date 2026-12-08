"""OAuth 2.1 for the HighFlow MCP server.

Discovery (RFC 9728 protected resource metadata, then RFC 8414 authorization server
metadata), dynamic client registration (RFC 7591), authorization code with PKCE S256,
resource indicators (RFC 8707) and refresh. Public client: no client secret.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import re
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import aiohttp

from .const import CLIENT_NAME, CLIENT_URI, FALLBACK_SCOPES, MINIMAL_SCOPES
from .redact import register_secret
from .storage import JsonStore

_LOGGER = logging.getLogger(__name__)

PENDING_TTL = 15 * 60
REFRESH_MARGIN = 120
_TIMEOUT = aiohttp.ClientTimeout(total=30)


class OAuthError(Exception):
    """Sign-in or token problem with a message that is safe to show in the UI."""


class ReauthRequired(OAuthError):
    """No usable tokens: the user has to sign in again."""


class ScopeRejected(OAuthError):
    """The server rejected the minimal scopes; the next sign-in uses the fallback set."""


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def make_pkce_pair() -> tuple[str, str]:
    verifier = _b64url(secrets.token_bytes(48))
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    return verifier, challenge


def parse_www_authenticate(header: str) -> dict[str, str]:
    return {k.lower(): v for k, v in re.findall(r'(\w+)="([^"]*)"', header or "")}


def _safe_error(payload: Any, fallback: str) -> str:
    if isinstance(payload, dict):
        error = str(payload.get("error") or fallback)[:64]
        description = str(payload.get("error_description") or "")[:200]
        return f"{error}: {description}" if description else error
    return fallback


def is_loopback_or_https(uri: str) -> bool:
    parts = urlsplit(uri)
    if parts.scheme == "https" and parts.hostname:
        return True
    return parts.scheme == "http" and parts.hostname in {"127.0.0.1", "localhost", "::1"}


@dataclass
class PendingAuth:
    state: str
    verifier: str
    redirect_uri: str
    client_id: str
    scope: str
    created: float = field(default_factory=time.time)


class OAuthManager:
    def __init__(self, session: aiohttp.ClientSession, data_dir: Path, mcp_url: str) -> None:
        self._session = session
        self._mcp_url = mcp_url
        self._tokens_store = JsonStore(Path(data_dir) / "tokens.json")
        self._clients_store = JsonStore(Path(data_dir) / "oauth_clients.json")
        self._state_store = JsonStore(Path(data_dir) / "auth_state.json")
        self._pending: dict[str, PendingAuth] = {}
        self._metadata: dict[str, Any] | None = None
        self._resource: str = mcp_url
        self._refresh_lock = asyncio.Lock()
        self.signed_in = asyncio.Event()
        self._tokens = self._tokens_store.load()
        self._auth_state = self._state_store.load() or {}
        if self._tokens:
            register_secret(self._tokens.get("access_token"))
            register_secret(self._tokens.get("refresh_token"))
            if self._tokens.get("access_token"):
                self.signed_in.set()

    @property
    def scope_mode(self) -> str:
        return self._auth_state.get("scope_mode", "minimal")

    @property
    def requested_scope(self) -> str:
        return FALLBACK_SCOPES if self.scope_mode == "fallback" else MINIMAL_SCOPES

    def status(self) -> dict[str, Any]:
        tokens = self._tokens or {}
        return {
            "signed_in": bool(tokens.get("access_token")),
            "granted_scope": tokens.get("scope"),
            "scope_mode": self.scope_mode,
            "scope_note": self._auth_state.get("scope_note"),
            "has_refresh_token": bool(tokens.get("refresh_token")),
            "expires_at": tokens.get("expires_at"),
            "signed_in_at": tokens.get("obtained_at"),
            "pending": len(self._pending),
        }

    def escalate_scope(self, reason: str) -> None:
        if self.scope_mode == "fallback":
            return
        _LOGGER.warning("Minimal scopes were rejected (%s); next sign-in requests %s", reason, FALLBACK_SCOPES)
        self._auth_state.update(
            {
                "scope_mode": "fallback",
                "scope_note": (
                    f"HighFlow rejected the minimal scopes ({reason}). The next sign-in also asks for "
                    "schedules:manage, because the server requires it. The add-on still never calls a "
                    "battery control tool."
                ),
            }
        )
        self._state_store.save(self._auth_state)

    async def discover(self) -> dict[str, Any]:
        if self._metadata:
            return self._metadata
        prm = await self._protected_resource_metadata()
        self._resource = prm.get("resource") or self._mcp_url
        servers = prm.get("authorization_servers") or []
        if not servers:
            raise OAuthError("The MCP server did not name an authorization server")
        issuer = servers[0].rstrip("/")
        metadata = await self._authorization_server_metadata(issuer)
        if "S256" not in (metadata.get("code_challenge_methods_supported") or []):
            raise OAuthError("Authorization server does not support PKCE S256")
        if not metadata.get("registration_endpoint"):
            raise OAuthError("Authorization server does not support dynamic client registration")
        auth_methods = metadata.get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]
        if "none" not in auth_methods:
            raise OAuthError("Authorization server does not accept public clients")
        self._metadata = metadata
        return metadata

    async def _get_json(self, url: str) -> dict[str, Any] | None:
        try:
            async with self._session.get(url, timeout=_TIMEOUT) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json(content_type=None)
                return data if isinstance(data, dict) else None
        except (TimeoutError, aiohttp.ClientError, ValueError):
            return None

    async def _protected_resource_metadata(self) -> dict[str, Any]:
        parts = urlsplit(self._mcp_url)
        origin = f"{parts.scheme}://{parts.netloc}"
        for url in (
            f"{origin}/.well-known/oauth-protected-resource{parts.path.rstrip('/')}",
            f"{origin}/.well-known/oauth-protected-resource",
        ):
            data = await self._get_json(url)
            if data and data.get("authorization_servers"):
                return data
        # Fall back to the resource_metadata URL in the 401 challenge of an unauthenticated ping.
        try:
            async with self._session.post(
                self._mcp_url,
                json={"jsonrpc": "2.0", "id": 0, "method": "ping"},
                headers={"Accept": "application/json, text/event-stream"},
                timeout=_TIMEOUT,
            ) as resp:
                params = parse_www_authenticate(resp.headers.get("WWW-Authenticate", ""))
        except (TimeoutError, aiohttp.ClientError):
            params = {}
        if params.get("resource_metadata"):
            data = await self._get_json(params["resource_metadata"])
            if data and data.get("authorization_servers"):
                return data
        raise OAuthError("Could not discover the MCP server's OAuth metadata")

    async def _authorization_server_metadata(self, issuer: str) -> dict[str, Any]:
        parts = urlsplit(issuer)
        origin = f"{parts.scheme}://{parts.netloc}"
        path = parts.path.rstrip("/")
        candidates = [
            f"{origin}/.well-known/oauth-authorization-server{path}",
            f"{issuer}/.well-known/oauth-authorization-server",
            f"{origin}/.well-known/openid-configuration{path}",
            f"{issuer}/.well-known/openid-configuration",
        ]
        for url in candidates:
            data = await self._get_json(url)
            if data and data.get("authorization_endpoint") and data.get("token_endpoint"):
                if data.get("issuer", issuer).rstrip("/") != issuer:
                    continue
                return data
        raise OAuthError("Could not load the authorization server metadata")

    async def ensure_client(self, redirect_uri: str) -> str:
        metadata = await self.discover()
        clients = self._clients_store.load() or {}
        key = f"{metadata['issuer']}|{redirect_uri}"
        existing = clients.get(key)
        if existing and existing.get("client_id"):
            return existing["client_id"]
        body = {
            "client_name": CLIENT_NAME,
            "client_uri": CLIENT_URI,
            "redirect_uris": [redirect_uri],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
            "scope": self.requested_scope,
        }
        try:
            async with self._session.post(metadata["registration_endpoint"], json=body, timeout=_TIMEOUT) as resp:
                payload = await resp.json(content_type=None)
                if resp.status not in (200, 201) or not isinstance(payload, dict):
                    raise OAuthError(f"Client registration failed: {_safe_error(payload, f'HTTP {resp.status}')}")
        except (TimeoutError, aiohttp.ClientError, ValueError) as err:
            raise OAuthError(f"Client registration failed: {type(err).__name__}") from err
        client_id = payload.get("client_id")
        if not client_id:
            raise OAuthError("Client registration returned no client_id")
        clients[key] = {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "registered_at": int(time.time()),
            "registered_scope": payload.get("scope"),
        }
        self._clients_store.save(clients)
        _LOGGER.info("Registered OAuth client with HighFlow")
        return client_id

    async def start(self, redirect_uri: str) -> str:
        if not is_loopback_or_https(redirect_uri):
            raise OAuthError("Redirect URI must be https, or http on 127.0.0.1/localhost")
        metadata = await self.discover()
        client_id = await self.ensure_client(redirect_uri)
        now = time.time()
        self._pending = {k: v for k, v in self._pending.items() if now - v.created < PENDING_TTL}
        while len(self._pending) >= 5:
            self._pending.pop(next(iter(self._pending)))
        verifier, challenge = make_pkce_pair()
        state = _b64url(secrets.token_bytes(24))
        register_secret(state)
        scope = self.requested_scope
        self._pending[state] = PendingAuth(state, verifier, redirect_uri, client_id, scope)
        query = {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "scope": scope,
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": self._resource,
        }
        if not client_id or not query["client_id"]:
            raise OAuthError("Client registration produced no client_id; sign-in aborted")
        # Names and sizes only, never values: this shows what the sign-in link carried if HighFlow's
        # page later complains about a missing parameter.
        _LOGGER.info(
            "Built the HighFlow sign-in link (parameters: %s; client_id is %d characters)",
            ", ".join(sorted(query)),
            len(client_id),
        )
        return f"{metadata['authorization_endpoint']}?{urlencode(query)}"

    async def complete(self, callback: str) -> None:
        text = (callback or "").strip()
        if not text:
            raise OAuthError("Paste the full address of the page HighFlow sent you to")
        if "code=" in text or "error=" in text or "state=" in text:
            parts = urlsplit(text)
            query = parts.query if parts.query else text.lstrip("?")
            params = {k: v[0] for k, v in parse_qs(query).items()}
        else:
            params = {"code": text}
        register_secret(params.get("code"))

        if params.get("error") and not params.get("state"):
            # Typically the address of HighFlow's own error page rather than the callback.
            description = (params.get("error_description") or "")[:200]
            raise OAuthError(f"HighFlow returned an error: {params['error'][:64]} {description}".strip())

        now = time.time()
        self._pending = {k: v for k, v in self._pending.items() if now - v.created < PENDING_TTL}
        state = params.get("state")
        if state:
            pending = self._pending.get(state)
            if pending is None:
                raise OAuthError("That sign-in link has expired or was not started here. Click Sign in again.")
        elif len(self._pending) == 1:
            pending = next(iter(self._pending.values()))
        else:
            raise OAuthError("Paste the whole address (including state=...), not just the code")

        metadata = await self.discover()
        issuer = params.get("iss")
        if issuer and issuer.rstrip("/") != str(metadata.get("issuer", "")).rstrip("/"):
            self._pending.pop(pending.state, None)
            raise OAuthError("The response came from an unexpected issuer; sign-in aborted")

        if params.get("error"):
            self._pending.pop(pending.state, None)
            error = params["error"][:64]
            if error == "invalid_scope" and pending.scope == MINIMAL_SCOPES:
                self.escalate_scope("invalid_scope at authorization")
                raise ScopeRejected(
                    "HighFlow rejected the minimal scopes. Click Sign in again to retry with the scope set it requires."
                )
            if error == "access_denied":
                raise OAuthError("Sign-in was cancelled or access was denied")
            description = (params.get("error_description") or "")[:200]
            raise OAuthError(f"HighFlow returned an error: {error} {description}".strip())

        code = params.get("code")
        if not code:
            raise OAuthError("No authorization code found in what you pasted")

        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": pending.redirect_uri,
            "client_id": pending.client_id,
            "code_verifier": pending.verifier,
            "resource": self._resource,
        }
        self._pending.pop(pending.state, None)
        payload = await self._token_request(metadata["token_endpoint"], form)
        self._store_tokens(payload, pending.client_id, previous_refresh=None)
        _LOGGER.info("Signed in to HighFlow (granted scope: %s)", self._tokens.get("scope") if self._tokens else None)

    async def _token_request(self, endpoint: str, form: dict[str, str]) -> dict[str, Any]:
        try:
            async with self._session.post(
                endpoint,
                data=form,
                headers={"Accept": "application/json"},
                timeout=_TIMEOUT,
            ) as resp:
                try:
                    payload = await resp.json(content_type=None)
                except ValueError:
                    payload = None
                if resp.status != 200 or not isinstance(payload, dict) or not payload.get("access_token"):
                    error = payload.get("error") if isinstance(payload, dict) else None
                    if error == "invalid_scope" and form.get("grant_type") == "authorization_code":
                        self.escalate_scope("invalid_scope at token exchange")
                        raise ScopeRejected("HighFlow rejected the minimal scopes. Click Sign in again to retry.")
                    if error in {"invalid_grant", "invalid_client", "unauthorized_client"}:
                        raise ReauthRequired(f"HighFlow refused the token request ({error}); please sign in again")
                    raise OAuthError(f"Token request failed: {_safe_error(payload, f'HTTP {resp.status}')}")
                return payload
        except (TimeoutError, aiohttp.ClientError) as err:
            raise OAuthError(f"Token request failed: {type(err).__name__}") from err

    def _store_tokens(self, payload: dict[str, Any], client_id: str, previous_refresh: str | None) -> None:
        access = payload["access_token"]
        refresh = payload.get("refresh_token") or previous_refresh
        register_secret(access)
        register_secret(refresh)
        expires_in = payload.get("expires_in")
        try:
            expires_at = int(time.time() + float(expires_in)) if expires_in is not None else None
        except (TypeError, ValueError):
            expires_at = None
        obtained = (self._tokens or {}).get("obtained_at") if previous_refresh else None
        self._tokens = {
            "access_token": access,
            "refresh_token": refresh,
            "token_type": payload.get("token_type", "Bearer"),
            "expires_at": expires_at,
            "scope": payload.get("scope") or (self._tokens or {}).get("scope") or self.requested_scope,
            "client_id": client_id,
            "obtained_at": obtained or int(time.time()),
            "refreshed_at": int(time.time()),
        }
        self._tokens_store.save(self._tokens)
        self.signed_in.set()

    async def access_token(self) -> str:
        tokens = self._tokens
        if not tokens or not tokens.get("access_token"):
            raise ReauthRequired("Not signed in to HighFlow")
        expires_at = tokens.get("expires_at")
        if expires_at and time.time() > expires_at - REFRESH_MARGIN:
            await self.refresh(stale_token=tokens["access_token"])
            tokens = self._tokens or {}
        return tokens["access_token"]

    async def refresh(self, stale_token: str | None = None) -> None:
        async with self._refresh_lock:
            tokens = self._tokens
            if not tokens:
                raise ReauthRequired("Not signed in to HighFlow")
            if stale_token and tokens.get("access_token") != stale_token:
                return
            refresh_token = tokens.get("refresh_token")
            if not refresh_token:
                self.sign_out(clear_clients=False)
                raise ReauthRequired("HighFlow session expired and no refresh token was issued; please sign in again")
            metadata = await self.discover()
            form = {
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": tokens["client_id"],
                "resource": self._resource,
            }
            try:
                payload = await self._token_request(metadata["token_endpoint"], form)
            except ReauthRequired:
                self.sign_out(clear_clients=False)
                raise
            self._store_tokens(payload, tokens["client_id"], previous_refresh=refresh_token)
            _LOGGER.debug("Refreshed HighFlow access token")

    def sign_out(self, clear_clients: bool = False) -> None:
        self._tokens = None
        self._tokens_store.delete()
        self._pending.clear()
        self.signed_in.clear()
        if clear_clients:
            self._clients_store.delete()
