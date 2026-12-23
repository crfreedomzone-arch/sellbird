"""The control center route: read only, same shape as the module, fictional data."""

from tests.test_dashboard_signals import client  # noqa: F401  (fixture)


def test_the_route_returns_every_section(client):
    body = client.get("/api/control-center").json()
    assert "error" not in body
    assert set(body) == {"progress", "audits", "tests", "history"}


def test_the_route_is_read_only(client):
    assert client.post("/api/control-center", json={}).status_code == 405
