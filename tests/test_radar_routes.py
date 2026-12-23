"""The Lead Radar routes: the call list (read only) and call outcomes.

Fictional data only (555 numbers). Nothing here sends a text or dials anyone."""

import asyncio
from datetime import datetime, timezone

from tests.test_dashboard_signals import client  # noqa: F401  (fixture)
from sellbird import dashboard as dash
from sellbird import lead_radar as lr

PHONE = "+13035550119"
NOW = datetime(2026, 3, 10, 18, 0, tzinfo=timezone.utc).isoformat()


def _seed(body, phone=PHONE, key="sid-1"):
    async def go():
        state = dash._state()
        await state.init_db()
        return await lr.record_reply(state, phone=phone, body=body, received_at=NOW,
                                     dedup_key=key, country="1")
    return asyncio.run(go())


def test_the_call_list_shows_only_people_to_call(client):
    _seed("Quiero inscribirme", key="a")
    _seed("¿Tienen preguntas?", phone="+13035550123", key="b")          # needs info, not a call
    body = client.get("/api/radar").json()
    assert body["counts"]["to_call"] == 1
    assert len(body["queue"]) == 1
    assert body["queue"][0]["priority"] == lr.VERY_INTERESTED
    assert body["queue"][0]["message"] == "Quiero inscribirme"


def test_an_outcome_takes_the_person_off_the_list(client):
    lead_id = _seed("Me interesa el seguro", key="c")["id"]
    res = client.post(f"/api/radar/{lead_id}/outcome", json={"outcome": "called_answered",
                                                            "notes": "wants a quote Monday"})
    assert res.status_code == 200
    assert res.json() == {"success": True, "lead_id": lead_id, "status": "called_answered"}
    assert client.get("/api/radar").json()["queue"] == []


def test_converting_sets_the_converted_flag(client):
    lead_id = _seed("Quiero información", key="d")["id"]
    res = client.post(f"/api/radar/{lead_id}/outcome", json={"outcome": "converted"})
    assert res.status_code == 200
    row = next(r for r in client.get("/api/radar").json()["rows"] if r["id"] == lead_id)
    assert row["status"] == "converted"
    assert row["converted"] == 1


def test_an_unknown_outcome_is_refused(client):
    lead_id = _seed("Quiero información", key="e")["id"]
    res = client.post(f"/api/radar/{lead_id}/outcome", json={"outcome": "texted_them_again"})
    assert res.status_code == 400


def test_an_unknown_lead_is_not_found(client):
    res = client.post("/api/radar/missing/outcome", json={"outcome": "closed"})
    assert res.status_code == 404


def test_a_closed_lead_refuses_a_new_outcome(client):
    lead_id = _seed("Quiero información", key="f")["id"]
    assert client.post(f"/api/radar/{lead_id}/outcome", json={"outcome": "closed"}).status_code == 200
    res = client.post(f"/api/radar/{lead_id}/outcome", json={"outcome": "called_answered"})
    assert res.status_code == 409


def test_the_route_returns_the_commercial_metrics(client):
    _seed("Quiero inscribirme", key="g")
    metrics = client.get("/api/radar").json()["metrics"]
    for key in ("interested", "to_call", "stale", "minutes_to_first_call",
                "answer_rate", "conversion_rate", "by_channel"):
        assert key in metrics
    assert metrics["to_call"] == 1
