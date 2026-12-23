"""Assisted audit, no API and no browser.

Claude writes a question to docs/audit_outbox/<ID>.md. The owner shares that file with
ChatGPT by hand. ChatGPT's answer is saved to a text file and imported with its ID.
Until a real answer is imported, the audit is shown as PENDING. Nothing is sent anywhere.

Commands:
  python -m sellbird.audit_manual new <ID> <context.txt>   write a question (PENDING)
  python -m sellbird.audit_manual list                     list audits and their status
  python -m sellbird.audit_manual import <ID> <answer.txt>  import an answer, after checking its ID
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from pathlib import Path

ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
ANSWER_ID_RE = re.compile(r"^AUDIT-ID:\s*(\S+)\s*$", re.MULTILINE)
DECISION_RE = re.compile(r"^DECISI[ÓO]N\s+\S+.*?:\s*(ACEPTAR|CAMBIAR|RECHAZAR)\b", re.MULTILINE | re.IGNORECASE)
MAX_CHARS = 30000

PENDING = "PENDIENTE DE AUDITORÍA"
ANSWERED = "RESPUESTA REAL RECIBIDA"


class ManualAuditError(ValueError):
    pass


def outbox(root: Path) -> Path:
    return Path(root) / "docs" / "audit_outbox"


def inbox(root: Path) -> Path:
    return Path(root) / "docs" / "audit_inbox"


def _check_id(audit_id: str) -> str:
    if not ID_RE.match(audit_id or ""):
        raise ManualAuditError("the ID must be letters, digits, dots, dashes or underscores")
    return audit_id


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new(root: Path, audit_id: str, context: str) -> Path:
    """Write a question for the owner to share with ChatGPT. Status: pending."""
    _check_id(audit_id)
    body = (context or "").strip()
    if not body:
        raise ManualAuditError("the context is empty")
    if len(body) > MAX_CHARS:
        raise ManualAuditError(f"the context is longer than {MAX_CHARS} characters")
    path = outbox(root) / f"{audit_id}.md"
    if path.exists():
        raise ManualAuditError(f"audit {audit_id} already exists; use a new ID")
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join([
        f"# Audit {audit_id}",
        "",
        f"Estado: **{PENDING}**. No hay respuesta de ChatGPT hasta que se importe una.",
        f"Fecha de la consulta: {_now()}",
        "",
        "## Contexto, decisiones pendientes y restricciones",
        "",
        body,
        "",
        "## Formato de respuesta pedido a ChatGPT",
        "",
        f"La primera línea debe ser `AUDIT-ID: {audit_id}`.",
        "Después, una línea por decisión: `DECISIÓN <letra>: ACEPTAR | CAMBIAR | RECHAZAR — motivo`.",
        "Luego `RIESGOS NUEVOS:` y `REQUIERE AUTORIZACIÓN DEL PROPIETARIO:`.",
        "ChatGPT recomienda; no aprueba, no autoriza merges, commits, push ni producción.",
        "",
    ])
    path.write_text(text, encoding="utf-8")
    write_index(root)
    return path


def _answers(root: Path) -> dict[str, Path]:
    found = {}
    if inbox(root).exists():
        for path in inbox(root).glob("*.md"):
            found[path.stem] = path
    return found


def status_of(root: Path, audit_id: str) -> str:
    return ANSWERED if audit_id in _answers(root) else PENDING


def list_audits(root: Path) -> list[tuple[str, str]]:
    if not outbox(root).exists():
        return []
    return [(p.stem, status_of(root, p.stem)) for p in sorted(outbox(root).glob("*.md"))
            if p.name != "INDEX.md"]


def write_index(root: Path) -> Path:
    """docs/audit_outbox/INDEX.md: every audit with its status. Pending until answered."""
    rows = [f"| {audit_id} | {status} |" for audit_id, status in list_audits(root)]
    pending = sum(1 for _, s in list_audits(root) if s == PENDING)
    lines = [
        "# Auditorías",
        "",
        f"Pendientes: **{pending}**. Una auditoría sigue pendiente hasta que se importe una respuesta real.",
        "",
        "| ID | Estado |",
        "|---|---|",
        *rows,
        "",
    ]
    path = outbox(root) / "INDEX.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def check_answer(audit_id: str, answer: str) -> None:
    """Refuse an answer that is not for this audit or has no decision lines."""
    text = (answer or "").strip()
    if not text:
        raise ManualAuditError("the answer is empty")
    ids = ANSWER_ID_RE.findall(text)
    if not ids:
        raise ManualAuditError("the answer has no 'AUDIT-ID:' line; it was not requested for this audit")
    if ids[0] != audit_id:
        raise ManualAuditError(f"the answer is for {ids[0]}, not {audit_id}")
    if not DECISION_RE.search(text):
        raise ManualAuditError("the answer has no decision line (ACEPTAR, CAMBIAR or RECHAZAR)")


def import_answer(root: Path, audit_id: str, answer: str) -> Path:
    """Save a real answer after checking its ID. Marks the audit as answered."""
    _check_id(audit_id)
    if not (outbox(root) / f"{audit_id}.md").exists():
        raise ManualAuditError(f"no audit {audit_id} in the outbox")
    check_answer(audit_id, answer)
    text = answer.strip()
    if len(text) > MAX_CHARS:
        raise ManualAuditError(f"the answer is longer than {MAX_CHARS} characters")
    path = inbox(root) / f"{audit_id}.md"
    if path.exists():
        raise ManualAuditError(f"an answer for {audit_id} is already imported")
    path.parent.mkdir(parents=True, exist_ok=True)
    header = "\n".join([
        f"# Respuesta de auditoría {audit_id}",
        "",
        f"Estado: **{ANSWERED}**",
        f"Importada: {_now()}",
        f"SHA-256 del texto: `{hashlib.sha256(text.encode('utf-8')).hexdigest()}`",
        "",
        "---",
        "",
    ])
    path.write_text(header + text + "\n", encoding="utf-8")
    write_index(root)
    return path


def main(argv: list[str] | None = None) -> int:
    import argparse

    root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(prog="python -m sellbird.audit_manual")
    sub = parser.add_subparsers(dest="command", required=True)
    p_new = sub.add_parser("new")
    p_new.add_argument("id")
    p_new.add_argument("context_file")
    sub.add_parser("list")
    p_imp = sub.add_parser("import")
    p_imp.add_argument("id")
    p_imp.add_argument("answer_file")
    args = parser.parse_args(argv)
    try:
        if args.command == "new":
            path = new(root, args.id, Path(args.context_file).read_text(encoding="utf-8"))
            print(f"{args.id}: {PENDING} (written to {path})")
        elif args.command == "list":
            audits = list_audits(root)
            for audit_id, status in audits:
                print(f"{audit_id}: {status}")
            print(f"pending: {sum(1 for _, s in audits if s == PENDING)} of {len(audits)}")
        else:
            path = import_answer(root, args.id, Path(args.answer_file).read_text(encoding="utf-8"))
            print(f"{args.id}: {ANSWERED} (saved to {path})")
    except ManualAuditError as error:
        print(f"refused: {error}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
