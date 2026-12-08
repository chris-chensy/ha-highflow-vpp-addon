"""MQTT connection, discovery and state publishing."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import ssl
from dataclasses import dataclass
from typing import Any

import aiohttp
import aiomqtt

from .config import Options
from .const import BASE_TOPIC
from .entities import SENSORS, availability_topic, discovery_payload, discovery_topic, group_payload, state_topic

_LOGGER = logging.getLogger(__name__)


@dataclass
class MqttSettings:
    host: str
    port: int = 1883
    username: str | None = None
    password: str | None = None
    ssl: bool = False
    source: str = "manual"


# The Supervisor answers on the "supervisor" hostname, and always on this address (it is also the
# ingress proxy address). The IP is only a fallback for containers whose DNS can't resolve the name.
SUPERVISOR_URLS = ("http://supervisor", "http://172.30.32.2")
MANUAL_HOST_HINT = "core-mosquitto"
NO_BROKER_NOTE = (
    "No MQTT broker found. Install and start the Mosquitto broker add-on, or set mqtt_host to "
    f"{MANUAL_HOST_HINT} (the Mosquitto add-on's hostname) with its port, username and password."
)
_BROKER_RETRY_SECONDS = 30


def _settings_from_service(data: dict[str, Any]) -> MqttSettings | None:
    if not data.get("host"):
        return None
    return MqttSettings(
        host=str(data["host"]),
        port=int(data.get("port") or 1883),
        username=data.get("username") or None,
        password=data.get("password") or None,
        ssl=bool(data.get("ssl")),
        source="supervisor",
    )


async def lookup_supervisor_mqtt(
    session: aiohttp.ClientSession,
    token: str | None,
    supervisor_urls: tuple[str, ...] = SUPERVISOR_URLS,
) -> tuple[MqttSettings | None, str]:
    """Ask the Supervisor for the MQTT service. Returns (settings, reason); reason never holds secrets."""
    if not token:
        return None, "SUPERVISOR_TOKEN is not set in the add-on environment"
    problems: list[str] = []
    for base in supervisor_urls:
        url = f"{base.rstrip('/')}/services/mqtt"
        try:
            async with session.get(
                url,
                headers={"Authorization": f"Bearer {token}"},
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                status = resp.status
                payload = await resp.json(content_type=None)
        except (TimeoutError, aiohttp.ClientError, ValueError) as err:
            problems.append(f"{base} unreachable ({type(err).__name__}: {str(err)[:120]})")
            continue
        if status != 200:
            message = payload.get("message") if isinstance(payload, dict) else None
            detail = f": {str(message)[:160]}" if message else ""
            problems.append(f"{base}/services/mqtt answered HTTP {status}{detail}")
            # An answer from the Supervisor is final: another address would say the same.
            break
        data = (payload or {}).get("data") if isinstance(payload, dict) else None
        data = data if isinstance(data, dict) else {}
        settings = _settings_from_service(data)
        if settings is None:
            problems.append(f"{base}/services/mqtt returned no host (fields: {sorted(data)})")
            break
        return settings, f"supervisor service at {settings.host}:{settings.port}"
    return None, "; ".join(problems) or "no answer from the Supervisor"


async def resolve_mqtt_settings(
    options: Options, session: aiohttp.ClientSession, supervisor_url: str | None = None
) -> MqttSettings | None:
    """Manual broker options win; otherwise ask the Supervisor for the Mosquitto add-on service."""
    if options.mqtt_host:
        return MqttSettings(
            host=options.mqtt_host,
            port=int(options.mqtt_port or 1883),
            username=options.mqtt_username or None,
            password=options.mqtt_password or None,
            ssl=bool(options.mqtt_ssl),
            source="manual",
        )
    urls = (supervisor_url,) if supervisor_url else SUPERVISOR_URLS
    settings, reason = await lookup_supervisor_mqtt(session, os.environ.get("SUPERVISOR_TOKEN"), urls)
    if settings is None:
        _LOGGER.warning("Could not read the MQTT service from the Supervisor: %s", reason)
    else:
        _LOGGER.info("Using the MQTT broker from the Supervisor (%s)", reason)
    return settings


class MqttPublisher:
    def __init__(self, settings: MqttSettings, discovery_prefix: str = "homeassistant", base: str = BASE_TOPIC) -> None:
        self.settings = settings
        self.prefix = discovery_prefix.strip("/") or "homeassistant"
        self.base = base
        self.connected = False
        self.last_error: str | None = None
        self._available = False
        self._states: dict[str, dict[str, Any]] = {}
        self._queue: asyncio.Queue[tuple[str, str, bool]] = asyncio.Queue()

    def discovery_messages(self) -> list[tuple[str, str]]:
        return [
            (discovery_topic(sensor, self.prefix), json.dumps(discovery_payload(sensor, self.base), sort_keys=True))
            for sensor in SENSORS
        ]

    def publish_state(self, group: str, values: dict[str, Any]) -> None:
        payload = group_payload(group, values)
        self._states[group] = payload
        self._queue.put_nowait((state_topic(group, self.base), json.dumps(payload), True))

    def set_available(self, available: bool) -> None:
        if available == self._available:
            return
        self._available = available
        self._queue.put_nowait((availability_topic(self.base), "online" if available else "offline", True))

    def _client(self) -> aiomqtt.Client:
        tls = ssl.create_default_context() if self.settings.ssl else None
        return aiomqtt.Client(
            hostname=self.settings.host,
            port=self.settings.port,
            username=self.settings.username,
            password=self.settings.password,
            identifier="ha-highflow-vpp",
            tls_context=tls,
            will=aiomqtt.Will(availability_topic(self.base), "offline", qos=1, retain=True),
            keepalive=60,
        )

    async def _announce(self, client: aiomqtt.Client) -> None:
        for topic, payload in self.discovery_messages():
            await client.publish(topic, payload, qos=1, retain=True)
        for group, payload in self._states.items():
            await client.publish(state_topic(group, self.base), json.dumps(payload), qos=1, retain=True)
        await client.publish(
            availability_topic(self.base), "online" if self._available else "offline", qos=1, retain=True
        )

    async def run(self) -> None:
        delay = 5
        while True:
            try:
                async with self._client() as client:
                    self.connected = True
                    self.last_error = None
                    delay = 5
                    _LOGGER.info("Connected to MQTT broker (%s)", self.settings.source)
                    await client.subscribe(f"{self.prefix}/status")
                    await self._announce(client)
                    listener = asyncio.create_task(self._listen(client))
                    try:
                        while True:
                            topic, payload, retain = await self._queue.get()
                            await client.publish(topic, payload, qos=1, retain=retain)
                    finally:
                        listener.cancel()
            except aiomqtt.MqttError as err:
                self.connected = False
                hint = ""
                if "resolve" in str(err).lower():
                    hint = f" Check mqtt_host: for the Mosquitto add-on it is {MANUAL_HOST_HINT}."
                self.last_error = f"MQTT: {err}.{hint}"[:300]
                _LOGGER.warning("MQTT connection lost (%s); retrying in %ss.%s", err, delay, hint)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 300)

    async def _listen(self, client: aiomqtt.Client) -> None:
        async for message in client.messages:
            if str(message.topic) == f"{self.prefix}/status" and message.payload in (b"online", "online"):
                _LOGGER.info("Home Assistant came online; re-sending discovery")
                await self._announce(client)


class MqttBridge:
    """Finds the broker (retrying until it appears), then runs the publisher.

    Polling starts at once; state published before the broker is known is kept and sent on connect.
    """

    def __init__(
        self,
        options: Options,
        session: aiohttp.ClientSession,
        retry_seconds: float = _BROKER_RETRY_SECONDS,
    ) -> None:
        self._options = options
        self._session = session
        self._retry = retry_seconds
        self._publisher: MqttPublisher | None = None
        self._pending: dict[str, dict[str, Any]] = {}
        self._available = False
        self._note: str | None = NO_BROKER_NOTE

    @property
    def settings(self) -> MqttSettings | None:
        return self._publisher.settings if self._publisher else None

    @property
    def connected(self) -> bool:
        return bool(self._publisher and self._publisher.connected)

    @property
    def last_error(self) -> str | None:
        if self._publisher is not None:
            return self._publisher.last_error
        return self._note

    def publish_state(self, group: str, values: dict[str, Any]) -> None:
        if self._publisher is not None:
            self._publisher.publish_state(group, values)
        else:
            self._pending[group] = values

    def set_available(self, available: bool) -> None:
        self._available = available
        if self._publisher is not None:
            self._publisher.set_available(available)

    async def run(self) -> None:
        while self._publisher is None:
            settings = await resolve_mqtt_settings(self._options, self._session)
            if settings is not None:
                break
            _LOGGER.error("%s Retrying in %ss.", NO_BROKER_NOTE, int(self._retry))
            await asyncio.sleep(self._retry)
        publisher = MqttPublisher(settings, self._options.discovery_prefix)
        for group, values in self._pending.items():
            publisher.publish_state(group, values)
        self._pending.clear()
        publisher.set_available(self._available)
        self._publisher = publisher
        self._note = None
        await publisher.run()
