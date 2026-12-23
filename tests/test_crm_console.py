"""The CRM console's routes and page, on an invented demo database in a temp folder.

Nothing here opens the real data/sellbird.db, sends a message or connects a
provider. The demo seeding is the same as the local demonstration's.
"""

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.middleware import Middleware

from sellbird import campaigns, crm_demo, crm_routes, dashboard, dashboard_auth as auth
from sellbird.config import load_config
from tests._outbound_override import outbound_override
from sellbird.workspace_home import Home

HOST = "http://127.0.0.1:5556"


@pytest.fixture()
def demo(tmp_path, monkeypatch):
    root = tmp_path / "demo"
    root.mkdir()
    config_path = crm_demo.write_demo_config(root)
    config = load_config(str(config_path))
    # Test-only: campaign creation is allowed here so the approval flows can run.
    seeded = asyncio.run(crm_demo.seed(root / "data" / "sellbird.db", config,
                                       campaign_config=outbound_override(config)))
    home = Home.for_root(root)
    guard = Middleware(auth.DashboardGuard, store=auth.TokenStore(home.dashboard_token_file))
    # Test-only: the routes use the same allowed copy, so the approval flows can be exercised.
    monkeypatch.setattr(crm_routes, "_config", lambda: outbound_override(config))
    app = dashboard.build_app(guard=guard)
    app.state.home = home
    token = auth.TokenStore(home.dashboard_token_file).get()
    client = TestClient(app, base_url=HOST, headers={"Authorization": f"Bearer {token}"})
    return {"client": client, "config": config, "root": root, "seeded": seeded, "home": home}


def _campaign_id(client, name):
    rows = client.get("/api/crm/campaigns").json()["campaigns"]
    return next(c["id"] for c in rows if c["name"] == name)


def test_the_page_is_served_without_a_token(demo, tmp_path):
    anon = TestClient(dashboard.build_app(guard=Middleware(
        auth.DashboardGuard, store=auth.TokenStore(demo["home"].dashboard_token_file))), base_url=HOST)
    page = anon.get("/static/crm.html")
    assert page.status_code == 200
    assert "text/html" in page.headers["content-type"]
    assert "CRM de consumidores" in page.text


def test_the_api_needs_the_token(demo):
    anon = TestClient(dashboard.build_app(guard=Middleware(
        auth.DashboardGuard, store=auth.TokenStore(demo["home"].dashboard_token_file))), base_url=HOST)
    assert anon.get("/api/crm/overview").status_code == 401


def test_overview_counts_the_demo(demo):
    data = demo["client"].get("/api/crm/overview").json()
    assert data["records"] == 17
    assert data["campaigns_by_status"]["PENDING_APPROVAL"] == 1
    assert data["campaigns_by_status"]["REJECTED"] == 1
    assert data["suppressed_numbers"] == 1
    assert data["open_tasks"] == 1


def test_contacts_filter_by_line_and_status(demo):
    client = demo["client"]
    aca = client.get("/api/crm/contacts?line=aca").json()["contacts"]
    assert aca and all(c["interest_line"] == "aca" for c in aca)
    no_state = client.get("/api/crm/contacts?status=needs_state_verification").json()["contacts"]
    assert no_state and all(c["status"] == "needs_state_verification" for c in no_state)
    found = client.get("/api/crm/contacts?q=Dos").json()["contacts"]
    assert [c["full_name"] for c in found] == ["Persona Ficticia Dos"]


def test_contact_detail_shows_duplicate_flag_and_messages_without_merging(demo):
    client = demo["client"]
    dup = next(c for c in client.get("/api/crm/contacts").json()["contacts"]
               if c["full_name"].endswith("(segunda ficha)"))
    card = client.get(f"/api/crm/contacts/{dup['id']}").json()
    assert card["record"]["possible_duplicate_of"]
    assert card["record"]["id"] == dup["id"]
    stop = next(c for c in client.get("/api/crm/contacts").json()["contacts"]
                if c["full_name"] == "Persona Ficticia Dieciséis")
    assert any(m["kind"] == "stop" for m in client.get(f"/api/crm/contacts/{stop['id']}").json()["messages"])


def test_contact_classification_refuses_unknown_lines(demo):
    client = demo["client"]
    cid = client.get("/api/crm/contacts").json()["contacts"][0]["id"]
    res = client.post(f"/api/crm/contacts/{cid}/interest", json={"line": "auto"})
    assert res.status_code == 400
    assert client.post(f"/api/crm/contacts/{cid}/relation", json={"relation": "vip"}).status_code == 400


def test_tasks_and_appointments_add_and_complete(demo):
    client = demo["client"]
    cid = client.get("/api/crm/contacts?q=Cuatro").json()["contacts"][0]["id"]
    res = client.post(f"/api/crm/contacts/{cid}/tasks",
                      json={"kind": "appointment", "due": "2027-01-10 14:30", "text": "Revisar plan"})
    assert res.status_code == 200
    tasks = client.get("/api/crm/tasks").json()["tasks"]
    mine = next(t for t in tasks if t["text"] == "Revisar plan")
    assert mine["kind"] == "appointment" and mine["due"] == "2027-01-10 14:30" and not mine["done"]
    assert client.post(f"/api/crm/tasks/{mine['id']}/done", json={}).status_code == 200
    mine = next(t for t in client.get("/api/crm/tasks").json()["tasks"] if t["text"] == "Revisar plan")
    assert mine["done"] is True


def test_task_refuses_a_bad_date_and_an_empty_text(demo):
    client = demo["client"]
    cid = client.get("/api/crm/contacts").json()["contacts"][0]["id"]
    assert client.post(f"/api/crm/contacts/{cid}/tasks", json={"kind": "task", "due": "mañana", "text": "x"}).status_code == 400
    assert client.post(f"/api/crm/contacts/{cid}/tasks", json={"kind": "task", "due": "", "text": " "}).status_code == 400


def test_segments_report_each_line(demo):
    data = demo["client"].get("/api/crm/segments").json()
    lines = {s["line"]: s for s in data["segments"]}
    assert lines["aca"]["total"] >= 8
    assert "UNKNOWN" in lines
    assert sum(s["total"] for s in data["segments"]) == 17


def test_campaign_detail_shows_audience_and_no_send(demo):
    client = demo["client"]
    cid = _campaign_id(client, "ACA demo: consulta de cobertura")
    data = client.get(f"/api/crm/campaigns/{cid}").json()
    assert data["campaign"]["status"] == "PENDING_APPROVAL"
    assert data["sending_available"] is False
    assert data["preview"]["recipient_count"] >= 1
    assert data["preview"]["excluded_by_reason"]


def test_approval_needs_a_named_person_then_records_without_sending(demo):
    client = demo["client"]
    cid = _campaign_id(client, "ACA demo: consulta de cobertura")
    refused = client.post(f"/api/crm/campaigns/{cid}/approve", json={"by": "agent"})
    assert refused.status_code == 400
    assert "named person" in refused.json()["message"]
    ok = client.post(f"/api/crm/campaigns/{cid}/approve", json={"by": "Persona Demo", "reason": "demo"})
    assert ok.status_code == 200
    campaign = client.get(f"/api/crm/campaigns/{cid}").json()
    assert campaign["campaign"]["status"] == "APPROVED"
    assert campaign["sending_available"] is False


def test_editing_the_text_after_approval_drops_it_back(demo):
    client = demo["client"]
    cid = _campaign_id(client, "ACA demo: consulta de cobertura")
    client.post(f"/api/crm/campaigns/{cid}/approve", json={"by": "Persona Demo"})
    text = client.get(f"/api/crm/campaigns/{cid}").json()["campaign"]["body"] + " Gracias."
    assert client.post(f"/api/crm/campaigns/{cid}/body", json={"body": text, "by": "Persona Demo"}).status_code == 200
    assert client.get(f"/api/crm/campaigns/{cid}").json()["campaign"]["status"] == "DRAFT"


def test_a_promise_in_the_text_stops_submission(demo):
    client = demo["client"]
    created = client.post("/api/crm/campaigns", json={
        "name": "Demo con promesa", "line": "aca", "objective": "x",
        "body": "Ahorre con nosotros. Reply STOP to opt out."}).json()
    cid = created["id"]
    result = client.post(f"/api/crm/campaigns/{cid}/submit", json={"by": "Persona Demo"}).json()
    assert result["result"]["status"] == "DRAFT"
    assert any("ahorr" in p for p in result["result"]["problems"])


def test_reject_records_the_reason(demo):
    client = demo["client"]
    cid = client.post("/api/crm/campaigns", json={"name": "Demo rechazo", "line": "aca", "objective": "x",
                                                  "body": "Texto de prueba. Reply STOP to opt out."}).json()["id"]
    client.post(f"/api/crm/campaigns/{cid}/audience", json={})
    client.post(f"/api/crm/campaigns/{cid}/submit", json={"by": "Persona Demo"})
    client.post(f"/api/crm/campaigns/{cid}/review", json={"by": "Persona Demo"})
    assert client.post(f"/api/crm/campaigns/{cid}/reject", json={"by": "Persona Demo", "reason": "no"}).status_code == 200
    assert client.get(f"/api/crm/campaigns/{cid}").json()["campaign"]["status"] == "REJECTED"


def test_approval_queue_lists_only_pending(demo):
    queue = demo["client"].get("/api/crm/approvals").json()["queue"]
    assert [q["summary"]["name"] for q in queue] == ["ACA demo: consulta de cobertura"]


def test_message_history_and_suppressions(demo):
    data = demo["client"].get("/api/crm/messages").json()
    kinds = {m["kind"] for m in data["messages"]}
    assert {"info_request", "reply", "stop"} <= kinds
    assert len(data["suppressed"]) == 1


def test_there_is_no_send_route(demo):
    paths = [getattr(r, "path", "") for r in crm_routes.router.routes]
    assert not [p for p in paths if "send" in p]


def test_the_agent_is_refused(demo):
    class Req:
        state = type("S", (), {"principal": "agent"})()
    refused = crm_routes._only_user(Req())
    assert refused is not None and refused.status_code == 403


def test_demo_refuses_an_existing_database(tmp_path):
    root = tmp_path / "again"
    root.mkdir()
    config = load_config(str(crm_demo.write_demo_config(root)))
    asyncio.run(crm_demo.seed(root / "data" / "sellbird.db", config))
    with pytest.raises(FileExistsError):
        asyncio.run(crm_demo.seed(root / "data" / "sellbird.db", config))


def test_demo_folder_inside_the_project_data_is_refused(capsys):
    from sellbird import paths
    assert crm_demo.main(["--dir", str(Path(paths.PROJECT_ROOT) / "data" / "x"), "--seed-only"]) == 1
    assert "must not be the project's data folder" in capsys.readouterr().out


def test_the_demo_with_the_real_configuration_blocks_every_sms_campaign(tmp_path):
    root = tmp_path / "blocked"
    root.mkdir()
    config = load_config(str(crm_demo.write_demo_config(root)))
    seeded = asyncio.run(crm_demo.seed(root / "data" / "sellbird.db", config))
    assert seeded["aca_campaign"] == ""
    assert len(seeded["blocked"]) == 3
    home = Home.for_root(root)
    guard = Middleware(auth.DashboardGuard, store=auth.TokenStore(home.dashboard_token_file))
    app = dashboard.build_app(guard=guard)
    app.state.home = home
    token = auth.TokenStore(home.dashboard_token_file).get()
    client = TestClient(app, base_url=HOST, headers={"Authorization": f"Bearer {token}"})
    assert client.get("/api/crm/campaigns").json()["campaigns"] == []
    refused = client.post("/api/crm/campaigns", json={"name": "x", "line": "aca", "objective": "x",
                                                      "body": "Hola. Reply STOP to opt out."})
    assert refused.status_code == 400
    assert "inbound only" in refused.json()["message"]


NAV = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}


def _demo_guard_app(root):
    home = Home.for_root(root)
    guard = Middleware(auth.DashboardGuard, store=auth.TokenStore(home.dashboard_token_file),
                       shell_navigation=frozenset({crm_demo.DEMO_PAGE}))
    return dashboard.build_app(guard=guard), home


def test_the_demo_page_opens_from_another_site_only_in_the_demo(tmp_path):
    root = tmp_path / "nav"
    root.mkdir()
    crm_demo.write_demo_config(root)
    app, home = _demo_guard_app(root)
    client = TestClient(app, base_url=HOST)
    # A link opened from another site: the page (static, no data) opens.
    assert client.get("/static/crm.html", headers=NAV).status_code == 200
    # Only that page: other paths from another site are still refused.
    assert client.get("/api/crm/overview", headers=NAV).status_code == 403
    assert client.get("/static/app.js", headers=NAV).status_code == 403
    # Cross-site subresource requests to the page are still refused.
    assert client.get("/static/crm.html", headers={**NAV, "Sec-Fetch-Mode": "cors",
                                                    "Sec-Fetch-Dest": "empty"}).status_code == 403


def test_production_guard_still_refuses_a_cross_site_page(tmp_path):
    root = tmp_path / "prod"
    root.mkdir()
    crm_demo.write_demo_config(root)
    home = Home.for_root(root)
    app = dashboard.build_app(guard=Middleware(auth.DashboardGuard,
                                               store=auth.TokenStore(home.dashboard_token_file)))
    client = TestClient(app, base_url=HOST)
    assert client.get("/static/crm.html", headers=NAV).status_code == 403
    # The shell "/" keeps its own exception, as before.
    assert client.get("/", headers=NAV).status_code == 200


def _demo_app(root):
    """The demo's application, as served: its own token, its own guard, its own home."""
    home = Home.for_root(root)
    guard = Middleware(auth.DashboardGuard, store=auth.TokenStore(home.dashboard_token_file),
                       shell_navigation=frozenset({crm_demo.DEMO_PAGE}))
    app = dashboard.build_app(guard=guard)
    app.state.home = home
    return app, auth.TokenStore(home.dashboard_token_file).get()


@pytest.fixture()
def demo_run(tmp_path):
    root = tmp_path / "run"
    root.mkdir()
    config = load_config(str(crm_demo.write_demo_config(root)))
    asyncio.run(crm_demo.seed(root / "data" / "sellbird.db", config,
                              campaign_config=outbound_override(config)))
    app, token = _demo_app(root)
    return {"client": TestClient(app, base_url=HOST), "token": token, "root": root}


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def test_the_demo_link_unlocks_the_crm(demo_run):
    client, token = demo_run["client"], demo_run["token"]
    assert client.get("/api/crm/overview", headers=_auth(token)).status_code == 200
    assert client.get("/api/crm/contacts", headers=_auth(token)).status_code == 200


def test_authenticated_api_requests_work_and_return_fictional_data(demo_run):
    client, token = demo_run["client"], demo_run["token"]
    data = client.get("/api/crm/contacts", headers=_auth(token)).json()
    assert data["contacts"]
    assert all(c["phone"].startswith("+1555010") for c in data["contacts"])
    assert all(c["email"].endswith("@example.com") or not c["email"] for c in data["contacts"])


def test_a_wrong_token_is_refused(demo_run):
    client = demo_run["client"]
    assert client.get("/api/crm/overview").status_code == 401
    assert client.get("/api/crm/overview", headers=_auth("A" * 43)).status_code == 401
    assert client.get("/api/crm/overview", headers={"Authorization": "Basic x"}).status_code == 401


def test_a_token_from_an_earlier_run_is_refused(demo_run, tmp_path):
    other = tmp_path / "earlier"
    other.mkdir()
    config = load_config(str(crm_demo.write_demo_config(other)))
    asyncio.run(crm_demo.seed(other / "data" / "sellbird.db", config))
    _, old_token = _demo_app(other)
    assert old_token != demo_run["token"]
    assert demo_run["client"].get("/api/crm/overview", headers=_auth(old_token)).status_code == 401


def test_another_origin_stays_blocked_even_with_the_token(demo_run):
    client, token = demo_run["client"], demo_run["token"]
    evil = {**_auth(token), "Origin": "http://evil.example"}
    assert client.get("/api/crm/overview", headers=evil).status_code == 403
    cross = {**_auth(token), "Sec-Fetch-Site": "cross-site"}
    assert client.get("/api/crm/overview", headers=cross).status_code == 403


def test_the_production_guard_does_not_take_the_demo_token(tmp_path):
    prod = tmp_path / "production-data"
    prod.mkdir()
    prod_store = auth.TokenStore(prod / "dashboard-token")
    prod_app = dashboard.build_app(guard=Middleware(auth.DashboardGuard, store=prod_store))
    prod_client = TestClient(prod_app, base_url=HOST, raise_server_exceptions=False)
    run2 = tmp_path / "run2"
    run2.mkdir()
    _, demo_token = _demo_app(run2)
    assert prod_client.get("/api/crm/overview", headers=_auth(demo_token)).status_code == 401
    assert prod_client.get("/api/crm/overview").status_code == 401
    # The production token is still accepted by the production guard.
    assert prod_client.get("/api/crm/overview", headers=_auth(prod_store.get())).status_code not in (401, 403)


def test_the_production_shell_and_api_keep_their_rules(tmp_path):
    prod = tmp_path / "prod2"
    prod.mkdir()
    prod_app = dashboard.build_app(guard=Middleware(auth.DashboardGuard,
                                                    store=auth.TokenStore(prod / "dashboard-token")))
    client = TestClient(prod_app, base_url=HOST)
    assert client.get("/").status_code == 200
    assert client.get("/api/crm/overview").status_code == 401


# ── Interested prospects panel: the routes, on the invented demo database ──

PROSPECT_PHONE = "+15550100777"


def _add_reply(root, key, phone, body):
    import sqlite3
    from sellbird.eztexting import INBOUND_TABLE
    con = sqlite3.connect(str(root / "data" / "sellbird.db"))
    with con:
        con.execute(INBOUND_TABLE)
        con.execute("INSERT INTO ez_inbound (dedupe_key, kind, phone, consumer_id, body, received, created_at) "
                    "VALUES (?, 'in', ?, '', ?, '', '2026-12-21T09:00:00')", (key, phone, body))
    con.close()


def _prospect(client, phone):
    rows = client.get("/api/crm/prospects").json()["prospects"]
    return next(r for r in rows if r["phone"] == phone)


def test_the_demo_shows_the_two_invented_interested_replies(demo):
    data = demo["client"].get("/api/crm/prospects").json()
    assert data["pending_migration"] is False
    names = sorted(r["full_name"] for r in data["prospects"])
    assert names == ["Persona Ficticia Cuatro", "Persona Ficticia Uno"]
    assert data["tracking_states"] == ["PENDIENTE_DE_LLAMADA", "LLAMADO", "NO_CONTESTA",
                                       "CITA_AGENDADA", "CLIENTE", "NO_INTERESADO"]


def test_review_turns_an_interested_reply_into_one_prospect_and_a_second_review_adds_nothing(demo):
    _add_reply(demo["root"], "panel-1", PROSPECT_PHONE, "Sí, me interesa Medicare")
    first = demo["client"].post("/api/crm/prospects/refresh", json={}).json()
    again = demo["client"].post("/api/crm/prospects/refresh", json={}).json()
    rows = [r for r in demo["client"].get("/api/crm/prospects").json()["prospects"] if r["phone"] == PROSPECT_PHONE]
    assert first["new_prospects"] == 1 and again["new_prospects"] == 0
    assert len(rows) == 1 and rows[0]["line"] == "medicare"
    assert rows[0]["original_message"] == "Sí, me interesa Medicare"
    assert rows[0]["call_requested"] == 0 and rows[0]["tracking_status"] == "PENDIENTE_DE_LLAMADA"


def test_tracking_is_saved_with_who_changed_it_and_bad_values_are_refused(demo):
    _add_reply(demo["root"], "panel-2", PROSPECT_PHONE, "Sí")
    demo["client"].post("/api/crm/prospects/refresh", json={})
    pid = _prospect(demo["client"], PROSPECT_PHONE)["id"]
    ok = demo["client"].post(f"/api/crm/prospects/{pid}/tracking", json={"status": "LLAMADO", "by": "Ana Ejemplo"})
    assert ok.status_code == 200
    assert _prospect(demo["client"], PROSPECT_PHONE)["tracking_status"] == "LLAMADO"
    assert demo["client"].post(f"/api/crm/prospects/{pid}/tracking",
                               json={"status": "VENDIDO", "by": "Ana Ejemplo"}).status_code == 400
    assert demo["client"].post(f"/api/crm/prospects/{pid}/tracking",
                               json={"status": "LLAMADO", "by": "  "}).status_code == 400


def test_a_stop_or_an_ambiguous_reply_never_appears_as_a_prospect(demo):
    _add_reply(demo["root"], "panel-3", "+15550100778", "ok")
    demo["client"].post("/api/crm/prospects/refresh", json={})
    phones = [r["phone"] for r in demo["client"].get("/api/crm/prospects").json()["prospects"]]
    assert "+15550100778" not in phones


def test_the_panel_says_when_the_table_is_not_there_yet(demo):
    import sqlite3
    con = sqlite3.connect(str(demo["root"] / "data" / "sellbird.db"))
    con.execute("DROP TABLE interest_prospects")
    con.commit()
    con.close()
    data = demo["client"].get("/api/crm/prospects").json()
    assert data["pending_migration"] is True and data["prospects"] == []
    assert demo["client"].post("/api/crm/prospects/refresh", json={}).status_code == 409


def test_the_panel_page_has_the_view_and_no_send_control(demo):
    page = demo["client"].get("/static/crm.html").text
    js = demo["client"].get("/static/crm.js").text
    assert 'href="#prospectos"' in page
    assert "renderProspects" in js
    assert "/api/crm/prospects" in js
    assert "sendPrompt" not in js and "/send" not in js
