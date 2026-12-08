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


async def resolve_mqtt_settings(
    options: Options, session: aiohttp.ClientSession, supervisor_url: str = "http://supervisor"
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
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        return None
    try:
        async with session.get(
            f"{supervisor_url}/services/mqtt",
            headers={"Authorization": f"Bearer {token}"},
            timeout=aiohttp.ClientTimeout(total=10),
        ) as resp:
            if resp.status != 200:
                return None
            payload = await resp.json(content_type=None)
    except (TimeoutError, aiohttp.ClientError, ValueError):
        return None
    data = (payload or {}).get("data") or {}
    if not data.get("host"):
        return None
    return MqttSettings(
        host=data["host"],
        port=int(data.get("port") or 1883),
        username=data.get("username") or None,
        password=data.get("password") or None,
        ssl=bool(data.get("ssl")),
        source="supervisor",
    )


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
                self.last_error = f"MQTT: {err}"[:200]
                _LOGGER.warning("MQTT connection lost (%s); retrying in %ss", err, delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 300)

    async def _listen(self, client: aiomqtt.Client) -> None:
        async for message in client.messages:
            if str(message.topic) == f"{self.prefix}/status" and message.payload in (b"online", "online"):
                _LOGGER.info("Home Assistant came online; re-sending discovery")
                await self._announce(client)
