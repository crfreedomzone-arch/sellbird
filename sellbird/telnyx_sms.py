"""Telnyx SMS adapter, isolated. Nothing imports this yet: it is not in config, campaigns
or texting, and no provider is switched. Activating it is a separate, explicit decision.

Send: POST https://api.telnyx.com/v2/messages with an Idempotency-Key per attempt.
Receive: message.received webhooks, verified with Ed25519 over "{timestamp}|{raw body}",
deduplicated by data.id (Telnyx may deliver the same event more than once).

Error rule, same as EZ Texting: a 4xx that Telnyx lists as not retryable is definitive
(the message was not sent). Timeouts, 429, 5xx and anything unexpected are ambiguous
and must be recorded as unknown, never resent automatically."""

from __future__ import annotations

import base64
import json
import re
import sqlite3
import time
from datetime import datetime, timezone

import httpx

from sellbird import consent
from sellbird.eztexting import INBOUND_TABLE, _classify, _consumer_for_phone

API_URL = "https://api.telnyx.com/v2/messages"
DEFINITIVE_STATUSES = frozenset({400, 401, 402, 403, 404, 422})
MAX_WEBHOOK_AGE_SECONDS = 300
E164 = re.compile(r"^\+[1-9]\d{6,14}$")
TIMESTAMP = re.compile(r"^\d+$")
MAX_IDEMPOTENCY_KEY = 128

# Safety switch. False until Telnyx is explicitly authorized for live sending. While it is
# False, send() refuses any call that would reach the real API (no transport injected).
# Tests inject a transport, so they never reach the network with this switch off.
LIVE_SENDING_AUTHORIZED = False


class TelnyxError(Exception):
    def __init__(self, message: str, *, definitive: bool = False):
        super().__init__(message)
        self.definitive = definitive


def send(api_key: str, *, to: str, from_number: str, text: str, idempotency_key: str,
         transport: httpx.BaseTransport | None = None, timeout: float = 10.0) -> str:
    """Send one SMS. Returns the Telnyx message id. Raises TelnyxError.

    ``idempotency_key`` is required. It must come from the outbox row of this message and
    stay the same on every attempt at it, so a retry can never create a second text. No
    key is ever generated here. Refused before any request while LIVE_SENDING_AUTHORIZED
    is False and no test transport is given."""
    if transport is None and not LIVE_SENDING_AUTHORIZED:
        raise TelnyxError("Telnyx sending is switched off: not authorized", definitive=True)
    if not api_key or not api_key.strip():
        raise TelnyxError("no API key", definitive=True)
    if not E164.match(to or "") or not E164.match(from_number or ""):
        raise TelnyxError("numbers must be E.164", definitive=True)
    if not (text or "").strip():
        raise TelnyxError("empty text", definitive=True)
    if not isinstance(idempotency_key, str) or not idempotency_key.strip() \
            or len(idempotency_key) > MAX_IDEMPOTENCY_KEY:
        raise TelnyxError("idempotency key missing or invalid", definitive=True)
    key = idempotency_key
    headers = {"Authorization": f"Bearer {api_key}", "Idempotency-Key": key,
               "Content-Type": "application/json"}
    body = {"to": to, "from": from_number, "text": text, "type": "SMS"}
    try:
        with httpx.Client(transport=transport, timeout=timeout) as client:
            response = client.post(API_URL, headers=headers, content=json.dumps(body))
    except httpx.HTTPError as exc:
        # Timeout or dropped connection: we do not know whether Telnyx accepted it.
        raise TelnyxError(f"telnyx unreachable ({type(exc).__name__})", definitive=False) from None
    if response.status_code == 200:
        try:
            return str(response.json()["data"]["id"])
        except (ValueError, KeyError, TypeError):
            raise TelnyxError("unexpected response shape", definitive=False) from None
    raise TelnyxError(f"telnyx answered {response.status_code}",
                      definitive=response.status_code in DEFINITIVE_STATUSES)


def verify_webhook(raw: bytes, signature_b64: str, timestamp: str, public_key_b64: str,
                   now: float | None = None) -> bool:
    """True only for a fresh, correctly signed body. Fails closed on any problem."""
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError:
        return False
    # Same rule as the official Telnyx Node SDK: digits only, nothing else.
    if not isinstance(timestamp, str) or not TIMESTAMP.match(timestamp):
        return False
    try:
        ts = int(timestamp)
    except (TypeError, ValueError):
        return False
    current = time.time() if now is None else now
    if abs(current - ts) > MAX_WEBHOOK_AGE_SECONDS:
        return False
    try:
        # Telnyx gives the public key as base64 of the RAW 32-byte Ed25519 key (confirmed in
        # the official Node and Go SDKs). A DER/SPKI wrapper (44 bytes for Ed25519) is refused.
        raw_key = base64.b64decode(public_key_b64, validate=True)
        signature = base64.b64decode(signature_b64, validate=True)
        if len(raw_key) != 32 or len(signature) != 64:
            return False
        key = Ed25519PublicKey.from_public_bytes(raw_key)
        key.verify(signature, f"{timestamp}|".encode() + raw)
        return True
    except (ValueError, InvalidSignature, TypeError):
        return False


def parse_inbound(event: dict) -> dict | None:
    """The fields Sellbird needs from a message.received event, or None for any other event."""
    data = event.get("data") if isinstance(event, dict) else None
    if not isinstance(data, dict) or data.get("event_type") != "message.received":
        return None
    payload = data.get("payload") or {}
    sender = (payload.get("from") or {}).get("phone_number") or ""
    targets = payload.get("to") or []
    recipient = (targets[0] or {}).get("phone_number") if targets and isinstance(targets[0], dict) else ""
    event_id = data.get("id") or ""
    if not event_id or not sender:
        return None
    return {"event_id": str(event_id), "phone": consent.normalise_phone(sender) or "",
            "to": recipient or "", "text": str(payload.get("text") or ""),
            "occurred_at": str(data.get("occurred_at") or "")}


def receive(db_path: str, raw: bytes, *, signature: str, timestamp: str, public_key: str,
            now: float | None = None, received_at: datetime | None = None) -> str:
    """The only entry point for an inbound webhook body.

    The signature is checked before anything is parsed or stored. Returns 'stored',
    'duplicate', 'ignored' (verified but not a message) or 'rejected' (bad signature,
    stale timestamp, altered body or unreadable JSON). A rejected event writes nothing."""
    if not verify_webhook(raw, signature, timestamp, public_key, now=now):
        return "rejected"
    try:
        event = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return "rejected"
    return _store_inbound(db_path, event, now=received_at)


def _store_inbound(db_path: str, event: dict, *, now: datetime | None = None) -> str:
    """Record one event once (internal: call receive(), which verifies first).

    A STOP blocks the number and marks the matching consumer do-not-contact, the same
    as the EZ Texting path. Nothing is sent."""
    parsed = parse_inbound(event)
    if parsed is None or not parsed["phone"]:
        return "ignored"
    kind = _classify({"type": "message.received", "message": parsed["text"], "optOut": False})
    stamp = (now or datetime.now(timezone.utc)).replace(tzinfo=None).isoformat()
    con = sqlite3.connect(db_path)
    try:
        con.execute(INBOUND_TABLE)
        with con:
            consumer_id = _consumer_for_phone(con, parsed["phone"])
            cur = con.execute(
                "INSERT OR IGNORE INTO ez_inbound (dedupe_key, kind, phone, consumer_id, body, received, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (f"telnyx:{parsed['event_id']}", kind, parsed["phone"], consumer_id, parsed["text"][:1600],
                 parsed["occurred_at"], stamp))
            if cur.rowcount == 0:
                return "duplicate"
            if kind == "stop":
                # Upsert: a STOP upgrades an existing manual block to opted_out, which
                # unblock_phone never removes. Checked before any consent in consent.check.
                con.execute("INSERT INTO phone_blocks (phone, reason, source, created_at) "
                            "VALUES (?, 'opted_out', 'telnyx_stop', ?) "
                            "ON CONFLICT(phone) DO UPDATE SET reason = 'opted_out', source = 'telnyx_stop'",
                            (parsed["phone"], stamp))
                if consumer_id:
                    con.execute("UPDATE consumers SET do_not_contact = 1, updated_at = ? WHERE id = ?",
                                (stamp, consumer_id))
        return "stored"
    finally:
        con.close()
