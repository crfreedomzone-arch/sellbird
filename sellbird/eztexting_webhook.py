"""Public receiver for EZ Texting callbacks.

This is a separate app, NOT mounted in the local dashboard: EZ Texting must be
able to reach it over HTTPS from the internet, and the dashboard is private.
Run it on a server or behind a tunnel you control, for example:

    uvicorn sellbird.eztexting_webhook:app --host 127.0.0.1 --port 8080

and point an HTTPS address at POST /webhooks/eztexting. Register that address
in EZ Texting with the event types inbound_text.received and keyword.opt_in.

It answers only that one route. Every callback is checked against
X-Signature-256 with EZTEXTING_WEBHOOK_SECRET before anything is read or stored.
Nothing here sends a text.
"""

from __future__ import annotations

import os

from dotenv import load_dotenv
from fastapi import FastAPI, Request, Response

from sellbird import eztexting
from sellbird.state import StateManager

load_dotenv()

MAX_BODY_BYTES = 64 * 1024

app = FastAPI(title="Sellbird EZ Texting receiver", docs_url=None, redoc_url=None, openapi_url=None)


def _db_path() -> str:
    return StateManager().db_path


@app.post("/webhooks/eztexting")
async def eztexting_callback(request: Request) -> Response:
    raw = await request.body()
    if len(raw) > MAX_BODY_BYTES:
        return Response(status_code=413)
    status = eztexting.handle_inbound(
        _db_path(),
        raw,
        request.headers.get("X-Signature-256", ""),
        os.environ.get("EZTEXTING_WEBHOOK_SECRET", "").strip(),
    )
    return Response(status_code=status)
