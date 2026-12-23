"""Telnyx adapter, isolated: simulated transport, generated keys, temporary database.

No network call, no provider, no real SMS. Also checks the adapter is not wired into
the configuration, campaigns or texting, so nothing can use it by accident."""

import base64
import json
import pathlib
import sqlite3
import time

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization

from sellbird import telnyx_sms as T
from sellbird.eztexting import INBOUND_TABLE

TO = "+15550100201"
FROM = "+15550100200"
QKEY = "outbox-row-42"   # stands in for the outbox row id that the caller must pass
TOKEN = "TEST-KEY"


@pytest.fixture()
def live(monkeypatch):
    """Lift the safety switch for one test. Sends still need an injected transport."""
    monkeypatch.setattr(T, "LIVE_SENDING_AUTHORIZED", True)


def _transport(status=200, body=None, exc=None, seen=None):
    def handler(request):
        if seen is not None:
            seen.append(request)
        if exc is not None:
            raise exc
        return httpx.Response(status, json=body if body is not None else {"data": {"id": "msg-1"}})
    return httpx.MockTransport(handler)


# ── Send ──

def test_a_successful_send_returns_the_id_and_sends_an_idempotency_key():
    seen = []
    mid = T.send("KEY", to=TO, from_number=FROM, text="Hola", idempotency_key="11111111-2222-4333-8444-555555555555",
                 transport=_transport(seen=seen))
    assert mid == "msg-1"
    req = seen[0]
    assert req.headers["Authorization"] == "Bearer KEY"
    assert req.headers["Idempotency-Key"] == "11111111-2222-4333-8444-555555555555"
    body = json.loads(req.content)
    assert body == {"to": TO, "from": FROM, "text": "Hola", "type": "SMS"}


@pytest.mark.parametrize("status", [400, 401, 402, 403, 404, 422])
def test_a_listed_4xx_is_definitive_so_the_message_was_not_sent(status):
    with pytest.raises(T.TelnyxError) as err:
        T.send("KEY", to=TO, from_number=FROM, text="x", idempotency_key=QKEY, transport=_transport(status=status))
    assert err.value.definitive is True


@pytest.mark.parametrize("status", [429, 500, 503])
def test_rate_limit_and_server_errors_are_ambiguous_never_definitive(status):
    with pytest.raises(T.TelnyxError) as err:
        T.send("KEY", to=TO, from_number=FROM, text="x", idempotency_key=QKEY, transport=_transport(status=status))
    assert err.value.definitive is False


def test_a_timeout_is_ambiguous():
    with pytest.raises(T.TelnyxError) as err:
        T.send("KEY", to=TO, from_number=FROM, text="x", idempotency_key=QKEY, transport=_transport(exc=httpx.ReadTimeout("slow")))
    assert err.value.definitive is False


def test_a_success_without_an_id_is_ambiguous_not_a_clean_send():
    with pytest.raises(T.TelnyxError) as err:
        T.send("KEY", to=TO, from_number=FROM, text="x", idempotency_key=QKEY, transport=_transport(body={"nothing": True}))
    assert err.value.definitive is False


def test_bad_input_is_refused_before_any_request():
    seen = []
    for kwargs in ({"to": "555-0100", "from_number": FROM, "text": "x"},
                   {"to": TO, "from_number": "abc", "text": "x"},
                   {"to": TO, "from_number": FROM, "text": "   "}):
        with pytest.raises(T.TelnyxError):
            T.send("KEY", idempotency_key=QKEY, transport=_transport(seen=seen), **kwargs)
    with pytest.raises(T.TelnyxError):
        T.send("", to=TO, from_number=FROM, text="x", idempotency_key=QKEY, transport=_transport(seen=seen))
    assert seen == []


def test_the_key_never_appears_in_an_error_message():
    with pytest.raises(T.TelnyxError) as err:
        T.send("SUPERSECRETKEY", to=TO, from_number=FROM, text="x", idempotency_key=QKEY, transport=_transport(status=500))
    assert "SUPERSECRETKEY" not in str(err.value)


# ── Webhook signature ──

def _keys():
    private = Ed25519PrivateKey.generate()
    public_raw = private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return private, base64.b64encode(public_raw).decode()


def _signed(private, raw: bytes, ts: int):
    sig = private.sign(f"{ts}|".encode() + raw)
    return base64.b64encode(sig).decode()


def test_a_correctly_signed_fresh_body_verifies():
    private, pub = _keys()
    raw = b'{"data": {"id": "evt-1"}}'
    ts = int(time.time())
    assert T.verify_webhook(raw, _signed(private, raw, ts), str(ts), pub) is True


def test_a_tampered_body_is_refused():
    private, pub = _keys()
    ts = int(time.time())
    sig = _signed(private, b'{"a": 1}', ts)
    assert T.verify_webhook(b'{"a": 2}', sig, str(ts), pub) is False


def test_a_signature_from_another_key_is_refused():
    private, _ = _keys()
    _, other_pub = _keys()
    ts = int(time.time())
    assert T.verify_webhook(b"{}", _signed(private, b"{}", ts), str(ts), other_pub) is False


def test_an_old_timestamp_is_refused_even_with_a_valid_signature():
    private, pub = _keys()
    ts = int(time.time()) - 3600
    assert T.verify_webhook(b"{}", _signed(private, b"{}", ts), str(ts), pub) is False


def test_garbage_inputs_fail_closed():
    _, pub = _keys()
    assert T.verify_webhook(b"{}", "not base64!", str(int(time.time())), pub) is False
    assert T.verify_webhook(b"{}", "AAAA", "not-a-number", pub) is False
    assert T.verify_webhook(b"{}", "AAAA", str(int(time.time())), "not-a-key") is False


# ── Inbound events and storage ──

def _event(event_id, text, sender=TO, event_type="message.received"):
    return {"data": {"id": event_id, "event_type": event_type, "occurred_at": "2026-12-22T09:00:00Z",
                     "payload": {"from": {"phone_number": sender}, "to": [{"phone_number": FROM}],
                                 "text": text}}}


@pytest.fixture()
def db(tmp_path):
    import asyncio
    from sellbird.state import StateManager
    path = str(tmp_path / "telnyx.db")
    asyncio.run(StateManager(db_path=path).init_db())   # the real schema, with phone_blocks
    con = sqlite3.connect(path)
    con.execute(INBOUND_TABLE)
    con.commit()
    con.close()
    return path


def test_only_message_received_is_parsed():
    assert T.parse_inbound(_event("e1", "hola", event_type="message.sent")) is None
    parsed = T.parse_inbound(_event("e1", "Sí, me interesa"))
    assert parsed["event_id"] == "e1" and parsed["phone"] == TO and parsed["text"] == "Sí, me interesa"


def _recv(db, event, *, private=None, pub=None, ts=None, body=None):
    """Sign an event the way Telnyx does and pass it through receive() (the only entry point)."""
    if private is None:
        private, pub = _keys()
    raw = body if body is not None else json.dumps(event).encode()
    ts = int(time.time()) if ts is None else ts
    return T.receive(db, raw, signature=_signed(private, raw, ts), timestamp=str(ts), public_key=pub)


def test_the_same_event_twice_is_stored_once(db):
    assert _recv(db, _event("e2", "Sí")) == "stored"
    assert _recv(db, _event("e2", "Sí")) == "duplicate"
    con = sqlite3.connect(db)
    assert con.execute("SELECT COUNT(*) FROM ez_inbound").fetchone()[0] == 1


def test_a_stop_blocks_the_number_and_is_stored_as_stop(db):
    assert _recv(db, _event("e3", "STOP")) == "stored"
    con = sqlite3.connect(db)
    assert con.execute("SELECT kind FROM ez_inbound").fetchone()[0] == "stop"
    assert con.execute("SELECT COUNT(*) FROM phone_blocks WHERE phone = ?", (TO,)).fetchone()[0] == 1


def test_an_unrelated_event_is_ignored_and_writes_nothing(db):
    assert _recv(db, _event("e4", "x", event_type="message.finalized")) == "ignored"
    con = sqlite3.connect(db)
    assert con.execute("SELECT COUNT(*) FROM ez_inbound").fetchone()[0] == 0


# ── Isolation: nothing in production uses the adapter yet ──

def test_the_adapter_is_not_wired_into_config_campaigns_or_texting():
    root = pathlib.Path(__file__).resolve().parents[1] / "sellbird"
    for name in ("config.py", "campaigns.py", "texting.py", "main.py", "cli.py"):
        assert "telnyx" not in (root / name).read_text(encoding="utf-8").lower(), name


# ── Real key format (confirmed in the official Telnyx Node and Go SDKs) ──

# The example public key printed in Telnyx's official Node SDK webhook example. It is a
# documentation value, not a secret; it is used only to check the format.
TELNYX_DOC_EXAMPLE_KEY = "eu2zvPjhY6odxV34Z/EsRiERvTodkev4Fq0SlK90Izg="


def test_the_documented_key_is_base64_of_a_raw_32_byte_ed25519_key():
    raw = base64.b64decode(TELNYX_DOC_EXAMPLE_KEY, validate=True)
    assert len(raw) == 32
    Ed25519PrivateKey.generate().public_key()          # library loads raw keys
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    Ed25519PublicKey.from_public_bytes(raw)            # no exception


def test_a_key_wrapped_in_der_spki_is_refused_even_with_a_valid_signature():
    private, _ = _keys()
    spki = private.public_key().public_bytes(serialization.Encoding.DER,
                                             serialization.PublicFormat.SubjectPublicKeyInfo)
    assert len(spki) == 44
    ts = int(time.time())
    sig = _signed(private, b"{}", ts)
    assert T.verify_webhook(b"{}", sig, str(ts), base64.b64encode(spki).decode()) is False


def test_a_key_of_the_wrong_length_is_refused():
    private, _ = _keys()
    ts = int(time.time())
    short = base64.b64encode(b"x" * 31).decode()
    assert T.verify_webhook(b"{}", _signed(private, b"{}", ts), str(ts), short) is False


def test_a_signature_of_the_wrong_length_is_refused():
    private, pub = _keys()
    ts = int(time.time())
    short_sig = base64.b64encode(b"s" * 63).decode()
    assert T.verify_webhook(b"{}", short_sig, str(ts), pub) is False


def test_the_signature_covers_the_timestamp_not_only_the_body():
    private, pub = _keys()
    ts = int(time.time())
    sig = _signed(private, b"{}", ts)
    assert T.verify_webhook(b"{}", sig, str(ts + 1), pub) is False


def test_a_signature_over_the_body_alone_without_the_timestamp_prefix_is_refused():
    private, pub = _keys()
    ts = int(time.time())
    no_prefix = base64.b64encode(private.sign(b"{}")).decode()
    assert T.verify_webhook(b"{}", no_prefix, str(ts), pub) is False


def test_the_window_is_symmetric_five_minutes_past_or_future():
    private, pub = _keys()
    now = 1_800_000_000.0
    ts_future_ok = int(now) + 300
    ts_future_no = int(now) + 301
    for ts, expected in ((ts_future_ok, True), (ts_future_no, False)):
        sig = _signed(private, b"{}", ts)
        assert T.verify_webhook(b"{}", sig, str(ts), pub, now=now) is expected


# ── Gap 5: nothing is stored unless the signature is verified first ──

def test_an_unsigned_or_forged_event_is_rejected_and_writes_nothing(db):
    private, pub = _keys()
    raw = json.dumps(_event("forged-1", "Sí")).encode()
    assert T.receive(db, raw, signature="AAAA", timestamp=str(int(time.time())), public_key=pub) == "rejected"
    con = sqlite3.connect(db)
    assert con.execute("SELECT COUNT(*) FROM ez_inbound").fetchone()[0] == 0


def test_an_altered_body_is_rejected_and_writes_nothing(db):
    private, pub = _keys()
    ts = int(time.time())
    signed_raw = json.dumps(_event("alt-1", "Sí")).encode()
    tampered = json.dumps(_event("alt-1", "STOP")).encode()
    sig = _signed(private, signed_raw, ts)
    assert T.receive(db, tampered, signature=sig, timestamp=str(ts), public_key=pub) == "rejected"
    con = sqlite3.connect(db)
    assert con.execute("SELECT COUNT(*) FROM phone_blocks WHERE phone = ?", (TO,)).fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM ez_inbound").fetchone()[0] == 0


def test_a_stale_timestamp_is_rejected_and_writes_nothing(db):
    private, pub = _keys()
    raw = json.dumps(_event("old-1", "Sí")).encode()
    ts = int(time.time()) - 3600
    assert T.receive(db, raw, signature=_signed(private, raw, ts), timestamp=str(ts), public_key=pub) == "rejected"
    con = sqlite3.connect(db)
    assert con.execute("SELECT COUNT(*) FROM ez_inbound").fetchone()[0] == 0


def test_a_correctly_signed_event_is_stored(db):
    assert _recv(db, _event("ok-1", "Sí, me interesa")) == "stored"


def test_unreadable_json_with_a_valid_signature_is_rejected(db):
    private, pub = _keys()
    raw = b"not json at all"
    ts = int(time.time())
    assert T.receive(db, raw, signature=_signed(private, raw, ts), timestamp=str(ts), public_key=pub) == "rejected"


# ── Gap 4: a Telnyx STOP also marks the matching consumer do-not-contact ──

def test_a_telnyx_stop_marks_the_matching_consumer_do_not_contact(db):
    con = sqlite3.connect(db)
    con.execute("INSERT INTO consumers (id, full_name, phone, relation, interest_line, import_status, "
                "source_sheet, source_row, import_batch_id, do_not_contact) "
                "VALUES ('cons-stop', 'Ficticia Stop', ?, 'x', 'aca', 'ok', 't.xlsx', 2, 'b', 0)", (TO,))
    con.commit()
    con.close()
    assert _recv(db, _event("stop-1", "STOP")) == "stored"
    con = sqlite3.connect(db)
    assert con.execute("SELECT do_not_contact FROM consumers WHERE id = 'cons-stop'").fetchone()[0] == 1
    assert con.execute("SELECT consumer_id FROM ez_inbound WHERE dedupe_key = 'telnyx:stop-1'").fetchone()[0] == "cons-stop"


# ── Gap 6: a timeout produces exactly one request, never a retry ──

def test_a_timeout_makes_exactly_one_request_and_is_ambiguous():
    calls = []

    def handler(request):
        calls.append(request)
        raise httpx.ReadTimeout("slow")
    with pytest.raises(T.TelnyxError) as err:
        T.send("KEY", to=TO, from_number=FROM, text="x", idempotency_key=QKEY, transport=httpx.MockTransport(handler))
    assert len(calls) == 1 and err.value.definitive is False


# ── Idempotency key is required and comes from the queue ──

def test_a_send_without_an_idempotency_key_is_refused_before_any_request():
    seen = []
    with pytest.raises(TypeError):
        T.send("KEY", to=TO, from_number=FROM, text="x", transport=_transport(seen=seen))
    assert seen == []


@pytest.mark.parametrize("bad_key", ["", "   ", "k" * 129])
def test_a_blank_or_oversized_idempotency_key_is_refused_before_any_request(bad_key):
    seen = []
    with pytest.raises(T.TelnyxError) as err:
        T.send("KEY", to=TO, from_number=FROM, text="x", idempotency_key=bad_key, transport=_transport(seen=seen))
    assert err.value.definitive is True and seen == []


def test_a_retry_sends_the_same_key_as_the_first_attempt():
    """Timeout, then a retry of the same queued message: both requests carry the queue key."""
    seen = []
    answers = [httpx.ReadTimeout("slow"), None]

    def handler(request):
        seen.append(request)
        answer = answers.pop(0)
        if answer is not None:
            raise answer
        return httpx.Response(200, json={"data": {"id": "msg-2"}})
    transport = httpx.MockTransport(handler)
    with pytest.raises(T.TelnyxError) as first:
        T.send("KEY", to=TO, from_number=FROM, text="x", idempotency_key=QKEY, transport=transport)
    assert first.value.definitive is False
    assert T.send("KEY", to=TO, from_number=FROM, text="x", idempotency_key=QKEY, transport=transport) == "msg-2"
    assert [r.headers["Idempotency-Key"] for r in seen] == [QKEY, QKEY]


# ── Safety switch: no live send without an explicit authorization ──

def test_without_authorization_a_send_never_reaches_the_network(monkeypatch):
    def no_client(*args, **kwargs):
        raise AssertionError("httpx.Client was built: a live request would have been made")
    monkeypatch.setattr(T.httpx, "Client", no_client)
    assert T.LIVE_SENDING_AUTHORIZED is False
    with pytest.raises(T.TelnyxError) as err:
        T.send(TOKEN, to=TO, from_number=FROM, text="x", idempotency_key=QKEY)
    assert err.value.definitive is True and "switched off" in str(err.value)


def test_authorization_alone_still_needs_the_injected_test_transport_or_it_is_live(monkeypatch, live):
    """With the switch on and no transport, the call is allowed to go to the network: that
    is the production path, so it is only reached after the explicit authorization above."""
    built = []

    class Stop(Exception):
        pass

    def client(*args, **kwargs):
        built.append(True)
        raise Stop()
    monkeypatch.setattr(T.httpx, "Client", client)
    with pytest.raises(Stop):
        T.send(TOKEN, to=TO, from_number=FROM, text="x", idempotency_key=QKEY)
    assert built == [True]


# ── A STOP beats any earlier block or yes ──

def test_a_manual_block_then_stop_becomes_permanent_and_cannot_be_unblocked(db):
    import asyncio
    from types import SimpleNamespace
    from sellbird import consent
    from sellbird.state import StateManager

    con = sqlite3.connect(db)
    con.execute("INSERT INTO phone_blocks (phone, reason, source, created_at) "
                "VALUES (?, 'manual', 'operator', '2026-12-01T00:00:00')", (TO,))
    con.execute("INSERT INTO consents (id, phone, channel, status, source, created_at) "
                "VALUES ('yes-1', ?, 'sms', 'granted', 'written', '2026-12-02T00:00:00')", (TO,))
    con.commit()
    con.close()

    assert _recv(db, _event("stop-manual", "STOP")) == "stored"
    state = StateManager(db_path=db)
    assert asyncio.run(state.phone_blocked(TO)) == "opted_out"
    assert asyncio.run(state.unblock_phone(TO)) is False
    assert asyncio.run(state.phone_blocked(TO)) == "opted_out"

    decision = asyncio.run(consent.check(state, SimpleNamespace(), channel="sms", phone=TO))
    assert decision.allowed is False and decision.code == consent.DO_NOT_CONTACT


def test_a_stop_is_not_downgraded_by_a_later_manual_block(db):
    import asyncio
    from sellbird.state import StateManager
    assert _recv(db, _event("stop-2", "STOP")) == "stored"
    asyncio.run(StateManager(db_path=db).block_phone(TO, reason="manual", source="operator"))
    assert asyncio.run(StateManager(db_path=db).phone_blocked(TO)) == "opted_out"
    assert asyncio.run(StateManager(db_path=db).unblock_phone(TO)) is False
