"""Tests for the sync launcher's checks (run_sync.settings). Nothing is started.

No uvicorn, no sockets. Fictional values only."""

import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import run_sync  # noqa: E402

GOOD = {"SYNC_DB_PATH": "/tmp/q.db", "SYNC_TOKEN": "t" * 40}


def test_defaults_to_tailscale_address_and_port_8787():
    config = run_sync.settings(dict(GOOD))
    assert config["host"] == "100.78.65.35" and config["port"] == 8787


def _exit_code(env):
    with pytest.raises(SystemExit) as info:
        run_sync.settings(env)
    return info.value.code


def test_refuses_missing_database_path():
    assert _exit_code({"SYNC_TOKEN": "t" * 40}) == 78


def test_refuses_short_token():
    assert _exit_code({"SYNC_DB_PATH": "x", "SYNC_TOKEN": "short"}) == 78


def test_refuses_missing_token():
    assert _exit_code({"SYNC_DB_PATH": "x"}) == 78


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.217", "8.8.8.8", "crshomelab"])
def test_refuses_non_tailscale_host(host):
    assert _exit_code({**GOOD, "SYNC_LISTEN_HOST": host}) == 78


def test_refuses_privileged_port():
    assert _exit_code({**GOOD, "SYNC_PORT": "80"}) == 78


def test_refuses_a_non_numeric_port():
    assert _exit_code({**GOOD, "SYNC_PORT": "eighty"}) == 78


def test_accepts_explicit_valid_port():
    assert run_sync.settings({**GOOD, "SYNC_PORT": "9000"})["port"] == 9000


def test_importing_does_not_start_anything(monkeypatch):
    called = []
    monkeypatch.setattr(run_sync, "settings", lambda *a, **k: called.append(1))
    import importlib
    importlib.reload(run_sync)
    assert called == []
