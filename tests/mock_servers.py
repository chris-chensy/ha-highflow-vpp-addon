"""A mock HighFlow authorization server and MCP server in one aiohttp app.

Modelled on what the real endpoints advertise: RFC 9728 metadata on the MCP host,
RFC 8414 metadata under the issuer path, DCR that only accepts https or loopback
redirect URIs, PKCE S256, rotating refresh tokens and Streamable HTTP MCP.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import secrets
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode, urlsplit

from aiohttp import web

ISSUER_PATH = "/api/auth"
STATION_ID = "station-abc123"

REALTIME = {
    "version": "v1",
    "timestamp": "2026-12-08T12:24:52.966Z",
    "pvActivePower": 1200,
    "loadActivePower": 534,
    "pvDailyEnergy": 40560,
    "pvTotalEnergy": 337830,
    "loadDailyEnergy": 29100,
    "loadTotalEnergy": 269000,
    "inverterTemperature": 37.4,
    "gridFrequency": 50.01,
    "essActivePower": -541,
    "essSoc": 73,
    "essSoh": 100,
    "essVoltage": 53.09,
    "essCurrent": 10.2,
    "batteryTemperature": None,
    "essDailyChargeEnergy": 16700,
    "essDailyDischargeEnergy": 5900,
    "essTotalChargeEnergy": None,
    "essTotalDischargeEnergy": None,
    "gridDailyImportEnergy": 4640,
    "gridDailyExportEnergy": 45100,
    "gridImportEnergyTotal": 424710,
    "gridExportEnergyTotal": 456990,
    "gridActivePower": 73,
    "systemStatus": 1,
    "gridPhaseAPower": -6,
    "gridPhaseBPower": -534,
    "gridPhaseCPower": 465,
    "derived": {
        "couplingType": "unknown",
        "energyFlow": {
            "pvToLoad": 534,
            "pvToBattery": 0,
            "pvToGrid": 666,
            "batteryToLoad": 0,
            "batteryToGrid": 0,
            "gridToLoad": 0,
            "gridToBattery": 0,
        },
        "selfConsumption": {"instantaneousSufficiency": 100},
    },
}

SUMMARY = {
    "timezone": "Australia/Sydney",
    "daysRequested": 8,
    "daysReturned": 2,
    "records": [
        {
            "periodStart": "2026-12-05T13:00:00.000Z",
            "solarGenerated": 15000,
            "homeUsed": 20000,
            "gridImported": 10000,
            "gridExported": 9000,
        },
        {
            "periodStart": "2026-12-06T13:00:00.000Z",
            "solarGenerated": 16350,
            "homeUsed": 23000,
            "gridImported": 29600,
            "gridExported": 28230,
        },
    ],
}

FORECAST_UNAVAILABLE = {
    "timezone": "Australia/Sydney",
    "forecasts": [],
    "unavailable": [
        {"kind": "pv", "reason": "No forecast is available for this Power Station yet."},
        {"kind": "usage", "reason": "No forecast is available for this Power Station yet."},
    ],
}

PRICES = {
    "live5MinLast24Hours": [
        {"timestamp": "2026-12-08T12:20:00.000Z", "price": 85.5},
        {"timestamp": "2026-12-08T12:25:00.000Z", "price": 92.25},
    ],
    "forecast30MinCurrentBundle": [
        {"timestamp": "2026-12-08T13:00:00.000Z", "price": 110.0},
        {"timestamp": "2026-12-08T13:30:00.000Z", "price": 120.0},
    ],
}

SENSITIVE = {
    "serial": "SN-SENSITIVE-0001",
    "address": "1 Secret Street, Sydney NSW 2000",
    "nmi": "4100000000",
}


def default_tool_results() -> dict[str, Any]:
    return {
        "list_power_stations": {
            "powerStations": [{"id": STATION_ID, "name": "Home", "premiseAddress": SENSITIVE["address"]}]
        },
        "get_realtime_data": copy.deepcopy(REALTIME),
        "get_energy_summary": copy.deepcopy(SUMMARY),
        "get_daily_energy": {"timezone": "Australia/Sydney", "totals": None, "hourly": []},
        "get_energy_forecast": copy.deepcopy(FORECAST_UNAVAILABLE),
        "get_aemo_prices": copy.deepcopy(PRICES),
        "get_plan_status": {"plans": [], "currentVpp": None},
        "list_bills": {"bills": []},
        "get_power_station": {
            "serialNumber": SENSITIVE["serial"],
            "premiseAddress": SENSITIVE["address"],
            "nmi": SENSITIVE["nmi"],
        },
        "create_battery_schedule": {"ok": True},
    }


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


@dataclass
class MockState:
    clients: dict[str, dict[str, Any]] = field(default_factory=dict)
    codes: dict[str, dict[str, Any]] = field(default_factory=dict)
    access_tokens: dict[str, float] = field(default_factory=dict)
    refresh_tokens: dict[str, str] = field(default_factory=dict)
    registrations: int = 0
    authorize_requests: list[dict[str, str]] = field(default_factory=list)
    token_requests: list[dict[str, str]] = field(default_factory=list)
    mcp_requests: list[dict[str, Any]] = field(default_factory=list)
    tools_called: list[str] = field(default_factory=list)
    tool_results: dict[str, Any] = field(default_factory=default_tool_results)
    reject_scopes_without: str | None = None
    access_ttl: int = 3600
    use_sse: bool = False
    sessions: set[str] = field(default_factory=set)
    drop_sessions: bool = False
    issue_refresh: bool = True


def _is_loopback_or_https(uri: str) -> bool:
    parts = urlsplit(uri)
    return (parts.scheme == "https" and bool(parts.hostname)) or (
        parts.scheme == "http" and parts.hostname in {"127.0.0.1", "localhost", "::1"}
    )


def create_mock_app(state: MockState) -> web.Application:
    def origin(request: web.Request) -> str:
        return f"{request.scheme}://{request.host}"

    async def prm(request: web.Request) -> web.Response:
        return web.json_response(
            {
                "resource": f"{origin(request)}/mcp",
                "authorization_servers": [f"{origin(request)}{ISSUER_PATH}"],
                "scopes_supported": ["energy:read", "bills:read", "schedules:manage"],
            }
        )

    async def as_metadata(request: web.Request) -> web.Response:
        issuer = f"{origin(request)}{ISSUER_PATH}"
        return web.json_response(
            {
                "issuer": issuer,
                "authorization_endpoint": f"{issuer}/oauth2/authorize",
                "token_endpoint": f"{issuer}/oauth2/token",
                "registration_endpoint": f"{issuer}/oauth2/register",
                "scopes_supported": ["energy:read", "bills:read", "schedules:manage", "offline_access"],
                "response_types_supported": ["code"],
                "grant_types_supported": ["authorization_code", "refresh_token"],
                "token_endpoint_auth_methods_supported": ["none", "client_secret_basic"],
                "code_challenge_methods_supported": ["S256"],
                "authorization_response_iss_parameter_supported": True,
            }
        )

    async def register(request: web.Request) -> web.Response:
        body = await request.json()
        uris = body.get("redirect_uris") or []
        if not uris or not all(_is_loopback_or_https(u) for u in uris):
            return web.json_response(
                {"error": "invalid_redirect_uri", "error_description": "Redirect URI must use HTTPS"}, status=400
            )
        client_id = "client-" + secrets.token_hex(8)
        state.registrations += 1
        state.clients[client_id] = {"redirect_uris": uris, "auth": body.get("token_endpoint_auth_method")}
        return web.json_response(
            {
                "client_id": client_id,
                "redirect_uris": uris,
                "token_endpoint_auth_method": "none",
                "scope": "energy:read bills:read schedules:manage offline_access",
            },
            status=201,
        )

    async def authorize(request: web.Request) -> web.Response:
        q = dict(request.query)
        state.authorize_requests.append(q)
        client = state.clients.get(q.get("client_id", ""))
        if not client or q.get("redirect_uri") not in client["redirect_uris"]:
            return web.Response(status=400, text="bad client")
        redirect = q["redirect_uri"]
        issuer = f"{origin(request)}{ISSUER_PATH}"
        scopes = set(q.get("scope", "").split())
        if state.reject_scopes_without and state.reject_scopes_without not in scopes:
            params = {"error": "invalid_scope", "state": q.get("state", ""), "iss": issuer}
            raise web.HTTPFound(f"{redirect}?{urlencode(params)}")
        if q.get("code_challenge_method") != "S256" or not q.get("code_challenge"):
            return web.Response(status=400, text="pkce required")
        code = "code-" + secrets.token_hex(8)
        state.codes[code] = {
            "client_id": q["client_id"],
            "redirect_uri": redirect,
            "challenge": q["code_challenge"],
            "scope": q.get("scope", ""),
            "resource": q.get("resource"),
        }
        raise web.HTTPFound(f"{redirect}?{urlencode({'code': code, 'state': q.get('state', ''), 'iss': issuer})}")

    def _issue(scope: str, client_id: str) -> dict[str, Any]:
        access = "at-" + secrets.token_hex(12)
        state.access_tokens[access] = time.time() + state.access_ttl
        payload = {"access_token": access, "token_type": "Bearer", "expires_in": state.access_ttl, "scope": scope}
        if state.issue_refresh:
            refresh = "rt-" + secrets.token_hex(12)
            state.refresh_tokens[refresh] = client_id + "|" + scope
            payload["refresh_token"] = refresh
        return payload

    async def token(request: web.Request) -> web.Response:
        form = dict(await request.post())
        state.token_requests.append(form)
        grant = form.get("grant_type")
        if grant == "authorization_code":
            entry = state.codes.pop(form.get("code", ""), None)
            if (
                not entry
                or entry["client_id"] != form.get("client_id")
                or entry["redirect_uri"] != form.get("redirect_uri")
            ):
                return web.json_response({"error": "invalid_grant"}, status=400)
            verifier = form.get("code_verifier", "")
            if _b64url(hashlib.sha256(verifier.encode()).digest()) != entry["challenge"]:
                return web.json_response({"error": "invalid_grant", "error_description": "PKCE failed"}, status=400)
            return web.json_response(_issue(entry["scope"], entry["client_id"]))
        if grant == "refresh_token":
            stored = state.refresh_tokens.pop(form.get("refresh_token", ""), None)
            if not stored:
                return web.json_response({"error": "invalid_grant"}, status=400)
            client_id, scope = stored.split("|", 1)
            if client_id != form.get("client_id"):
                return web.json_response({"error": "invalid_grant"}, status=400)
            return web.json_response(_issue(scope, client_id))
        return web.json_response({"error": "unsupported_grant_type"}, status=400)

    def _respond(message: dict[str, Any], headers: dict[str, str] | None = None) -> web.Response:
        if state.use_sse:
            body = f"event: message\ndata: {json.dumps(message)}\n\n"
            return web.Response(text=body, content_type="text/event-stream", headers=headers)
        return web.json_response(message, headers=headers)

    async def mcp(request: web.Request) -> web.Response:
        auth = request.headers.get("Authorization", "")
        token_value = auth[7:] if auth.startswith("Bearer ") else ""
        expiry = state.access_tokens.get(token_value)
        if not expiry or expiry < time.time():
            return web.json_response(
                {"jsonrpc": "2.0", "error": {"code": -32000, "message": "Sign in"}, "id": None},
                status=401,
                headers={
                    "WWW-Authenticate": f'Bearer resource_metadata="{origin(request)}/.well-known/'
                    f'oauth-protected-resource/mcp", scope="energy:read bills:read schedules:manage offline_access"'
                },
            )
        message = await request.json()
        state.mcp_requests.append(message)
        method = message.get("method")
        session = request.headers.get("Mcp-Session-Id")
        if method == "initialize":
            sid = "sess-" + secrets.token_hex(6)
            state.sessions.add(sid)
            return _respond(
                {
                    "jsonrpc": "2.0",
                    "id": message["id"],
                    "result": {
                        "protocolVersion": message["params"]["protocolVersion"],
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "mock-myvpp", "version": "1"},
                    },
                },
                {"Mcp-Session-Id": sid},
            )
        if state.drop_sessions:
            state.sessions.clear()
            state.drop_sessions = False
        if session not in state.sessions:
            return web.Response(status=404)
        if method == "notifications/initialized":
            return web.Response(status=202)
        if method == "tools/list":
            tools = [{"name": n, "inputSchema": {"type": "object"}} for n in state.tool_results]
            return _respond({"jsonrpc": "2.0", "id": message["id"], "result": {"tools": tools}})
        if method == "tools/call":
            name = message["params"]["name"]
            state.tools_called.append(name)
            if name not in state.tool_results:
                result = {"content": [{"type": "text", "text": f"Unknown tool {name}"}], "isError": True}
            else:
                result = {"content": [{"type": "text", "text": json.dumps(state.tool_results[name])}]}
            return _respond({"jsonrpc": "2.0", "id": message["id"], "result": result})
        return _respond({"jsonrpc": "2.0", "id": message.get("id"), "error": {"code": -32601, "message": "nope"}})

    app = web.Application()
    app.router.add_get("/.well-known/oauth-protected-resource/mcp", prm)
    app.router.add_get(f"{ISSUER_PATH}/.well-known/oauth-authorization-server", as_metadata)
    app.router.add_post(f"{ISSUER_PATH}/oauth2/register", register)
    app.router.add_get(f"{ISSUER_PATH}/oauth2/authorize", authorize)
    app.router.add_post(f"{ISSUER_PATH}/oauth2/token", token)
    app.router.add_post("/mcp", mcp)
    return app
