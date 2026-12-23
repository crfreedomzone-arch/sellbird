"""EZ Texting as Sellbird's SMS provider, through your own account.

Four values in ``.env``, typed by you (never pasted into chat):

    EZTEXTING_KEY_ID=ezk_...            # API key ID
    EZTEXTING_KEY_SECRET=...            # API key secret
    EZTEXTING_WEBHOOK_SECRET=...        # 32+ random characters, signs incoming callbacks
    EZTEXTING_FROM_NUMBER=15551234567   # only if the account has several numbers

Scopes the API key needs: messages:write, message-reports:read,
webhooks:read, webhooks:write.

Sending: ``POST /v1/messages`` (Basic auth). A send that fails is never retried
here, because a timeout after EZ Texting accepted it would send twice.

Incoming texts: pushed by a webhook (``inbound_text.received``). The receiver
must be reachable over HTTPS from the internet; a locally running dashboard
cannot receive it. Each callback is checked against ``X-Signature-256``
(HMAC-SHA256 of the raw body, base64) before anything is read. Each callback is
stored once, STOP takes the number off the do-not-contact list, and a text is
linked to the lead with the same number. A keyword opt-in is recorded but does
NOT count as consent: consent is recorded by a person, not inferred.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import sqlite3
from datetime import datetime, timezone

from sellbird import consent

API = "https://a.eztexting.com"
TIMEOUT_SECONDS = 30.0
EVENTS = ("inbound_text.received", "keyword.opt_in")

INBOUND_TABLE = """
CREATE TABLE IF NOT EXISTS ez_inbound (
  dedupe_key TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  phone TEXT NOT NULL,
  consumer_id TEXT DEFAULT '',
  body TEXT DEFAULT '',
  received TEXT DEFAULT '',
  created_at TEXT NOT NULL)
"""


class EzTextingError(Exception):
    """EZ Texting refused, or could not be reached. Safe to show.

    ``definitive`` is True only when the provider clearly did not send the text
    (a 400/401/403/422 answer). Anything else is ambiguous: the text may have
    gone out, and the caller must not resend it automatically."""

    def __init__(self, message: str, *, definitive: bool = False):
        super().__init__(message)
        self.definitive = definitive


def _digits(phone: str) -> str:
    return re.sub(r"\D", "", phone or "")


class EzTextingClient:
    def __init__(self, key_id: str, key_secret: str, *, from_number: str = "", http=None):
        self._auth = base64.b64encode(f"{key_id}:{key_secret}".encode()).decode()
        self.from_number = from_number
        self._http = http

    @classmethod
    def from_env(cls, env=os.environ, http=None) -> "EzTextingClient | None":
        if connection_problem(env):
            return None
        return cls(env["EZTEXTING_KEY_ID"].strip(), env["EZTEXTING_KEY_SECRET"].strip(),
                   from_number=env.get("EZTEXTING_FROM_NUMBER", "").strip(), http=http)

    async def _post(self, path: str, body: dict) -> dict:
        import httpx
        headers = {"Authorization": f"Basic {self._auth}", "Content-Type": "application/json"}
        try:
            if self._http is not None:
                response = await self._http.request("POST", API + path, headers=headers, json=body)
            else:
                async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as client:
                    response = await client.request("POST", API + path, headers=headers, json=body)
        except Exception as e:
            # Ambiguous: it may have been sent. The caller must not resend.
            raise EzTextingError(f"EZ Texting could not be reached ({type(e).__name__}); the text may or may not have gone")
        try:
            data = response.json()
        except ValueError:
            data = {}
        if response.status_code >= 400:
            title = str(data.get("title") or "") if isinstance(data, dict) else ""
            # 429 and 5xx are not treated as definitive: the provider may have accepted the text.
            definitive = response.status_code in (400, 401, 403, 422)
            raise EzTextingError(f"EZ Texting answered {response.status_code}" + (f": {title}" if title else ""),
                                 definitive=definitive)
        return data if isinstance(data, dict) else {}

    async def send(self, to: str, body: str) -> dict:
        """Send one text. Returns {"sid", "status"}. ``sid`` is EZ Texting's message id."""
        number = _digits(to)
        if len(number) == 10:
            number = "1" + number
        payload = {"toNumbers": [number], "message": body}
        if self.from_number:
            payload["fromNumber"] = _digits(self.from_number)
        data = await self._post("/v1/messages", payload)
        return {"sid": str(data.get("id") or ""), "status": "accepted"}

    async def inbound_since(self, since=None, limit: int = 50) -> list[dict]:
        """Texts arrive by webhook, not by polling. Kept so the texting module
        can call every provider the same way: always empty here."""
        return []


async def check_credentials(env=os.environ, http=None) -> dict:
    """Is the API key accepted? One read-only request: GET /v1/credits (the balance).

    Never sends a text: it is the only request this function makes, and it is a GET.
    The key and the response body are never returned or logged; only a status."""
    problem = connection_problem(env)
    if problem:
        return {"ok": False, "reason": problem}
    client = EzTextingClient.from_env(env, http=http)
    import httpx
    headers = {"Authorization": f"Basic {client._auth}"}
    try:
        if http is not None:
            response = await http.request("GET", API + "/v1/credits", headers=headers)
        else:
            async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as session:
                response = await session.request("GET", API + "/v1/credits", headers=headers)
    except Exception as e:
        return {"ok": False, "reason": f"EZ Texting could not be reached ({type(e).__name__})"}
    if response.status_code == 200:
        return {"ok": True, "status": 200}
    return {"ok": False, "status": response.status_code,
            "reason": f"EZ Texting answered {response.status_code}; check the key and its scope"}


def connection_problem(env=os.environ) -> str:
    """Why EZ Texting can't be used yet, or '' when it is connected."""
    missing = [k for k in ("EZTEXTING_KEY_ID", "EZTEXTING_KEY_SECRET") if not env.get(k, "").strip()]
    if missing:
        return "not set in .env: " + ", ".join(missing)
    return ""


def signature_ok(raw: bytes, header: str, secret: str) -> bool:
    """Does X-Signature-256 match the raw body? Constant-time compare."""
    if not secret or not header:
        return False
    expected = base64.b64encode(hmac.new(secret.encode(), raw, hashlib.sha256).digest()).decode()
    return hmac.compare_digest(expected, header.strip())


def _classify(payload: dict) -> str:
    if payload.get("type") == "keyword.opt_in":
        return "opt_in"
    if payload.get("optOut") is True or consent.is_stop(payload.get("message") or ""):
        return "stop"
    if re.fullmatch(r"\s*help\W*", str(payload.get("message") or ""), re.I):
        return "help"
    return "in"


def handle_inbound(db_path: str, raw: bytes, signature: str, secret: str,
                   now: datetime | None = None) -> int:
    """Process one webhook callback. Returns the HTTP status to answer with.

    200 duplicate (already stored), 204 stored, 400 unreadable,
    401 bad signature, 503 webhook secret not set."""
    if not secret:
        return 503
    if not signature_ok(raw, signature, secret):
        return 401
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return 400
    if not isinstance(payload, dict) or payload.get("type") not in EVENTS:
        return 204
    phone = consent.normalise_phone(str(payload.get("fromNumber") or ""))
    if not phone:
        return 400
    kind = _classify(payload)
    stamp = (now or datetime.now(timezone.utc)).replace(tzinfo=None).isoformat()
    dedupe_key = hashlib.sha256(raw).hexdigest()
    con = sqlite3.connect(db_path)
    try:
        con.execute(INBOUND_TABLE)
        consumer_id = _consumer_for_phone(con, phone)
        with con:
            cursor = con.execute(
                "INSERT OR IGNORE INTO ez_inbound (dedupe_key, kind, phone, consumer_id, body, received, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (dedupe_key, kind, phone, consumer_id, str(payload.get("message") or "")[:1600],
                 str(payload.get("received") or ""), stamp))
            if cursor.rowcount == 0:
                return 200
            if kind == "stop":
                # Upsert: a STOP upgrades an existing manual block to opted_out (never removed).
                con.execute("INSERT INTO phone_blocks (phone, reason, source, created_at) "
                            "VALUES (?, 'opted_out', 'ez_texting_stop', ?) "
                            "ON CONFLICT(phone) DO UPDATE SET reason = 'opted_out', source = 'ez_texting_stop'",
                            (phone, stamp))
                if consumer_id:
                    con.execute("UPDATE consumers SET do_not_contact = 1, updated_at = ? WHERE id = ?",
                                (stamp, consumer_id))
        return 204
    finally:
        con.close()


def _consumer_for_phone(con: sqlite3.Connection, phone: str) -> str:
    """The lead whose number is this one, or '' when none matches."""
    for row in con.execute("SELECT id, phone FROM consumers WHERE import_status != 'test_record' AND phone != ''"):
        if consent.normalise_phone(row[1]) == phone:
            return row[0]
    return ""


def history(db_path: str, consumer_id: str) -> list[dict]:
    """Texts that came in from one lead, oldest first."""
    con = sqlite3.connect(db_path)
    try:
        con.execute(INBOUND_TABLE)
        rows = con.execute(
            "SELECT kind, body, received, created_at FROM ez_inbound WHERE consumer_id = ? ORDER BY created_at",
            (consumer_id,)).fetchall()
    finally:
        con.close()
    return [{"kind": k, "body": b, "received": r, "created_at": c} for k, b, r, c in rows]
