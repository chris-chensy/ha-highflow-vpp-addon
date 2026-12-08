from __future__ import annotations

import base64
import hashlib
import json
import logging
import stat
import time
from urllib.parse import parse_qs, urlsplit

import pytest

from highflow_vpp.const import FALLBACK_SCOPES, LOOPBACK_REDIRECT_URI, MINIMAL_SCOPES
from highflow_vpp.oauth import OAuthError, OAuthManager, ReauthRequired, ScopeRejected, make_pkce_pair
from highflow_vpp.redact import RedactingFilter

from .conftest import sign_in, simulate_user_consent


def _mode(path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_pkce_pair_is_s256():
    verifier, challenge = make_pkce_pair()
    assert 43 <= len(verifier) <= 128
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    assert challenge == expected


async def test_discovery_follows_protected_resource_metadata(oauth):
    metadata = await oauth.discover()
    assert metadata["issuer"].endswith("/api/auth")
    assert metadata["registration_endpoint"].endswith("/oauth2/register")


async def test_dcr_registers_public_client_once_and_persists(oauth, mock_state, tmp_path, session, mcp_url):
    client_id = await oauth.ensure_client(LOOPBACK_REDIRECT_URI)
    assert mock_state.registrations == 1
    assert mock_state.clients[client_id]["auth"] == "none"
    assert await oauth.ensure_client(LOOPBACK_REDIRECT_URI) == client_id

    clients_file = tmp_path / "oauth_clients.json"
    assert _mode(clients_file) == 0o600
    fresh = OAuthManager(session, tmp_path, mcp_url)
    assert await fresh.ensure_client(LOOPBACK_REDIRECT_URI) == client_id
    assert mock_state.registrations == 1


async def test_start_rejects_non_https_redirect(oauth):
    with pytest.raises(OAuthError):
        await oauth.start("http://homeassistant.local:8100/oauth/callback")


async def test_full_pkce_sign_in_with_pasted_url(oauth, session, mock_state, tmp_path):
    url = await oauth.start(LOOPBACK_REDIRECT_URI)
    query = parse_qs(urlsplit(url).query)
    assert query["code_challenge_method"] == ["S256"]
    assert query["scope"] == [MINIMAL_SCOPES]
    assert "schedules:manage" not in query["scope"][0]
    assert query["resource"][0].endswith("/mcp")

    landed = await simulate_user_consent(session, url)
    assert landed.startswith(LOOPBACK_REDIRECT_URI)
    await oauth.complete(f"  {landed}\n")

    exchange = mock_state.token_requests[-1]
    assert exchange["grant_type"] == "authorization_code"
    assert exchange["code_verifier"]
    assert "client_secret" not in exchange
    assert oauth.signed_in.is_set()
    tokens_file = tmp_path / "tokens.json"
    assert _mode(tokens_file) == 0o600
    saved = json.loads(tokens_file.read_text())
    assert saved["access_token"] in mock_state.access_tokens
    assert saved["scope"] == MINIMAL_SCOPES
    assert oauth.status()["signed_in"] is True


async def test_code_exchange_fails_with_wrong_verifier(oauth, session):
    url = await oauth.start(LOOPBACK_REDIRECT_URI)
    landed = await simulate_user_consent(session, url)
    pending = next(iter(oauth._pending.values()))
    pending.verifier = "x" * 64
    with pytest.raises(OAuthError):
        await oauth.complete(landed)
    assert not oauth.signed_in.is_set()


async def test_state_mismatch_is_rejected(oauth, session):
    url = await oauth.start(LOOPBACK_REDIRECT_URI)
    landed = await simulate_user_consent(session, url)
    tampered = landed.replace("state=", "state=evil")
    with pytest.raises(OAuthError, match="expired or was not started"):
        await oauth.complete(tampered)


async def test_issuer_mismatch_is_rejected(oauth, session):
    url = await oauth.start(LOOPBACK_REDIRECT_URI)
    landed = await simulate_user_consent(session, url)
    params = parse_qs(urlsplit(landed).query)
    forged = f"{LOOPBACK_REDIRECT_URI}?code={params['code'][0]}&state={params['state'][0]}&iss=https://evil.example"
    with pytest.raises(OAuthError, match="unexpected issuer"):
        await oauth.complete(forged)


async def test_bare_code_works_with_a_single_pending_sign_in(oauth, session):
    url = await oauth.start(LOOPBACK_REDIRECT_URI)
    landed = await simulate_user_consent(session, url)
    code = parse_qs(urlsplit(landed).query)["code"][0]
    await oauth.complete(code)
    assert oauth.signed_in.is_set()


async def test_refresh_when_access_token_expires(oauth, session, mock_state, tmp_path):
    await sign_in(oauth, session)
    old = json.loads((tmp_path / "tokens.json").read_text())
    oauth._tokens["expires_at"] = int(time.time()) - 10

    token = await oauth.access_token()

    assert token != old["access_token"]
    assert mock_state.token_requests[-1]["grant_type"] == "refresh_token"
    assert mock_state.token_requests[-1]["resource"].endswith("/mcp")
    new = json.loads((tmp_path / "tokens.json").read_text())
    assert new["refresh_token"] != old["refresh_token"]
    assert new["access_token"] == token
    assert _mode(tmp_path / "tokens.json") == 0o600


async def test_concurrent_refreshes_only_hit_the_server_once(oauth, session, mock_state):
    import asyncio

    await sign_in(oauth, session)
    stale = oauth._tokens["access_token"]
    before = len(mock_state.token_requests)
    await asyncio.gather(*(oauth.refresh(stale_token=stale) for _ in range(5)))
    assert len(mock_state.token_requests) == before + 1


async def test_rejected_refresh_signs_out(oauth, session, mock_state, tmp_path):
    await sign_in(oauth, session)
    mock_state.refresh_tokens.clear()
    with pytest.raises(ReauthRequired):
        await oauth.refresh()
    assert not oauth.signed_in.is_set()
    assert not (tmp_path / "tokens.json").exists()


async def test_minimal_scopes_rejected_falls_back(oauth, session, mock_state, tmp_path):
    mock_state.reject_scopes_without = "schedules:manage"
    url = await oauth.start(LOOPBACK_REDIRECT_URI)
    landed = await simulate_user_consent(session, url)
    with pytest.raises(ScopeRejected):
        await oauth.complete(landed)
    assert oauth.scope_mode == "fallback"
    assert "never calls a battery control tool" in oauth.status()["scope_note"]

    url = await oauth.start(LOOPBACK_REDIRECT_URI)
    assert parse_qs(urlsplit(url).query)["scope"] == [FALLBACK_SCOPES]
    await oauth.complete(await simulate_user_consent(session, url))
    assert oauth.signed_in.is_set()
    assert json.loads((tmp_path / "auth_state.json").read_text())["scope_mode"] == "fallback"


async def test_access_denied_message(oauth, session):
    await oauth.start(LOOPBACK_REDIRECT_URI)
    state = next(iter(oauth._pending))
    with pytest.raises(OAuthError, match="denied"):
        await oauth.complete(f"{LOOPBACK_REDIRECT_URI}?error=access_denied&state={state}")


async def test_tokens_and_codes_never_reach_the_logs(oauth, session, caplog, tmp_path):
    caplog.set_level(logging.DEBUG)
    for handler in logging.getLogger().handlers + [caplog.handler]:
        handler.addFilter(RedactingFilter())
    landed = await sign_in(oauth, session)
    oauth._tokens["expires_at"] = 0
    await oauth.access_token()
    tokens = json.loads((tmp_path / "tokens.json").read_text())
    code = parse_qs(urlsplit(landed).query)["code"][0]
    logging.getLogger("test").info("token %s refresh %s code %s", tokens["access_token"], tokens["refresh_token"], code)
    text = caplog.text
    assert tokens["access_token"] not in text
    assert tokens["refresh_token"] not in text
    assert code not in text


async def test_authorize_link_always_carries_client_id(oauth, mock_state, caplog):
    with caplog.at_level(logging.INFO):
        url = await oauth.start(LOOPBACK_REDIRECT_URI)
    query = parse_qs(urlsplit(url).query)
    (client_id,) = query["client_id"]
    assert client_id and client_id in mock_state.clients
    assert {"response_type", "client_id", "redirect_uri", "scope", "state", "code_challenge", "resource"} <= set(query)
    assert f"client_id is {len(client_id)} characters" in caplog.text
    assert client_id not in caplog.text and query["state"][0] not in caplog.text


async def test_pasting_highflows_error_page_address_explains_it(oauth):
    await oauth.start(LOOPBACK_REDIRECT_URI)
    await oauth.start(LOOPBACK_REDIRECT_URI)
    with pytest.raises(OAuthError, match="invalid_request client_id is required"):
        await oauth.complete(
            "https://api.example.test/api/auth/error?error=invalid_request&error_description=client_id+is+required"
        )
