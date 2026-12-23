"""Build an audit package for one delivery. Offline: calls no service, reads no keys.

The package records what was audited (commit, changed files, a fingerprint of the
working diff, test output you pass in) and states that it is NOT an approval. Only
an explicit approval from the owner, after a reviewer's verdict, counts. An audit
never authorises production, texts, credentials, migrations or merges.

Usage:
    python scripts/audit_package.py --id AUD-2026-12-23-002 --tests-log tests.txt --out docs/audit_handoff.md
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import subprocess
from datetime import date
from pathlib import Path

# Never included in a package, even if a file is untracked: secrets and private data.
EXCLUDE = (".env", ".env.*", "*.key", "*.pem", "credentials*", "*token*", "data/*",
           "*.db", "*.sqlite", "*.sqlite3", "homelab-transfer/*")

NOT_APPROVED = ("Estado de aprobación: NO APROBADO. Este paquete no es una aprobación. "
                "Solo cuenta una revisión explícita del revisor y una autorización explícita del propietario.")


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=repo, capture_output=True, check=True,
                            encoding="utf-8", errors="replace")
    return result.stdout


def excluded(path: str) -> bool:
    name = path.replace("\\", "/")
    return any(fnmatch.fnmatch(name, pat) or fnmatch.fnmatch(Path(name).name, pat) for pat in EXCLUDE)


def untracked(repo: Path) -> list[str]:
    out = _git(repo, "ls-files", "--others", "--exclude-standard")
    return sorted(p for p in out.splitlines() if p and not excluded(p))


def fingerprint(repo: Path) -> str:
    """sha256 over the tracked diff and the contents of the untracked files that are not excluded."""
    digest = hashlib.sha256()
    digest.update(_git(repo, "diff", "HEAD").encode("utf-8"))
    for rel in untracked(repo):
        digest.update(rel.encode("utf-8"))
        digest.update((repo / rel).read_bytes())
    return digest.hexdigest()[:16]


def build(repo: Path, audit_id: str, tests_text: str = "", today: str = "") -> str:
    head = _git(repo, "rev-parse", "--short", "HEAD").strip()
    branch = _git(repo, "branch", "--show-current").strip()
    stat = _git(repo, "diff", "--stat", "HEAD").strip() or "(no tracked changes)"
    files = [line for line in _git(repo, "status", "--short").splitlines()
             if not excluded(line[3:].strip())]
    lines = [
        f"# Audit package {audit_id}",
        "",
        NOT_APPROVED,
        "",
        f"- Date: {today or date.today().isoformat()}",
        f"- Branch: `{branch}`",
        f"- Base commit: `{head}`",
        f"- Working diff fingerprint: `{fingerprint(repo)}`",
        "",
        "## Changed files (secrets, databases and data folders excluded)",
        "```",
        *(files or ["(none)"]),
        "```",
        "",
        "## Diff stat",
        "```",
        stat,
        "```",
        "",
        "## Test output (as given by the author)",
        "```",
        tests_text.strip() or "(no test output attached)",
        "```",
        "",
        "## Reviewer verdict",
        "Pending. Written only by the reviewer, pasted back by the owner.",
    ]
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", default=".")
    parser.add_argument("--id", required=True)
    parser.add_argument("--tests-log", default="")
    parser.add_argument("--out", default="")
    args = parser.parse_args()
    tests = Path(args.tests_log).read_text(encoding="utf-8") if args.tests_log else ""
    text = build(Path(args.repo).resolve(), args.id, tests)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    else:
        print(text)


if __name__ == "__main__":
    main()
