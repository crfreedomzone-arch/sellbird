"""Checks the prepared systemd unit (receiver/deploy/sellbird-sync.service).

Reads the file only. Does not install, start or enable anything."""

from pathlib import Path

UNIT = Path(__file__).resolve().parent / "deploy" / "sellbird-sync.service"


def _text():
    return UNIT.read_text(encoding="utf-8")


def _value(key):
    for line in _text().splitlines():
        if line.startswith(key + "="):
            return line.split("=", 1)[1]
    return None


def test_runs_as_carlos_not_root():
    assert _value("User") == "sellbird"
    assert _value("Group") == "sellbird"


def test_restarts_only_on_failure_and_not_on_config_errors():
    assert _value("Restart") == "on-failure"
    assert _value("RestartPreventExitStatus") == "78"


def test_runs_the_launcher_from_the_staging_venv():
    assert _value("WorkingDirectory") == "/srv/homelab/sellbird/receiver/staging"
    assert _value("ExecStart") == "/srv/homelab/sellbird/receiver/staging/.venv/bin/python run_sync.py"


def test_token_comes_from_the_protected_env_file_only():
    assert _value("EnvironmentFile") == "/home/sellbird/.config/sellbird/sync.env"
    assert "SYNC_TOKEN" not in _text()


def test_never_binds_outside_tailscale():
    assert "0.0.0.0" not in _text()
    assert "SYNC_LISTEN_HOST" not in _text()  # the launcher's Tailscale default applies


def test_hardening_is_on():
    assert _value("NoNewPrivileges") == "true"
    assert _value("ProtectSystem") == "strict"
    assert _value("ProtectHome") == "true"
    assert _value("ReadWritePaths") == "/srv/homelab/databases/eztexting"


def test_install_section_targets_multi_user():
    # Only checks the [Install] target. Enabling the unit is a separate, authorized step.
    assert _value("WantedBy") == "multi-user.target"
