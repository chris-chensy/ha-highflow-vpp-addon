"""Add-on options (/data/options.json, written by the Supervisor)."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any


@dataclass
class Options:
    realtime_interval: int = 60
    slow_interval: int = 15
    power_station_id: str = ""
    log_level: str = "info"
    mqtt_host: str = ""
    mqtt_port: int = 1883
    mqtt_username: str = ""
    mqtt_password: str = ""
    mqtt_ssl: bool = False
    discovery_prefix: str = "homeassistant"
    oauth_redirect_uri: str = ""
    data_dir: Path = field(default_factory=lambda: Path(os.environ.get("HIGHFLOW_DATA_DIR", "/data")))

    @property
    def realtime_seconds(self) -> int:
        return max(30, min(int(self.realtime_interval), 3600))

    @property
    def slow_seconds(self) -> int:
        return max(15, min(int(self.slow_interval), 60)) * 60


def load_options(path: Path | None = None) -> Options:
    data_dir = Path(os.environ.get("HIGHFLOW_DATA_DIR", "/data"))
    path = path or data_dir / "options.json"
    raw: dict[str, Any] = {}
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    known = {f.name for f in fields(Options)} - {"data_dir"}
    kwargs = {k: v for k, v in raw.items() if k in known and v is not None}
    return Options(data_dir=data_dir, **kwargs)
