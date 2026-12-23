"""Telnyx webhook signature check (Ed25519). Standalone: imports nothing from sellbird.

Telnyx signs "{telnyx-timestamp}|{raw body}" with Ed25519 and sends the signature
base64-encoded in telnyx-signature-ed25519. The public key is base64 of the RAW
32-byte key (confirmed in the official Telnyx Node and Go SDKs). A DER/SPKI wrapper is
refused. The timestamp must be within 5 minutes, past or future.

Fails closed: any problem returns False. This is NOT the EZ Texting HMAC check."""

from __future__ import annotations

import base64
import time

MAX_AGE_SECONDS = 300


def verify(raw: bytes, signature_b64: str, timestamp: str, public_key_b64: str,
           now: float | None = None) -> bool:
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError:
        return False
    try:
        ts = int(timestamp)
    except (TypeError, ValueError):
        return False
    current = time.time() if now is None else now
    if abs(current - ts) > MAX_AGE_SECONDS:
        return False
    try:
        raw_key = base64.b64decode(public_key_b64, validate=True)
        signature = base64.b64decode(signature_b64, validate=True)
        if len(raw_key) != 32 or len(signature) != 64:
            return False
        Ed25519PublicKey.from_public_bytes(raw_key).verify(signature, f"{timestamp}|".encode() + raw)
        return True
    except (ValueError, InvalidSignature, TypeError):
        return False
