"""Launcher for the HP sync server. Checks its settings, then starts uvicorn.

Settings come from environment variables, so the token is never in this file or
on the command line:
  SYNC_DB_PATH      path to inbound_queue.db (required)
  SYNC_TOKEN        sync token, at least 32 characters (required)
  SYNC_LISTEN_HOST  must be a Tailscale address (default 100.78.65.35)
  SYNC_PORT         default 8787

Refuses to start on a non-Tailscale address, without a token, or without a
database path. Configuration errors exit with status 78 (EX_CONFIG), which the
systemd unit lists in RestartPreventExitStatus, so a bad setting does not loop.
Any other failure exits with status 1 and systemd restarts it.
Nothing is started by importing this module.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from sync_server import MIN_TOKEN_CHARS, create_app, ensure_tailscale_host  # noqa: E402

DEFAULT_HOST = "100.78.65.35"
DEFAULT_PORT = 8787
EX_CONFIG = 78


def _config_error(message: str) -> None:
    """Print the reason to stderr (the journal keeps it) and exit with EX_CONFIG."""
    print(f"sellbird-sync: configuration error: {message}", file=sys.stderr)
    raise SystemExit(EX_CONFIG)


def settings(env=None) -> dict:
    env = os.environ if env is None else env
    db_path = (env.get("SYNC_DB_PATH") or "").strip()
    token = (env.get("SYNC_TOKEN") or "").strip()
    host = (env.get("SYNC_LISTEN_HOST") or DEFAULT_HOST).strip()
    try:
        port = int((env.get("SYNC_PORT") or str(DEFAULT_PORT)).strip())
    except ValueError:
        _config_error("SYNC_PORT must be a number")
    if not db_path:
        _config_error("SYNC_DB_PATH is not set")
    if len(token) < MIN_TOKEN_CHARS:
        _config_error(f"SYNC_TOKEN must be at least {MIN_TOKEN_CHARS} characters")
    try:
        ensure_tailscale_host(host)
    except ValueError as e:
        _config_error(str(e))
    if not 1024 <= port <= 65535:
        _config_error("SYNC_PORT must be between 1024 and 65535")
    return {"db_path": db_path, "token": token, "host": host, "port": port}


def main() -> None:
    config = settings()
    import uvicorn  # imported here so the checks above run even without uvicorn installed

    app = create_app(config["db_path"], config["token"])
    uvicorn.run(app, host=config["host"], port=config["port"], log_level="warning",
                access_log=False)


if __name__ == "__main__":
    main()
