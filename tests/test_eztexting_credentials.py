"""The read-only EZ Texting credential check: one GET /v1/credits, never a send.

Fake HTTP only. Fictional key values. Nothing leaves this machine."""

import asyncio

from sellbird.eztexting import API, check_credentials

ENV = {"EZTEXTING_KEY_ID": "ezk_test_fictional", "EZTEXTING_KEY_SECRET": "secret_fictional_value"}


class _Response:
    def __init__(self, status, body=None):
        self.status_code = status
        self._body = body or {}

    def json(self):
        return self._body


class _Http:
    def __init__(self, status=200, boom=None):
        self.calls = []
        self.status = status
        self.boom = boom

    async def request(self, method, url, headers=None, json=None):
        self.calls.append({"method": method, "url": url, "headers": headers, "json": json})
        if self.boom:
            raise self.boom
        return _Response(self.status, {"totalCredits": 0})


def test_the_check_is_one_get_to_the_balance_and_never_a_send():
    http = _Http(200)
    result = asyncio.run(check_credentials(ENV, http=http))
    assert result == {"ok": True, "status": 200}
    assert len(http.calls) == 1
    assert http.calls[0]["method"] == "GET"
    assert http.calls[0]["url"] == API + "/v1/credits"
    assert http.calls[0]["json"] is None
    assert not any(c["method"] == "POST" for c in http.calls)


def test_the_result_never_contains_the_key_or_the_secret():
    result = asyncio.run(check_credentials(ENV, http=_Http(403)))
    text = repr(result)
    assert "secret_fictional_value" not in text and "ezk_test_fictional" not in text


def test_a_refused_key_is_reported_not_retried():
    http = _Http(403)
    result = asyncio.run(check_credentials(ENV, http=http))
    assert result["ok"] is False and result["status"] == 403
    assert len(http.calls) == 1


def test_missing_keys_are_reported_without_any_request():
    http = _Http(200)
    result = asyncio.run(check_credentials({}, http=http))
    assert result["ok"] is False and "EZTEXTING_KEY_ID" in result["reason"]
    assert http.calls == []


def test_a_network_failure_is_reported_as_not_reached():
    result = asyncio.run(check_credentials(ENV, http=_Http(boom=TimeoutError("slow"))))
    assert result["ok"] is False and "could not be reached" in result["reason"]
