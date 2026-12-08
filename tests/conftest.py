from __future__ import annotations

import aiohttp
import pytest
from aiohttp.test_utils import TestServer

from highflow_vpp.const import LOOPBACK_REDIRECT_URI
from highflow_vpp.mcp_client import McpClient
from highflow_vpp.oauth import OAuthManager

from .mock_servers import MockState, create_mock_app


@pytest.fixture
def mock_state() -> MockState:
    return MockState()


@pytest.fixture
async def mock_server(mock_state):
    server = TestServer(create_mock_app(mock_state))
    await server.start_server()
    yield server
    await server.close()


@pytest.fixture
def mcp_url(mock_server) -> str:
    return str(mock_server.make_url("/mcp"))


@pytest.fixture
async def session():
    async with aiohttp.ClientSession() as client_session:
        yield client_session


@pytest.fixture
def oauth(session, tmp_path, mcp_url) -> OAuthManager:
    return OAuthManager(session, tmp_path, mcp_url)


@pytest.fixture
def mcp(session, mcp_url, oauth) -> McpClient:
    return McpClient(session, mcp_url, oauth)


async def simulate_user_consent(session: aiohttp.ClientSession, authorize_url: str) -> str:
    """What the user's browser does: follow the authorize URL and land on the redirect URI."""
    async with session.get(authorize_url, allow_redirects=False) as resp:
        assert resp.status == 302, await resp.text()
        return resp.headers["Location"]


async def sign_in(
    oauth: OAuthManager, session: aiohttp.ClientSession, redirect_uri: str = LOOPBACK_REDIRECT_URI
) -> str:
    url = await oauth.start(redirect_uri)
    landed = await simulate_user_consent(session, url)
    await oauth.complete(landed)
    return landed
