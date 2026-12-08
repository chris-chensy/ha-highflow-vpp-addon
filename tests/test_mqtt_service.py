"""Finding the MQTT broker: Supervisor service lookup, retries and the manual fallback."""

from __future__ import annotations

import asyncio
import logging

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from highflow_vpp import mqtt_bridge
from highflow_vpp.config import Options
from highflow_vpp.mqtt_bridge import (
    NO_BROKER_NOTE,
    MqttBridge,
    lookup_supervisor_mqtt,
    resolve_mqtt_settings,
)

TOKEN = "supervisor-token-for-tests"
PASSWORD = "broker-password-for-tests"
SERVICE = {
    "result": "ok",
    "data": {
        "addon": "core_mosquitto",
        "host": "core-mosquitto",
        "port": 1883,
        "ssl": False,
        "username": "homeassistant",
        "password": PASSWORD,
        "protocol": "3.1.1",
    },
}


class FakeSupervisor:
    def __init__(self) -> None:
        self.responses: list[tuple[int, dict]] = [(200, SERVICE)]
        self.auth_headers: list[str | None] = []

    async def handler(self, request: web.Request) -> web.Response:
        self.auth_headers.append(request.headers.get("Authorization"))
        status, body = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        return web.json_response(body, status=status)


@pytest.fixture
async def supervisor():
    fake = FakeSupervisor()
    app = web.Application()
    app.router.add_get("/services/mqtt", fake.handler)
    server = TestServer(app)
    await server.start_server()
    fake.url = str(server.make_url("")).rstrip("/")
    yield fake
    await server.close()


async def test_reads_credentials_and_host_from_the_supervisor(session, supervisor):
    settings, reason = await lookup_supervisor_mqtt(session, TOKEN, (supervisor.url,))
    assert settings is not None
    assert (settings.host, settings.port, settings.username, settings.password) == (
        "core-mosquitto",
        1883,
        "homeassistant",
        PASSWORD,
    )
    assert settings.source == "supervisor"
    assert supervisor.auth_headers == [f"Bearer {TOKEN}"]
    assert PASSWORD not in reason


async def test_service_not_enabled_reports_why_without_secrets(session, supervisor):
    supervisor.responses = [(400, {"result": "error", "message": "Service not enabled"})]
    settings, reason = await lookup_supervisor_mqtt(session, TOKEN, (supervisor.url,))
    assert settings is None
    assert "HTTP 400" in reason and "Service not enabled" in reason
    assert TOKEN not in reason


async def test_forbidden_is_reported(session, supervisor):
    supervisor.responses = [(403, {"result": "error", "message": "No access to mqtt service!"})]
    settings, reason = await lookup_supervisor_mqtt(session, TOKEN, (supervisor.url,))
    assert settings is None
    assert "HTTP 403" in reason


async def test_response_without_host_is_reported(session, supervisor):
    supervisor.responses = [(200, {"result": "ok", "data": {"port": 1883, "password": PASSWORD}})]
    settings, reason = await lookup_supervisor_mqtt(session, TOKEN, (supervisor.url,))
    assert settings is None
    assert "no host" in reason
    assert PASSWORD not in reason


async def test_missing_token_is_reported(session):
    settings, reason = await lookup_supervisor_mqtt(session, None, ("http://127.0.0.1:1",))
    assert settings is None
    assert "SUPERVISOR_TOKEN" in reason


async def test_falls_back_to_the_next_supervisor_address(session, supervisor):
    settings, reason = await lookup_supervisor_mqtt(session, TOKEN, ("http://127.0.0.1:1", supervisor.url))
    assert settings is not None and settings.host == "core-mosquitto"
    assert "core-mosquitto" in reason


async def test_unreachable_supervisor_names_the_failure(session):
    settings, reason = await lookup_supervisor_mqtt(session, TOKEN, ("http://127.0.0.1:1",))
    assert settings is None
    assert "unreachable" in reason


async def test_manual_host_wins_over_the_supervisor(session, monkeypatch):
    monkeypatch.setenv("SUPERVISOR_TOKEN", TOKEN)
    options = Options(mqtt_host="broker.example", mqtt_port=8883, mqtt_username="u", mqtt_password="p", mqtt_ssl=True)
    settings = await resolve_mqtt_settings(options, session, supervisor_url="http://127.0.0.1:1")
    assert settings is not None
    assert (settings.host, settings.port, settings.ssl, settings.source) == ("broker.example", 8883, True, "manual")


async def test_resolve_logs_the_reason_but_not_the_secrets(session, supervisor, monkeypatch, caplog):
    monkeypatch.setenv("SUPERVISOR_TOKEN", TOKEN)
    supervisor.responses = [(400, {"result": "error", "message": "Service not enabled"})]
    with caplog.at_level(logging.INFO):
        settings = await resolve_mqtt_settings(Options(), session, supervisor_url=supervisor.url)
    assert settings is None
    assert "Service not enabled" in caplog.text
    assert TOKEN not in caplog.text


async def test_resolve_uses_the_supervisor_service(session, supervisor, monkeypatch):
    monkeypatch.setenv("SUPERVISOR_TOKEN", TOKEN)
    settings = await resolve_mqtt_settings(Options(), session, supervisor_url=supervisor.url)
    assert settings is not None and settings.host == "core-mosquitto" and settings.password == PASSWORD


def test_error_message_names_the_manual_host():
    assert "core-mosquitto" in NO_BROKER_NOTE


async def test_bridge_waits_for_the_broker_then_replays_state(session, supervisor, monkeypatch):
    monkeypatch.setenv("SUPERVISOR_TOKEN", TOKEN)
    monkeypatch.setattr(mqtt_bridge, "SUPERVISOR_URLS", (supervisor.url,))
    supervisor.responses = [(400, {"result": "error", "message": "Service not enabled"}), (200, SERVICE)]
    started = asyncio.Event()

    async def fake_run(self):
        started.set()
        await asyncio.sleep(3600)

    monkeypatch.setattr(mqtt_bridge.MqttPublisher, "run", fake_run)
    bridge = MqttBridge(Options(), session, retry_seconds=0.01)
    assert bridge.settings is None and bridge.last_error == NO_BROKER_NOTE

    bridge.publish_state("realtime", {"pv_power": 1200})
    bridge.set_available(True)
    task = asyncio.create_task(bridge.run())
    await asyncio.wait_for(started.wait(), 5)

    assert bridge.settings is not None and bridge.settings.host == "core-mosquitto"
    assert bridge.last_error is None
    publisher = bridge._publisher
    assert publisher is not None
    queued = [publisher._queue.get_nowait() for _ in range(publisher._queue.qsize())]
    assert any(topic.endswith("/availability") and payload == "online" for topic, payload, _ in queued)
    assert "realtime" in publisher._states
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_dns_failure_hint_names_core_mosquitto(monkeypatch):
    import aiomqtt

    from highflow_vpp.mqtt_bridge import MqttPublisher, MqttSettings

    publisher = MqttPublisher(MqttSettings(host="nonexistent.invalid"))

    class Boom:
        async def __aenter__(self):
            raise aiomqtt.MqttError("[Errno -2] Name does not resolve")

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(publisher, "_client", lambda: Boom())

    async def stop(_delay):
        raise asyncio.CancelledError

    monkeypatch.setattr(mqtt_bridge.asyncio, "sleep", stop)
    with pytest.raises(asyncio.CancelledError):
        await publisher.run()
    assert "core-mosquitto" in (publisher.last_error or "")
