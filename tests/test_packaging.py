from __future__ import annotations

import stat
from pathlib import Path

import yaml

from highflow_vpp import __version__
from highflow_vpp.storage import JsonStore

ROOT = Path(__file__).resolve().parents[1]
ADDON = ROOT / "highflow_vpp"


def test_config_yaml():
    config = yaml.safe_load((ADDON / "config.yaml").read_text())
    assert config["version"] == __version__
    assert config["slug"] == "highflow_vpp"
    assert config["ingress"] is True and config["ingress_port"] == 8099
    assert config["hassio_api"] is True
    assert set(config["arch"]) == {"amd64", "aarch64"}
    assert "mqtt:want" in config["services"]
    assert config["schema"]["oauth_redirect_uri"] == "str?"
    assert set(config["options"]) == set(config["schema"])
    assert (ADDON / "translations" / "en.yaml").exists()


def test_changelog_mentions_version():
    assert f"## {__version__}" in (ADDON / "CHANGELOG.md").read_text()


def test_repository_yaml():
    repo = yaml.safe_load((ROOT / "repository.yaml").read_text())
    assert repo["name"]


def test_store_writes_0600(tmp_path):
    store = JsonStore(tmp_path / "x.json")
    store.save({"a": 1})
    assert stat.S_IMODE((tmp_path / "x.json").stat().st_mode) == 0o600
    assert store.load() == {"a": 1}
    store.delete()
    assert store.load() is None
