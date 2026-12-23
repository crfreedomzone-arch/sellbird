"""EZ Texting: signature, webhook storage, STOP, history, and sending through a fake HTTP client.

No network and no real texts: the HTTP client is a fake and the database is temporary."""

import asyncio
import json
import sqlite3

import pytest

from sellbird import eztexting
from sellbird.eztexting import EzTextingClient, EzTextingError

SECRET = "a-long-random-string"
VECTOR_BODY = (b'{"id":"128461504003","type":"inbound_text.received","fromNumber":"15551234567",'
               b'"toNumber":"18885550199","message":"Thanks, got it!","received":"2026-11-05T18:26:42.117Z",'
               b'"optIn":false,"optOut":false}')
VECTOR_SIG = "mMwnBtaKRt9Ufa3/WSqCAsjqx84zdB1iS3aLou4Wqbg="


@pytest.fixture
def db(tmp_path):
    path = str(tmp_path / "t.db")
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE consumers (id TEXT PRIMARY KEY, phone TEXT DEFAULT '',
          import_status TEXT DEFAULT 'active', do_not_contact INTEGER DEFAULT 0, updated_at TEXT DEFAULT '');
        CREATE TABLE phone_blocks (phone TEXT PRIMARY KEY, reason TEXT DEFAULT 'manual',
          source TEXT DEFAULT '', created_at TEXT);
        INSERT INTO consumers (id, phone) VALUES ('c1', '(972) 555-0100');
        INSERT INTO consumers (id, phone, import_status) VALUES ('t1', '(972) 555-0199', 'test_record');
    """)
    con.commit()
    con.close()
    return path


def _body(**fields):
    base = {"id": "1", "type": "inbound_text.received", "fromNumber": "19725550100",
            "toNumber": "18885550199", "message": "Hola, quiero info", "received": "2026-12-20T10:00:00.000Z",
            "optIn": False, "optOut": False}
    base.update(fields)
    return json.dumps(base).encode()


def _sign(raw, secret=SECRET):
    import base64, hashlib, hmac
    return base64.b64encode(hmac.new(secret.encode(), raw, hashlib.sha256).digest()).decode()


def test_signature_matches_the_published_vector():
    assert eztexting.signature_ok(VECTOR_BODY, VECTOR_SIG, SECRET)


def test_signature_rejects_wrong_secret_body_or_empty():
    assert not eztexting.signature_ok(VECTOR_BODY, VECTOR_SIG, "other-secret")
    assert not eztexting.signature_ok(VECTOR_BODY + b" ", VECTOR_SIG, SECRET)
    assert not eztexting.signature_ok(VECTOR_BODY, "", SECRET)
    assert not eztexting.signature_ok(VECTOR_BODY, VECTOR_SIG, "")


def test_no_secret_configured_is_503(db):
    assert eztexting.handle_inbound(db, _body(), _sign(_body()), "") == 503


def test_bad_signature_is_401_and_stores_nothing(db):
    raw = _body()
    assert eztexting.handle_inbound(db, raw, "bad", SECRET) == 401
    con = sqlite3.connect(db)
    assert con.execute("SELECT COUNT(*) FROM ez_inbound").fetchone()[0] == 0 if _table(con) else True
    con.close()


def _table(con):
    return con.execute("SELECT name FROM sqlite_master WHERE name='ez_inbound'").fetchone() is not None


def test_inbound_text_is_stored_once_and_linked_to_the_lead(db):
    raw = _body()
    assert eztexting.handle_inbound(db, raw, _sign(raw), SECRET) == 204
    # The same callback again (EZ Texting retries) is not stored twice.
    assert eztexting.handle_inbound(db, raw, _sign(raw), SECRET) == 200
    rows = eztexting.history(db, "c1")
    assert len(rows) == 1
    assert rows[0]["kind"] == "in"
    assert rows[0]["body"] == "Hola, quiero info"


def test_test_record_is_never_linked(db):
    raw = _body(fromNumber="19725550199")
    eztexting.handle_inbound(db, raw, _sign(raw), SECRET)
    assert eztexting.history(db, "t1") == []


def test_a_stop_upgrades_an_earlier_manual_block_and_it_cannot_be_unblocked(db):
    con = sqlite3.connect(db)
    con.execute("INSERT INTO phone_blocks (phone, reason, source, created_at) "
                "VALUES ('+19725550100', 'manual', 'operator', '2026-12-01T00:00:00')")
    con.commit()
    con.close()
    raw = _body(id="9", message="STOP")
    assert eztexting.handle_inbound(db, raw, _sign(raw), SECRET) == 204
    from sellbird.state import StateManager
    state = StateManager(db_path=db)
    assert asyncio.run(state.phone_blocked("+19725550100")) == "opted_out"
    assert asyncio.run(state.unblock_phone("+19725550100")) is False
    assert asyncio.run(state.phone_blocked("+19725550100")) == "opted_out"


def test_stop_blocks_the_number_and_the_lead(db):
    raw = _body(id="2", message="STOP")
    assert eztexting.handle_inbound(db, raw, _sign(raw), SECRET) == 204
    con = sqlite3.connect(db)
    assert con.execute("SELECT COUNT(*) FROM phone_blocks WHERE phone = '+19725550100'").fetchone()[0] == 1
    assert con.execute("SELECT do_not_contact FROM consumers WHERE id = 'c1'").fetchone()[0] == 1
    con.close()
    assert eztexting.history(db, "c1")[0]["kind"] == "stop"


def test_platform_opt_out_flag_counts_as_stop(db):
    raw = _body(id="3", message="ok", optOut=True)
    eztexting.handle_inbound(db, raw, _sign(raw), SECRET)
    assert eztexting.history(db, "c1")[0]["kind"] == "stop"


def test_help_is_recorded_without_any_reply(db):
    raw = _body(id="4", message="HELP")
    eztexting.handle_inbound(db, raw, _sign(raw), SECRET)
    assert eztexting.history(db, "c1")[0]["kind"] == "help"


def test_keyword_opt_in_is_recorded_but_is_not_consent(db):
    raw = _body(id="5", type="keyword.opt_in", message="JOIN")
    assert eztexting.handle_inbound(db, raw, _sign(raw), SECRET) == 204
    con = sqlite3.connect(db)
    assert con.execute("SELECT COUNT(*) FROM phone_blocks").fetchone()[0] == 0
    con.close()
    assert eztexting.history(db, "c1")[0]["kind"] == "opt_in"


def test_unknown_event_and_unreadable_body_are_handled(db):
    raw = _body(id="6", type="contact.created")
    assert eztexting.handle_inbound(db, raw, _sign(raw), SECRET) == 204
    junk = b"not json"
    assert eztexting.handle_inbound(db, junk, _sign(junk), SECRET) == 400


class FakeResp:
    def __init__(self, status, body):
        self.status_code = status
        self._body = body

    def json(self):
        return self._body


class FakeHTTP:
    def __init__(self, status=201, body=None, boom=None):
        self.status, self.body, self.boom = status, body or {"id": "128443910003"}, boom
        self.calls = []

    async def request(self, method, url, headers=None, json=None):
        self.calls.append({"method": method, "url": url, "headers": headers, "json": json})
        if self.boom:
            raise self.boom
        return FakeResp(self.status, self.body)


def test_send_posts_to_the_official_endpoint_with_basic_auth():
    http = FakeHTTP()
    client = EzTextingClient("ezk_test", "secret", http=http)
    result = asyncio.run(client.send("+1 (972) 555-0100", "Hola"))
    assert result == {"sid": "128443910003", "status": "accepted"}
    call = http.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "https://a.eztexting.com/v1/messages"
    assert call["headers"]["Authorization"].startswith("Basic ")
    assert call["json"] == {"toNumbers": ["19725550100"], "message": "Hola"}


def test_send_refusal_is_reported_and_not_retried():
    http = FakeHTTP(status=400, body={"title": "The phone numbers that you're sending to are opted out"})
    client = EzTextingClient("ezk_test", "secret", http=http)
    with pytest.raises(EzTextingError):
        asyncio.run(client.send("+19725550100", "Hola"))
    assert len(http.calls) == 1


def test_unreachable_is_ambiguous_and_not_retried():
    http = FakeHTTP(boom=TimeoutError("slow"))
    client = EzTextingClient("ezk_test", "secret", http=http)
    with pytest.raises(EzTextingError) as info:
        asyncio.run(client.send("+19725550100", "Hola"))
    assert "may or may not" in str(info.value)
    assert len(http.calls) == 1


def test_connection_problem_names_missing_keys():
    assert "EZTEXTING_KEY_ID" in eztexting.connection_problem({})
    assert eztexting.connection_problem({"EZTEXTING_KEY_ID": "ezk_x", "EZTEXTING_KEY_SECRET": "s"}) == ""
    assert eztexting.EzTextingClient.from_env({}) is None


# ── Which HTTP refusals are definitive (the provider did not send) ──

@pytest.mark.parametrize("status", [400, 401, 403, 422])
def test_definitive_refusals_are_marked_definitive(status):
    http = FakeHTTP(status=status, body={"title": "refused"})
    client = EzTextingClient("ezk_test", "secret", http=http)
    with pytest.raises(EzTextingError) as info:
        asyncio.run(client.send("+19725550100", "Hola"))
    assert info.value.definitive is True
    assert len(http.calls) == 1


@pytest.mark.parametrize("status", [429, 500, 502, 503])
def test_rate_limits_and_server_errors_are_ambiguous(status):
    http = FakeHTTP(status=status, body={"title": "try later"})
    client = EzTextingClient("ezk_test", "secret", http=http)
    with pytest.raises(EzTextingError) as info:
        asyncio.run(client.send("+19725550100", "Hola"))
    assert info.value.definitive is False
    assert len(http.calls) == 1


def test_timeout_is_ambiguous_not_definitive():
    http = FakeHTTP(boom=TimeoutError("slow"))
    client = EzTextingClient("ezk_test", "secret", http=http)
    with pytest.raises(EzTextingError) as info:
        asyncio.run(client.send("+19725550100", "Hola"))
    assert info.value.definitive is False
