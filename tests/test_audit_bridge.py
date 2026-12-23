"""Audit bridge: outbox, inbox and the API call, with a fake HTTP transport. No network."""

import json

import httpx
import pytest

from sellbird import audit_bridge as ab

KEY = "sk-test-0123456789abcdefABCDEF"  # fictional key for tests only


def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def _answer_payload(text="ACCEPT decision A: the migration order is safe."):
    return {"id": "resp_test_1", "output": [{"type": "message", "content": [
        {"type": "output_text", "text": text}]}]}


def _env(**extra):
    base = {ab.KEY_ENV: KEY, ab.MODEL_ENV: "test-model"}
    base.update(extra)
    return base


def test_a_question_is_written_as_pending_and_not_sent(tmp_path):
    ab.write_question(tmp_path, "Q-1", "Decision A?")
    record = json.loads((ab.base_dir(tmp_path) / "outbox" / "Q-1.json").read_text(encoding="utf-8"))
    assert record["status"] == "pending"
    assert not (ab.base_dir(tmp_path) / "inbox" / "Q-1.json").exists()


def test_a_question_cannot_be_overwritten(tmp_path):
    ab.write_question(tmp_path, "Q-1", "one")
    with pytest.raises(ab.BridgeError):
        ab.write_question(tmp_path, "Q-1", "two")


def test_bad_ids_and_empty_or_oversized_questions_are_refused(tmp_path):
    with pytest.raises(ab.BridgeError):
        ab.write_question(tmp_path, "../escape", "x")
    with pytest.raises(ab.BridgeError):
        ab.write_question(tmp_path, "Q-2", "   ")
    with pytest.raises(ab.BridgeError):
        ab.write_question(tmp_path, "Q-3", "x" * (ab.MAX_QUESTION_CHARS + 1))


def test_a_question_containing_a_key_is_refused(tmp_path):
    with pytest.raises(ab.BridgeError):
        ab.write_question(tmp_path, "Q-4", f"look at {KEY}")


def test_a_successful_call_saves_the_answer_and_marks_the_question(tmp_path):
    ab.write_question(tmp_path, "Q-5", "Decision A?")
    seen = {}

    def handler(request):
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=_answer_payload())

    record = ab.send(tmp_path, "Q-5", client=_client(handler), env=_env())
    assert record["status"] == "answered"
    assert "migration order" in record["response_text"]
    assert seen["auth"] == f"Bearer {KEY}"
    assert seen["body"]["model"] == "test-model"
    assert seen["body"]["input"] == "Decision A?"
    assert "never approve" in seen["body"]["instructions"]
    outbox = json.loads((ab.base_dir(tmp_path) / "outbox" / "Q-5.json").read_text(encoding="utf-8"))
    assert outbox["status"] == "answered"


def test_a_question_is_never_sent_twice(tmp_path):
    ab.write_question(tmp_path, "Q-6", "once")
    ab.send(tmp_path, "Q-6", client=_client(lambda r: httpx.Response(200, json=_answer_payload())),
            env=_env())
    with pytest.raises(ab.BridgeError):
        ab.send(tmp_path, "Q-6", client=_client(lambda r: httpx.Response(200, json=_answer_payload())),
                env=_env())


def test_an_http_error_is_saved_as_an_error_not_an_answer(tmp_path):
    ab.write_question(tmp_path, "Q-7", "x")
    record = ab.send(tmp_path, "Q-7", client=_client(lambda r: httpx.Response(429, json={})), env=_env())
    assert record["status"] == "error"
    assert "429" in record["error"]
    assert ab.read_answers(tmp_path) == []


def test_a_network_failure_is_an_error(tmp_path):
    ab.write_question(tmp_path, "Q-8", "x")

    def handler(request):
        raise httpx.ConnectError("no route")

    record = ab.send(tmp_path, "Q-8", client=_client(handler), env=_env())
    assert record["status"] == "error"
    assert "ConnectError" in record["error"]


def test_a_missing_key_or_model_stops_before_any_call(tmp_path):
    ab.write_question(tmp_path, "Q-9", "x")

    def handler(request):
        raise AssertionError("no call should be made")

    no_key = ab.send(tmp_path, "Q-9", client=_client(handler), env={ab.MODEL_ENV: "m"})
    assert no_key["status"] == "error" and "OPENAI_API_KEY" in no_key["error"]
    ab.write_question(tmp_path, "Q-10", "x")
    no_model = ab.send(tmp_path, "Q-10", client=_client(handler), env={ab.KEY_ENV: KEY})
    assert no_model["status"] == "error" and "OPENAI_AUDIT_MODEL" in no_model["error"]


def test_an_answer_without_text_is_an_error(tmp_path):
    ab.write_question(tmp_path, "Q-11", "x")
    record = ab.send(tmp_path, "Q-11", client=_client(lambda r: httpx.Response(200, json={"output": []})),
                     env=_env())
    assert record["status"] == "error"


def test_the_key_never_reaches_disk_or_error_messages(tmp_path):
    ab.write_question(tmp_path, "Q-12", "x")

    def handler(request):
        return httpx.Response(401, json={"error": f"bad key {KEY}"})

    ab.send(tmp_path, "Q-12", client=_client(handler), env=_env())
    written = "".join(p.read_text(encoding="utf-8") for p in ab.base_dir(tmp_path).rglob("*.json"))
    assert KEY not in written


def test_only_answered_records_are_read_back(tmp_path):
    ab.write_question(tmp_path, "Q-13", "x")
    ab.send(tmp_path, "Q-13", client=_client(lambda r: httpx.Response(500)), env=_env())
    ab.write_question(tmp_path, "Q-14", "y")
    ab.send(tmp_path, "Q-14", client=_client(lambda r: httpx.Response(200, json=_answer_payload())),
            env=_env())
    ids = [a["id"] for a in ab.read_answers(tmp_path)]
    assert ids == ["Q-14"]


def test_extract_text_reads_the_output_array_and_the_convenience_field():
    assert ab.extract_text({"output_text": "direct"}) == "direct"
    assert ab.extract_text(_answer_payload("nested")) == "nested"
    assert ab.extract_text({"output": [{"type": "reasoning"}]}) == ""
