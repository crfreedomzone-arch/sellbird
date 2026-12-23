"""Audit bridge: send a written question to an OpenAI model and keep the answer on disk.

Nothing runs in the background. A question is sent only when someone runs
`python -m sellbird.audit_bridge send <id>`. Every step leaves a file:

  data/internal/audit_bridge/outbox/<id>.json   the question and its status
  data/internal/audit_bridge/inbox/<id>.json    the answer (or the error)

Status values: pending (written, not sent), answered (a real answer was saved),
error (the call failed; nothing is treated as an answer).

The API key is read from the environment (set it in .env yourself). It is never
written to a file, printed, or put in an error message. The model is also read from
the environment (OPENAI_AUDIT_MODEL); there is no default, because the model sets
the cost. A recommendation is never an approval: this module applies nothing.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

import httpx

API_URL = "https://api.openai.com/v1/responses"
KEY_ENV = "OPENAI_API_KEY"
MODEL_ENV = "OPENAI_AUDIT_MODEL"
MAX_QUESTION_CHARS = 20000
TIMEOUT_SECONDS = 120.0

SYSTEM_PROMPT = (
    "You are an independent technical auditor for the Sellbird project. "
    "You recommend; you never approve. Only the project owner authorises merges, commits, "
    "pushes, production changes, migrations on real data, or real messages. "
    "Answer in Spanish, one line per decision, with ACCEPT, CHANGE or REJECT and a reason."
)

_SECRET_LIKE = re.compile(r"sk-[A-Za-z0-9_\-]{16,}")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class BridgeError(ValueError):
    pass


def base_dir(project_root: Path) -> Path:
    return Path(project_root) / "data" / "internal" / "audit_bridge"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _check_id(question_id: str) -> str:
    if not _ID.match(question_id or ""):
        raise BridgeError("question id must be letters, digits, dots, dashes or underscores")
    return question_id


def write_question(project_root: Path, question_id: str, question: str) -> Path:
    """Put a question in the outbox as pending. Nothing is sent."""
    _check_id(question_id)
    text = (question or "").strip()
    if not text:
        raise BridgeError("the question is empty")
    if len(text) > MAX_QUESTION_CHARS:
        raise BridgeError(f"the question is longer than {MAX_QUESTION_CHARS} characters")
    if _SECRET_LIKE.search(text):
        raise BridgeError("the question looks like it contains a key; remove it and try again")
    outbox = base_dir(project_root) / "outbox"
    outbox.mkdir(parents=True, exist_ok=True)
    path = outbox / f"{question_id}.json"
    if path.exists():
        raise BridgeError(f"question {question_id} already exists; use a new id")
    record = {"id": question_id, "status": "pending", "created_at": _now(), "question": text}
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def extract_text(payload: dict) -> str:
    """Return the model's text from a Responses API payload. Empty string if none."""
    direct = payload.get("output_text")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    parts = []
    for item in payload.get("output") or []:
        if not isinstance(item, dict) or item.get("type") != "message":
            continue
        for block in item.get("content") or []:
            if isinstance(block, dict) and block.get("type") == "output_text":
                parts.append(str(block.get("text", "")))
    return "\n".join(p for p in parts if p).strip()


def _scrub(message: str, key: str) -> str:
    cleaned = message.replace(key, "[key removed]") if key else message
    return _SECRET_LIKE.sub("[key removed]", cleaned)[:500]


def _save_inbox(project_root: Path, question_id: str, record: dict) -> Path:
    inbox = base_dir(project_root) / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    path = inbox / f"{question_id}.json"
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _update_outbox(project_root: Path, question_id: str, **fields) -> None:
    path = base_dir(project_root) / "outbox" / f"{question_id}.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    record.update(fields)
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")


def send(project_root: Path, question_id: str, *, client: httpx.Client | None = None,
         env: dict | None = None) -> dict:
    """Send one pending question and save the answer or the error. Returns the inbox record."""
    _check_id(question_id)
    env = os.environ if env is None else env
    outbox_path = base_dir(project_root) / "outbox" / f"{question_id}.json"
    if not outbox_path.exists():
        raise BridgeError(f"no question {question_id} in the outbox")
    question = json.loads(outbox_path.read_text(encoding="utf-8"))
    if question.get("status") != "pending":
        raise BridgeError(f"question {question_id} is {question.get('status')}; it is not sent twice")

    key = (env.get(KEY_ENV) or "").strip()
    model = (env.get(MODEL_ENV) or "").strip()

    def fail(reason: str) -> dict:
        record = {"id": question_id, "status": "error", "received_at": _now(),
                  "model": model, "error": _scrub(reason, key)}
        _save_inbox(project_root, question_id, record)
        _update_outbox(project_root, question_id, status="error", error=record["error"])
        return record

    if not key:
        return fail(f"{KEY_ENV} is not set in the environment (.env)")
    if not model:
        return fail(f"{MODEL_ENV} is not set; choose the model yourself (it sets the cost)")

    body = {"model": model, "instructions": SYSTEM_PROMPT, "input": question["question"]}
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    owns_client = client is None
    http = client or httpx.Client(timeout=TIMEOUT_SECONDS)
    try:
        response = http.post(API_URL, headers=headers, json=body)
    except httpx.HTTPError as error:
        return fail(f"request failed: {type(error).__name__}")
    finally:
        if owns_client:
            http.close()

    if response.status_code != 200:
        return fail(f"the API answered HTTP {response.status_code}")
    try:
        payload = response.json()
    except ValueError:
        return fail("the API answer was not JSON")
    text = extract_text(payload)
    if not text:
        return fail("the API answer had no text")

    record = {
        "id": question_id,
        "status": "answered",
        "received_at": _now(),
        "model": model,
        "response_id": str(payload.get("id", ""))[:80],
        "response_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "response_text": text,
    }
    _save_inbox(project_root, question_id, record)
    _update_outbox(project_root, question_id, status="answered", answered_at=record["received_at"])
    return record


def read_answers(project_root: Path) -> list[dict]:
    """Only real answers. Errors and pending questions are never returned as answers."""
    inbox = base_dir(project_root) / "inbox"
    if not inbox.exists():
        return []
    answers = []
    for path in sorted(inbox.glob("*.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        if record.get("status") == "answered":
            answers.append(record)
    return answers


def main(argv: list[str] | None = None) -> int:
    import argparse
    from dotenv import load_dotenv

    root = Path(__file__).resolve().parent.parent
    load_dotenv(root / ".env")
    parser = argparse.ArgumentParser(prog="python -m sellbird.audit_bridge")
    sub = parser.add_subparsers(dest="command", required=True)
    ask = sub.add_parser("ask", help="write a question into the outbox (not sent)")
    ask.add_argument("id")
    ask.add_argument("file", help="path to a text file with the question")
    snd = sub.add_parser("send", help="send one pending question and save the answer")
    snd.add_argument("id")
    sub.add_parser("answers", help="list saved answers")
    args = parser.parse_args(argv)

    if args.command == "ask":
        path = write_question(root, args.id, Path(args.file).read_text(encoding="utf-8"))
        print(f"written to outbox: {path.name} (status pending, not sent)")
        return 0
    if args.command == "send":
        record = send(root, args.id)
        print(f"{args.id}: {record['status']}" + (f" ({record['error']})" if record["status"] == "error" else ""))
        return 0 if record["status"] == "answered" else 1
    for record in read_answers(root):
        print(f"{record['id']}: answered {record['received_at']} sha256={record['response_sha256'][:12]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
