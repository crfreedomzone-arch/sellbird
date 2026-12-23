"""Sync server for the HP: serves queued rows to Windows and records their ACK.

Standalone service, separate from the webhook (decision 2026-12-21). Design:
section 13.26 of data/internal/proyecto-maestro-homelab-sellbird.md.

Rules:
- Listens only on a Tailscale address (100.64.0.0/10). main() refuses anything else.
- Bearer token, compared in constant time. No token configured: every route answers 503.
- GET /sync/pending: every pending STOP first, with no limit; then up to N other
  pending rows, by id. N is capped at 200.
- POST /sync/ack: marks rows that are still pending as processed. Unknown or
  already processed ids are ignored. At most 500 ids, body at most 16 KB.
- Never writes message text to logs. Never sends texts. Never touches the
  Sellbird database.

Imports nothing from the sellbird package.
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import sqlite3
from datetime import datetime, timezone

from fastapi import FastAPI, Request, Response

TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")
DEFAULT_PORT = 8787
PENDING_CAP = 200
ACK_MAX_IDS = 500
ACK_MAX_BYTES = 16 * 1024
MIN_TOKEN_CHARS = 32

ROW_FIELDS = ("id", "dedupe_key", "event_type", "phone", "message", "received", "received_at")


def ensure_tailscale_host(host: str) -> None:
    """Raise ValueError unless host is an IP address inside Tailscale's range."""
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        raise ValueError("listen address must be a Tailscale IP, not a name")
    if address not in TAILSCALE_NET:
        raise ValueError(f"refusing to listen on {host}: not a Tailscale address")


def _now() -> str:
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat()


def _token_ok(header: str, token: str) -> bool:
    expected = f"Bearer {token}"
    return hmac.compare_digest(expected.encode(), (header or "").encode())


def create_app(db_path: str, token: str) -> FastAPI:
    app = FastAPI(title="Sellbird HP sync (internal)", docs_url=None,
                  redoc_url=None, openapi_url=None)
    configured = len(token or "") >= MIN_TOKEN_CHARS

    def _gate(request: Request) -> Response | None:
        if not configured:
            return Response(status_code=503)
        if not _token_ok(request.headers.get("authorization", ""), token):
            return Response(status_code=401)
        return None

    @app.get("/sync/pending")
    async def pending(request: Request, limit: int = 50) -> Response:
        refused = _gate(request)
        if refused is not None:
            return refused
        limit = max(0, min(int(limit), PENDING_CAP))
        con = sqlite3.connect(db_path)
        try:
            stops = con.execute(
                f"SELECT {', '.join(ROW_FIELDS)} FROM inbound_queue "
                "WHERE status = 'pending' AND event_type = 'stop' ORDER BY id").fetchall()
            others = con.execute(
                f"SELECT {', '.join(ROW_FIELDS)} FROM inbound_queue "
                "WHERE status = 'pending' AND event_type != 'stop' ORDER BY id LIMIT ?",
                (limit,)).fetchall()
        finally:
            con.close()
        rows = [dict(zip(ROW_FIELDS, r)) for r in stops + others]
        return Response(content=json.dumps(rows), media_type="application/json")

    @app.post("/sync/ack")
    async def ack(request: Request) -> Response:
        refused = _gate(request)
        if refused is not None:
            return refused
        raw = bytearray()
        async for chunk in request.stream():
            raw.extend(chunk)
            if len(raw) > ACK_MAX_BYTES:
                return Response(status_code=413)
        try:
            body = json.loads(bytes(raw).decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return Response(status_code=400)
        ids = body.get("ids") if isinstance(body, dict) else None
        if not isinstance(ids, list) or len(ids) > ACK_MAX_IDS:
            return Response(status_code=400)
        if not all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
            return Response(status_code=400)
        if not ids:
            return Response(content=json.dumps({"acked": 0}), media_type="application/json")
        con = sqlite3.connect(db_path)
        try:
            with con:
                cursor = con.execute(
                    f"UPDATE inbound_queue SET status = 'processed', processed_at = ? "
                    f"WHERE status = 'pending' AND id IN ({', '.join('?' * len(ids))})",
                    (_now(), *ids))
                acked = cursor.rowcount
        finally:
            con.close()
        return Response(content=json.dumps({"acked": acked}), media_type="application/json")

    return app
