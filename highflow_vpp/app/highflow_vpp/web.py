"""Ingress web UI (sign-in and status) and the optional direct OAuth callback listener."""

from __future__ import annotations

import html
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from aiohttp import web

from . import __version__
from .config import Options
from .const import LOOPBACK_REDIRECT_URI
from .oauth import OAuthError, OAuthManager
from .poller import Poller
from .safety import ALLOWED_TOOLS

_LOGGER = logging.getLogger(__name__)

INGRESS_PROXY = "172.30.32.2"
STATIC_DIR = Path(__file__).parent / "static"
CSRF_HEADER = "X-HighFlow-UI"


@dataclass
class AppContext:
    options: Options
    oauth: OAuthManager
    poller: Poller
    publisher: Any = None
    mqtt_note: str | None = None
    started: float = field(default_factory=time.time)

    @property
    def redirect_uri(self) -> str:
        return self.options.oauth_redirect_uri.strip() or LOOPBACK_REDIRECT_URI

    @property
    def auto_callback(self) -> bool:
        return bool(self.options.oauth_redirect_uri.strip())

    def status(self) -> dict[str, Any]:
        publisher = self.publisher
        return {
            "version": __version__,
            "auth": self.oauth.status(),
            "poll": self.poller.status.as_dict(),
            "mqtt": {
                "configured": bool(publisher and publisher.settings),
                "connected": bool(publisher and publisher.connected),
                "source": publisher.settings.source if publisher and publisher.settings else None,
                "error": (publisher.last_error if publisher else None) or self.mqtt_note,
            },
            "redirect_uri": self.redirect_uri,
            "auto_callback": self.auto_callback,
            "allowed_tools": sorted(ALLOWED_TOOLS),
            "intervals": {
                "realtime_seconds": self.options.realtime_seconds,
                "slow_seconds": self.options.slow_seconds,
            },
        }


def _json(data: Any, status: int = 200) -> web.Response:
    return web.json_response(data, status=status, headers={"Cache-Control": "no-store"})


def create_ingress_app(
    ctx: AppContext, allowed_remotes: set[str] | None = frozenset({INGRESS_PROXY})
) -> web.Application:
    @web.middleware
    async def guard(request: web.Request, handler):
        if allowed_remotes is not None and request.remote not in allowed_remotes:
            return web.Response(status=403, text="Forbidden")
        if request.method == "POST" and request.headers.get(CSRF_HEADER) != "1":
            return web.Response(status=403, text="Forbidden")
        response = await handler(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        return response

    async def index(_request: web.Request) -> web.Response:
        body = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        return web.Response(text=body, content_type="text/html", headers={"Cache-Control": "no-store"})

    async def status(_request: web.Request) -> web.Response:
        return _json(ctx.status())

    async def login_start(_request: web.Request) -> web.Response:
        try:
            url = await ctx.oauth.start(ctx.redirect_uri)
        except OAuthError as err:
            return _json({"error": str(err)}, 400)
        return _json({"authorize_url": url, "redirect_uri": ctx.redirect_uri, "auto_callback": ctx.auto_callback})

    async def login_complete(request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except ValueError:
            body = {}
        try:
            await ctx.oauth.complete(str(body.get("callback", "")))
        except OAuthError as err:
            return _json({"error": str(err)}, 400)
        ctx.poller.wake()
        return _json({"ok": True})

    async def logout(_request: web.Request) -> web.Response:
        ctx.oauth.sign_out()
        ctx.poller.mcp.reset()
        if ctx.publisher is not None:
            ctx.publisher.set_available(False)
        return _json({"ok": True})

    app = web.Application(middlewares=[guard], client_max_size=64 * 1024)
    app.router.add_get("/", index)
    app.router.add_get("/api/status", status)
    app.router.add_post("/api/login/start", login_start)
    app.router.add_post("/api/login/complete", login_complete)
    app.router.add_post("/api/logout", logout)
    return app


_CALLBACK_PAGE = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width"><title>HighFlow VPP</title>
<style>body{{font-family:system-ui,sans-serif;max-width:32rem;margin:4rem auto;padding:0 1rem}}</style>
</head><body><h1>{title}</h1><p>{message}</p></body></html>"""


def create_callback_app(ctx: AppContext) -> web.Application:
    """Serves only the OAuth redirect path, for users who set oauth_redirect_uri."""
    path = urlsplit(ctx.redirect_uri).path or "/oauth/callback"

    async def callback(request: web.Request) -> web.Response:
        try:
            await ctx.oauth.complete(request.url.raw_query_string and f"?{request.url.raw_query_string}" or "")
        except OAuthError as err:
            page = _CALLBACK_PAGE.format(title="Sign-in failed", message=html.escape(str(err)))
            return web.Response(text=page, content_type="text/html", status=400, headers={"Cache-Control": "no-store"})
        ctx.poller.wake()
        page = _CALLBACK_PAGE.format(
            title="Signed in to HighFlow",
            message="You can close this tab and return to Home Assistant.",
        )
        return web.Response(text=page, content_type="text/html", headers={"Cache-Control": "no-store"})

    app = web.Application(client_max_size=16 * 1024)
    app.router.add_get(path, callback)
    return app
