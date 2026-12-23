"""Standalone EZ Texting webhook receiver (internal only; not deployed, not exposed).

Only receives, verifies, deduplicates and queues. It never processes replies,
never sends texts, and never touches the Sellbird database. Imports nothing
from the sellbird package; the pieces are in this folder (stop.py,
dedupe_store.py).

Responses:
  204 stored, or an unhandled event type (not stored)
  200 duplicate (same body already queued)
  400 unreadable JSON, or no valid phone number
  401 missing or wrong X-Signature-256
  413 body over 64 KB
  503 webhook secret not configured
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
from datetime import datetime, timezone

from fastapi import FastAPI, Request, Response

from dedupe_store import enqueue
from stop import is_stop

MAX_BODY_BYTES = 64 * 1024
EVENTS = ("inbound_text.received", "keyword.opt_in")


def normalise_phone(value: str) -> str:
    """E.164 from a number that starts with '+', or a 10/11-digit North American
    number. Anything else is '' (rejected)."""
    raw = str(value or "").strip()
    digits = re.sub(r"\D", "", raw)
    if raw.startswith("+") and 8 <= len(digits) <= 15 and not digits.startswith("0"):
        return "+" + digits
    if len(digits) == 10:
        return "+1" + digits
    if len(digits) == 11 and digits.startswith("1"):
        return "+" + digits
    return ""


def signature_ok(raw: bytes, header: str, secret: str) -> bool:
    if not secret or not header:
        return False
    expected = base64.b64encode(hmac.new(secret.encode(), raw, hashlib.sha256).digest()).decode()
    return hmac.compare_digest(expected, header.strip())


def classify(payload: dict) -> str:
    if payload.get("type") == "keyword.opt_in":
        return "opt_in"
    message = str(payload.get("message") or "")
    if payload.get("optOut") is True or is_stop(message):
        return "stop"
    if re.fullmatch(r"\s*help\W*", message, re.I):
        return "help"
    return "in"


async def _read_limited(request: Request) -> bytes | None:
    """The body, or None when it is over the limit. Never reads more than the limit + 1."""
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        return None
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_BODY_BYTES:
            return None
    return bytes(body)


def create_app(db_path: str, secret: str) -> FastAPI:
    app = FastAPI(title="Sellbird EZ Texting receiver (internal)", docs_url=None,
                  redoc_url=None, openapi_url=None)

    @app.post("/webhooks/eztexting")
    async def eztexting_callback(request: Request) -> Response:
        if not secret:
            return Response(status_code=503)
        raw = await _read_limited(request)
        if raw is None:
            return Response(status_code=413)
        if not signature_ok(raw, request.headers.get("X-Signature-256", ""), secret):
            return Response(status_code=401)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return Response(status_code=400)
        if not isinstance(payload, dict):
            return Response(status_code=400)
        if payload.get("type") not in EVENTS:
            return Response(status_code=204)
        phone = normalise_phone(str(payload.get("fromNumber") or ""))
        if not phone:
            return Response(status_code=400)
        stamp = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
        result = enqueue(
            db_path, raw,
            event_type=classify(payload),
            phone=phone,
            message=str(payload.get("message") or ""),
            received=str(payload.get("received") or ""),
            received_at=stamp,
        )
        return Response(status_code=204 if result == "stored" else 200)

    return app
