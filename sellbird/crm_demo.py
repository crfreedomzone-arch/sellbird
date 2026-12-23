"""A local demonstration of the CRM console with invented data.

    python -m sellbird.crm_demo            # seeds a demo folder and serves it
    python -m sellbird.crm_demo --seed-only

The demo lives in its own folder (the system temp folder by default, or
--dir). It has its own database, its own configuration and its own token, so
it never opens the real data/sellbird.db and never reads the real token. Every
name, phone and address is invented: phones use the 555-01xx range and
addresses use example.com. No provider is connected and nothing is sent.

The served page is at /static/crm.html; open the link the command prints.
"""

from __future__ import annotations

import argparse
import asyncio
import tempfile
from pathlib import Path

import yaml

from sellbird import campaigns, consumers
from sellbird.state import StateManager

DEMO_PAGE = "/static/crm.html"
DEMO_LINES = ["aca", "medicare_advantage", "medicare_supplement", "medicare_complementary"]
DEMO_STATES = ["FL", "TX"]
DEMO_SENDER = "Demo Insurance Agency"
SENDER_NOTE = "Demo only: every name, phone and address is invented."

BODY_ACA = ("Hola, soy Demo de Demo Insurance Agency. Le escribo sobre su consulta de cobertura ACA. "
            "¿Le parece bien que le llame en un horario que le convenga? Reply STOP to opt out.")
BODY_MEDICARE = ("Hola, soy Demo de Demo Insurance Agency. Le escribo sobre su consulta de Medicare. "
                 "¿Prefiere que le llame o le escriba por correo? Reply STOP to opt out.")

# (name, phone suffix, state, line or "", relation, consent granted, do_not_contact)
PEOPLE = [
    ("Persona Ficticia Uno", "0101", "FL", "aca", "prospect", True, False),
    ("Persona Ficticia Dos", "0102", "FL", "aca", "prospect", True, False),
    ("Persona Ficticia Tres", "0103", "TX", "aca", "prospect", True, False),
    ("Persona Ficticia Cuatro", "0104", "TX", "aca", "client", True, False),
    ("Persona Ficticia Cinco", "0105", "FL", "aca", "prospect", False, False),
    ("Persona Ficticia Seis", "0106", "FL", "aca", "prospect", True, True),
    ("Persona Ficticia Siete", "0107", "", "aca", "unknown", True, False),
    ("Persona Ficticia Ocho", "0108", "CA", "aca", "prospect", True, False),
    ("Persona Ficticia Nueve", "0109", "FL", "medicare_advantage", "prospect", True, False),
    ("Persona Ficticia Diez", "0110", "TX", "medicare_advantage", "former_client", True, False),
    ("Persona Ficticia Once", "0111", "FL", "medicare_advantage", "prospect", True, False),
    ("Persona Ficticia Doce", "0112", "FL", "medicare_supplement", "prospect", True, False),
    ("Persona Ficticia Trece", "0113", "TX", "medicare_supplement", "client", True, False),
    ("Persona Ficticia Catorce", "0114", "FL", "medicare_complementary", "prospect", False, False),
    ("Persona Ficticia Quince", "0115", "", "", "unknown", False, False),
    ("Persona Ficticia Dieciséis", "0116", "TX", "", "prospect", True, False),
]
# A number shared by two records: flagged, never merged.
SHARED_PHONE_SUFFIX = "0101"
SHARED_NAME = "Persona Ficticia Uno (segunda ficha)"


def demo_config_dict() -> dict:
    """A configuration for the demo: consumer model, four lines, two licensed states."""
    return {
        "icp": {
            "model": "consumer",
            "lines": DEMO_LINES,
            "licensed_states": DEMO_STATES,
            "industries": [],
            "company_size": "",
            "titles": [],
            "geography": [],
        },
        "persona": {
            "name": "Demo Agent", "company": DEMO_SENDER, "role": "Demo",
            "email": "demo@example.com", "linkedin": "", "tone": "Demo",
        },
        "product": {
            "name": "Demo consumer insurance", "description": SENDER_NOTE,
            "pricing": "", "key_benefits": [], "objection_responses": {},
        },
    }


def write_demo_config(root: Path) -> Path:
    path = root / "sellbird.yaml"
    path.write_text(yaml.safe_dump(demo_config_dict(), allow_unicode=True, sort_keys=False), encoding="utf-8")
    return path


def _phone(suffix: str) -> str:
    return f"+1555010{suffix}"


async def _demo_campaigns(state, ccfg, blocked: list[str]) -> str:
    """Try the demo campaigns with `ccfg`. Returns the first campaign id, or ""."""
    try:
        aca = await campaigns.create(state, name="ACA demo: consulta de cobertura", line="aca",
                                     objective="Demostración", config=ccfg, by="demo")
    except campaigns.OutboundBlocked as exc:
        blocked.append(str(exc))
        for name, line in (("Medicare Advantage demo: borrador", "medicare_advantage"),
                           ("Medicare Supplement demo: rechazada", "medicare_supplement")):
            try:
                await campaigns.create(state, name=name, line=line, objective="Demostración",
                                       config=ccfg, by="demo")
            except campaigns.OutboundBlocked as more:
                blocked.append(str(more))
        return ""
    await campaigns.set_body(state, aca, BODY_ACA, by="demo")
    await campaigns.prepare_audience(state, aca, ccfg)
    # Submitting rebuilds the audience, so the review comes after it.
    await campaigns.submit(state, aca, ccfg, by="demo")
    await campaigns.review_recipients(state, aca, by="Persona revisora (demo)")
    mad = await campaigns.create(state, name="Medicare Advantage demo: borrador", line="medicare_advantage",
                                 objective="Demostración", config=ccfg, by="demo")
    await campaigns.set_body(state, mad, BODY_MEDICARE, by="demo")
    old = await campaigns.create(state, name="Medicare Supplement demo: rechazada", line="medicare_supplement",
                                 objective="Demostración", config=ccfg, by="demo")
    await campaigns.set_body(state, old, BODY_MEDICARE, by="demo")
    await campaigns.prepare_audience(state, old, ccfg)
    await campaigns.submit(state, old, ccfg, by="demo")
    await campaigns.review_recipients(state, old, by="Persona revisora (demo)")
    await campaigns.reject(state, old, by="Persona revisora (demo)", reason="Demo: texto de prueba")
    return aca


async def seed(db_path: Path, config, *, campaign_config=None) -> dict:
    """Fill a fresh database with invented people, campaigns and replies.
    Refuses an existing database, so a rerun never mixes two sets of data."""
    ccfg = config if campaign_config is None else campaign_config
    if db_path.exists():
        raise FileExistsError(f"{db_path} already exists: pick an empty folder")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    state = StateManager(db_path=str(db_path))
    await state.init_db()
    ids: dict[str, str] = {}
    for index, (name, suffix, st, line, relation, consent, dnc) in enumerate(PEOPLE, start=1):
        cid = await consumers.create_consumer(
            state, config, source_ref=f"demo-{index:03d}", source_file="demo_file.xlsx",
            source_date="2026-11-02", channel="form", provenance="demo: invented record",
            full_name=name, phone=_phone(suffix), email=f"persona{index:02d}@example.com",
            request_text="Demo: quiero información.", state_verified=st,
            source_segment="LIST_A" if index % 2 else "LIST_B")
        ids[suffix] = cid
        await consumers.set_relation(state, cid, relation)
        if line:
            await consumers.set_interest(state, config, cid, line)
        if line and index % 3 == 0:
            await consumers.move_stage(state, config, cid, line, "contacted")
        if line and index % 5 == 0:
            await consumers.move_stage(state, config, cid, line, "appointment")
        if consent:
            await state.add_consent(phone=_phone(suffix), channel="sms", status="granted",
                                    evidence="demo consent", recorded_by="demo")
        if dnc:
            async with state._connect() as db:
                await db.execute("UPDATE consumers SET do_not_contact = 1 WHERE id = ?", (cid,))
                await db.commit()
    # Second record with the first one's number: kept, flagged, not merged.
    dup = await consumers.create_consumer(
        state, config, source_ref="demo-017", source_file="demo_file.xlsx", source_date="2026-11-09",
        channel="phone_call", provenance="demo: invented record", full_name=SHARED_NAME,
        phone=_phone(SHARED_PHONE_SUFFIX), state_verified="FL", source_segment="LIST_B")
    await consumers.set_interest(state, config, dup, "aca")
    await consumers.flag_possible_duplicate(state, dup, ids[SHARED_PHONE_SUFFIX])

    # Tasks and appointments, with one task already done.
    t1 = ids["0102"]
    await consumers.add_activity(state, t1, "task", note="due 2026-12-16 | Llamar para revisar la consulta",
                                 line="aca")
    await consumers.add_activity(state, ids["0103"], "appointment",
                                 note="due 2026-12-18 10:30 | Cita de demostración (ficticia)", line="aca")
    await consumers.add_activity(state, ids["0111"], "task",
                                 note="due 2026-12-12 | Enviar resumen (ficticio)", line="medicare_advantage")
    rows = await _task_ids(state)
    for task_id in rows[-1:]:
        await consumers.add_activity(state, ids["0111"], "task_done", note=f"done {task_id}")

    # Campaigns. Each step is the real module: nothing is sent. Consumer lines
    # are inbound only, so with the real configuration every creation is
    # refused, and the refusals are what the demo shows.
    blocked: list[str] = []
    aca = await _demo_campaigns(state, ccfg, blocked)

    # Replies: a question, a request for a call, and an opt-out.
    await campaigns.record_inbound(state, phone=_phone("0101"), text="¿Cuánto tiempo tarda la consulta?",
                                   config=config, campaign_id=aca)
    await campaigns.record_inbound(state, phone=_phone("0104"), text="Sí, llámeme por favor",
                                   config=config, campaign_id=aca)
    await campaigns.record_inbound(state, phone=_phone("0116"), text="STOP", config=config)

    # The interested replies, as the webhook stores them in ez_inbound, so the
    # prospects panel shows them. Invented texts; nothing is sent.
    from sellbird import interest
    from sellbird.eztexting import INBOUND_TABLE
    import sqlite3
    con = sqlite3.connect(str(db_path))
    with con:
        con.execute(INBOUND_TABLE)
        for key, suffix, text in (("demo-reply-1", "0101", "¿Cuánto tiempo tarda la consulta?"),
                                  ("demo-reply-2", "0104", "Sí, llámeme por favor")):
            con.execute("INSERT OR IGNORE INTO ez_inbound (dedupe_key, kind, phone, consumer_id, body, received, "
                        "created_at) VALUES (?, 'in', ?, ?, ?, '', '2026-12-20T16:00:00')",
                        (key, _phone(suffix), ids[suffix], text))
    con.close()
    interest.process_inbound(str(db_path))
    return {"aca_campaign": aca, "people": len(PEOPLE) + 1, "blocked": blocked}


PREVIEW_APPROVER = "Demo (ficticio)"
PREVIEW_TEXTS = {
    1: "DEMO · Hola, le escribimos de Ejemplo Seguros. ¿Le gustaría recibir un resumen corto sobre su cobertura?",
    2: "DEMO · Un dato útil: revisar su cobertura una vez al año ayuda a entender sus beneficios. Responda SI para recibirlo.",
}


async def seed_nurture_preview(db_path: Path, config) -> dict:
    """DEMO ONLY. Lifts the segment blocks in this demo process, so one lead can be walked
    through a proposal and an approval. Texts are invented and marked DEMO. Nothing is sent."""
    from sellbird import nurture, sms_templates
    sms_templates.BLOCKS.clear()
    state = StateManager(db_path=str(db_path))
    async with state._connect() as db:
        db.row_factory = consumers._row_factory
        async with db.execute("SELECT * FROM consumers WHERE do_not_contact = 0 ORDER BY full_name LIMIT 1") as cur:
            lead = await cur.fetchone()
    cid = lead["id"]
    await consumers.set_coverage(state, cid, "aca_vigente", by=PREVIEW_APPROVER)
    from sellbird import consent_form
    if not await consent_form.sms_documented(state, dict(lead)):
        # Enrolment needs a documented SMS yes on the consent form, not just a consent row.
        await consent_form.record(state, cid, channel="sms", action="grant", obtained_by=PREVIEW_APPROVER,
                                  documented_by=PREVIEW_APPROVER, source="otro",
                                  words="DEMO: sí de prueba, no se envía nada", scope="demo preview")
    for step, body in PREVIEW_TEXTS.items():
        tid = await sms_templates.create(state, name=f"DEMO · texto de prueba · paso {step}", segment="A",
                                         body=body, step=step, topic="coverage_reading")
        await sms_templates.submit(state, tid)
        await sms_templates.approve(state, tid, approver=PREVIEW_APPROVER)
    await nurture.enroll(state, config, cid, by=PREVIEW_APPROVER)
    return {"lead_id": cid, "lead_name": lead["full_name"]}


async def _task_ids(state) -> list[str]:
    async with state._connect() as db:
        async with db.execute("SELECT id FROM consumer_activities WHERE kind = 'task' ORDER BY created_at, rowid") as cur:
            return [r[0] for r in await cur.fetchall()]


def serve(root: Path, port: int, open_browser: bool = True) -> None:  # pragma: no cover - runs a server
    import uvicorn
    from starlette.middleware import Middleware

    from sellbird import dashboard, dashboard_auth as auth
    from sellbird.workspace_home import Home

    home = Home.for_root(root)
    # The demo's own page may be opened from another site (a link in an app or a
    # pane), so a top-level navigation to it is allowed. Nothing else changes.
    guard = Middleware(auth.DashboardGuard, store=auth.TokenStore(home.dashboard_token_file),
                       shell_navigation=frozenset({DEMO_PAGE}))
    app = dashboard.build_app(guard=guard)
    app.state.home = home
    token = auth.TokenStore(home.dashboard_token_file).get()
    link = f"http://127.0.0.1:{port}/static/crm.html#token={token}"
    print(f"Demo CRM at {link}")
    if open_browser:
        import webbrowser
        # The whole link in one piece: nothing to copy, so nothing can be cut off.
        webbrowser.open(link)
    print("This link works only for this run: each start makes a new one. Close any old demo tab first.")
    print("Invented data only. Nothing is sent, no provider is connected.")
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Seed and serve the CRM demo (invented data).")
    parser.add_argument("--dir", default="", help="empty folder for the demo (default: a new temp folder)")
    parser.add_argument("--port", type=int, default=5556)
    parser.add_argument("--seed-only", action="store_true")
    parser.add_argument("--no-browser", action="store_true", help="print the link but do not open it")
    parser.add_argument("--nurture-preview", action="store_true",
                        help="DEMO ONLY: lift the segment blocks in this process and enrol one lead, to walk a proposal")
    args = parser.parse_args(argv)
    root = Path(args.dir) if args.dir else Path(tempfile.mkdtemp(prefix="sellbird-crm-demo-"))
    from sellbird.paths import PROJECT_ROOT
    if root.resolve().is_relative_to((PROJECT_ROOT / "data").resolve()):
        print("Refused: the demo folder must not be the project's data folder.")
        return 1
    root.mkdir(parents=True, exist_ok=True)
    config_path = write_demo_config(root)
    from sellbird.config import load_config
    config = load_config(str(config_path))
    result = asyncio.run(seed(root / "data" / "sellbird.db", config))
    print(f"Seeded {result['people']} invented people, 3 campaigns, replies and tasks in {root}")
    if args.nurture_preview:
        preview = asyncio.run(seed_nurture_preview(root / "data" / "sellbird.db", config))
        print(f"PREVIEW ONLY: segment blocks lifted in this demo process. One lead enrolled: {preview['lead_name']}.")
    if args.seed_only:
        return 0
    serve(root, args.port, open_browser=not args.no_browser)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
