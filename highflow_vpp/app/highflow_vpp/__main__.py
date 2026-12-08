"""Add-on entry point."""

from __future__ import annotations

import asyncio
import logging
import os
import signal

import aiohttp
from aiohttp import web

from . import __version__
from .config import load_options
from .const import CALLBACK_PORT, INGRESS_PORT, MCP_URL
from .mcp_client import McpClient
from .mqtt_bridge import MqttBridge
from .oauth import OAuthManager, is_loopback_or_https
from .poller import Poller
from .redact import setup_logging
from .web import INGRESS_PROXY, AppContext, create_callback_app, create_ingress_app

_LOGGER = logging.getLogger("highflow_vpp")


async def main() -> None:
    options = load_options()
    setup_logging(options.log_level)
    options.data_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(options.data_dir, 0o700)
    _LOGGER.info("HighFlow VPP add-on %s starting (read-only)", __version__)

    session = aiohttp.ClientSession(headers={"User-Agent": f"ha-highflow-vpp-addon/{__version__}"})
    oauth = OAuthManager(session, options.data_dir, os.environ.get("HIGHFLOW_MCP_URL", MCP_URL))
    mcp = McpClient(session, os.environ.get("HIGHFLOW_MCP_URL", MCP_URL), oauth)

    publisher = MqttBridge(options, session)
    poller = Poller(options, oauth, mcp, publisher)
    ctx = AppContext(options, oauth, poller, publisher)

    runners: list[web.AppRunner] = []
    allowed = {INGRESS_PROXY}
    # Development only (not an add-on option): extra client IPs allowed to reach the UI.
    allowed |= {ip.strip() for ip in os.environ.get("HIGHFLOW_DEV_ALLOW_REMOTES", "").split(",") if ip.strip()}
    ingress_runner = web.AppRunner(create_ingress_app(ctx, allowed_remotes=allowed), access_log=None)
    await ingress_runner.setup()
    await web.TCPSite(ingress_runner, "0.0.0.0", INGRESS_PORT).start()
    runners.append(ingress_runner)

    if options.oauth_redirect_uri.strip():
        if is_loopback_or_https(options.oauth_redirect_uri.strip()):
            callback_runner = web.AppRunner(create_callback_app(ctx), access_log=None)
            await callback_runner.setup()
            await web.TCPSite(callback_runner, "0.0.0.0", CALLBACK_PORT).start()
            runners.append(callback_runner)
            _LOGGER.info("Direct OAuth callback listener on port %s", CALLBACK_PORT)
        else:
            _LOGGER.error("oauth_redirect_uri must be https (or http on 127.0.0.1); ignoring it")
            options.oauth_redirect_uri = ""

    tasks = [asyncio.create_task(poller.run(), name="poller")]
    tasks.append(asyncio.create_task(publisher.run(), name="mqtt"))

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)

    waiter = asyncio.create_task(stop.wait())
    done, _ = await asyncio.wait([waiter, *tasks], return_when=asyncio.FIRST_COMPLETED)
    for task in done:
        if task is not waiter and task.exception():
            _LOGGER.error("Task %s crashed: %s", task.get_name(), task.exception())
    _LOGGER.info("Stopping")
    publisher.set_available(False)
    await asyncio.sleep(0.5)
    for task in [waiter, *tasks]:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    for runner in runners:
        await runner.cleanup()
    await session.close()


if __name__ == "__main__":
    asyncio.run(main())
