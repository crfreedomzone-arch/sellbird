"""Standalone Telnyx webhook receiver (internal only; not deployed, not exposed).

Only receives, verifies, deduplicates and queues. It never replies, never sends texts,
and never touches the Sellbird database. Imports nothing from the sellbird package.
The pieces are here: telnyx_verify.py (Ed25519), dedupe_store.py (explicit key
"telnyx:" + data.id) and stop.py (the same STOP rule as sellbird/consent.py).

Responses:
  204 stored, or a verified event that is not a message (not stored)
  200 duplicate (this data.id is already queued)
  400 unreadable JSON, no valid event id, or no valid phone number
  401 missing or wrong signature, stale timestamp, or altered body
  413 body over 64 KB
  503 public key not configured
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from fastapi import FastAPI, Request, Response

from dedupe_store import enqueue, explicit_key
from stop import is_stop
from telnyx_verify import verify

MAX_BODY_BYTES = 64 * 1024
MESSAGE_EVENT = "message.received"
HELP = re.compile(r"\s*help\W*", re.IGNORECASE)


def normalise_phone(value: str) -> str:
    """E.164 from a '+' number, or a 10/11-digit North American number. Anything else is ''."""
    raw = str(value or "").strip()
    digits = re.sub(r"\D", "", raw)
    if raw.startswith("+") and 8 <= len(digits) <= 15 and not digits.startswith("0"):
        return "+" + digits
    if len(digits) == 10:
        return "+1" + digits
    if len(digits) == 11 and digits.startswith("1"):
        return "+" + digits
    return ""


def classify(text: str) -> str:
    """Telnyx sends no opt-out flag: only the text decides. 'stop', 'help' or 'in'."""
    if is_stop(text):
        return "stop"
    if HELP.fullmatch(text or ""):
        return "help"
    return "in"


async def _read_limited(request: Request) -> bytes | None:
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        return None
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_BODY_BYTES:
            return None
    return bytes(body)


def create_app(db_path: str, public_key: str) -> FastAPI:
    app = FastAPI(title="Sellbird Telnyx receiver (internal)", docs_url=None,
                  redoc_url=None, openapi_url=None)

    @app.post("/webhooks/telnyx")
    async def telnyx_callback(request: Request) -> Response:
        if not public_key:
            return Response(status_code=503)
        raw = await _read_limited(request)
        if raw is None:
            return Response(status_code=413)
        # Verify before anything is parsed or stored.
        if not verify(raw, request.headers.get("telnyx-signature-ed25519", ""),
                      request.headers.get("telnyx-timestamp", ""), public_key):
            return Response(status_code=401)
        try:
            event = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return Response(status_code=400)
        data = event.get("data") if isinstance(event, dict) else None
        if not isinstance(data, dict):
            return Response(status_code=400)
        if data.get("event_type") != MESSAGE_EVENT:
            return Response(status_code=204)
        try:
            dedupe_id = explicit_key("telnyx:", data.get("id"))
        except ValueError:
            return Response(status_code=400)
        payload = data.get("payload")
        if not isinstance(payload, dict):
            return Response(status_code=400)
        origin = payload.get("from")
        sender = origin.get("phone_number") if isinstance(origin, dict) else ""
        phone = normalise_phone(str(sender or ""))
        if not phone:
            return Response(status_code=400)
        text = str(payload.get("text") or "")
        stamp = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
        result = enqueue(
            db_path, raw,
            event_type=classify(text),
            phone=phone,
            message=text,
            received=str(data.get("occurred_at") or ""),
            received_at=stamp,
            dedupe_id=dedupe_id,
        )
        return Response(status_code=204 if result == "stored" else 200)

    return app
