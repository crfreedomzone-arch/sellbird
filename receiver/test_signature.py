"""Signature test vector for the EZ Texting webhook, for running in staging on the HP.

Checks the documented algorithm with the standard library only: base64 of
HMAC-SHA256 over the raw body, keyed with the subscription secret. It does not
import sellbird; the project's own signature_ok is covered in the Sellbird
test suite. Fictional data only, from the vendor's published test vector."""

import base64
import hashlib
import hmac

SECRET = b"a-long-random-string"
EXPECTED = "mMwnBtaKRt9Ufa3/WSqCAsjqx84zdB1iS3aLou4Wqbg="

# Compact JSON, no spaces, keys in this order (reconstructed; verified locally).
BODY = (
    b'{"id":"128461504003","type":"inbound_text.received","fromNumber":"15551234567",'
    b'"toNumber":"18885550199","message":"Thanks, got it!",'
    b'"received":"2026-11-05T18:26:42.117Z","optIn":false,"optOut":false}'
)


def _sign(body: bytes, secret: bytes = SECRET) -> str:
    return base64.b64encode(hmac.new(secret, body, hashlib.sha256).digest()).decode()


def _accept(body: bytes, header: str, secret: bytes = SECRET) -> bool:
    return bool(header) and hmac.compare_digest(_sign(body, secret), header.strip())


def test_vector_matches():
    assert _sign(BODY) == EXPECTED


def test_accepts_the_vector():
    assert _accept(BODY, EXPECTED)


def test_rejects_changed_body_wrong_secret_and_empty_header():
    assert not _accept(BODY + b" ", EXPECTED)
    assert not _accept(BODY, EXPECTED, secret=b"other")
    assert not _accept(BODY, "")


def test_pretty_printed_body_does_not_match():
    spaced = b'{"id": "128461504003", "type": "inbound_text.received"}'
    assert _sign(spaced) != _sign(BODY)
