from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

import pytest
from aiohttp.test_utils import TestClient, TestServer

from highflow_vpp.config import Options
from highflow_vpp.poller import Poller
from highflow_vpp.web import AppContext, create_callback_app, create_ingress_app

from .conftest import simulate_user_consent

UI = {"X-HighFlow-UI": "1"}


class NullPublisher:
    connected = False
    last_error = None

    def publish_state(self, group, values):
        pass

    def set_available(self, available):
        pass


@pytest.fixture
def ctx(tmp_path, oauth, mcp):
    options = Options(data_dir=tmp_path)
    return AppContext(options, oauth, Poller(options, oauth, mcp, NullPublisher()))


@pytest.fixture
async def ui(ctx):
    client = TestClient(TestServer(create_ingress_app(ctx, allowed_remotes=None)))
    await client.start_server()
    yield client
    await client.close()


async def test_index_and_status(ui):
    resp = await ui.get("/")
    assert resp.status == 200
    assert "Sign in to HighFlow" in await resp.text()
    status = await (await ui.get("/api/status")).json()
    assert status["auth"]["signed_in"] is False
    assert status["redirect_uri"] == "http://127.0.0.1:47821/oauth/callback"
    assert "create_battery_schedule" not in status["allowed_tools"]


async def test_post_requires_ui_header(ui):
    assert (await ui.post("/api/login/start")).status == 403


async def test_sign_in_through_ui_with_pasted_url(ui, session):
    resp = await ui.post("/api/login/start", headers=UI)
    data = await resp.json()
    landed = await simulate_user_consent(session, data["authorize_url"])
    resp = await ui.post("/api/login/complete", json={"callback": landed}, headers=UI)
    assert resp.status == 200, await resp.text()
    status = await (await ui.get("/api/status")).json()
    assert status["auth"]["signed_in"] is True
    assert "access_token" not in str(status)

    resp = await ui.post("/api/logout", headers=UI)
    assert (await (await ui.get("/api/status")).json())["auth"]["signed_in"] is False


async def test_bad_paste_is_a_friendly_error(ui):
    await ui.post("/api/login/start", headers=UI)
    resp = await ui.post("/api/login/complete", json={"callback": "http://127.0.0.1/?code=x&state=nope"}, headers=UI)
    assert resp.status == 400
    assert "Sign in again" in (await resp.json())["error"]


async def test_only_ingress_proxy_may_connect(ctx):
    client = TestClient(TestServer(create_ingress_app(ctx)))
    await client.start_server()
    try:
        assert (await client.get("/api/status")).status == 403
    finally:
        await client.close()


async def test_direct_callback_listener(ctx, session):
    ctx.options.oauth_redirect_uri = "https://ha.example.com/highflow/callback"
    client = TestClient(TestServer(create_callback_app(ctx)))
    await client.start_server()
    try:
        url = await ctx.oauth.start(ctx.redirect_uri)
        landed = await simulate_user_consent(session, url)
        assert landed.startswith("https://ha.example.com/highflow/callback?")
        query = parse_qs(urlsplit(landed).query)
        resp = await client.get("/highflow/callback", params={k: v[0] for k, v in query.items()})
        assert resp.status == 200
        assert "Signed in" in await resp.text()
        assert ctx.oauth.signed_in.is_set()
    finally:
        await client.close()
