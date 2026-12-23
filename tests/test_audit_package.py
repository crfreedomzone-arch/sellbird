"""The audit package generator: fingerprint, exclusions, and the 'not approved' header.

Each test builds a throwaway git repository. Fictional data only."""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import audit_package as ap  # noqa: E402


def _git(repo, *args):
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True,
                   env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
                        "PATH": __import__("os").environ["PATH"]})


@pytest.fixture
def repo(tmp_path):
    _git(tmp_path, "init", "-q")
    (tmp_path / "app.py").write_text("print('one')\n", encoding="utf-8")
    _git(tmp_path, "add", "app.py")
    _git(tmp_path, "commit", "-q", "-m", "base")
    return tmp_path


def test_the_package_says_it_is_not_an_approval(repo):
    text = ap.build(repo, "AUD-TEST-1", today="2026-12-23")
    assert "NO APROBADO" in text
    assert "AUD-TEST-1" not in ap.NOT_APPROVED
    assert "Reviewer verdict" in text
    assert "Pending" in text


def test_the_package_records_the_base_commit_and_the_changed_file(repo):
    (repo / "app.py").write_text("print('two')\n", encoding="utf-8")
    text = ap.build(repo, "AUD-TEST-2")
    head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=repo,
                          capture_output=True, text=True, check=True).stdout.strip()
    assert f"`{head}`" in text
    assert "app.py" in text


def test_the_fingerprint_changes_when_the_diff_changes(repo):
    (repo / "app.py").write_text("print('two')\n", encoding="utf-8")
    first = ap.fingerprint(repo)
    (repo / "app.py").write_text("print('three')\n", encoding="utf-8")
    assert ap.fingerprint(repo) != first


def test_the_fingerprint_is_stable_for_the_same_state(repo):
    (repo / "app.py").write_text("print('two')\n", encoding="utf-8")
    assert ap.fingerprint(repo) == ap.fingerprint(repo)


def test_secrets_and_data_never_appear_in_the_package(repo):
    (repo / ".env").write_text("API_KEY=not-a-real-key\n", encoding="utf-8")
    (repo / "credentials.json").write_text("{}", encoding="utf-8")
    (repo / "data").mkdir()
    (repo / "data" / "sellbird.db").write_bytes(b"sqlite")
    (repo / "notes.md").write_text("ok\n", encoding="utf-8")
    text = ap.build(repo, "AUD-TEST-3")
    assert ".env" not in text
    assert "credentials.json" not in text
    assert "sellbird.db" not in text
    assert "notes.md" in text
    assert "not-a-real-key" not in text


def test_the_fingerprint_ignores_excluded_files(repo):
    before = ap.fingerprint(repo)
    (repo / ".env").write_text("API_KEY=changed\n", encoding="utf-8")
    assert ap.fingerprint(repo) == before


def test_test_output_is_included_as_given(repo):
    text = ap.build(repo, "AUD-TEST-4", tests_text="648 passed, 10 skipped")
    assert "648 passed, 10 skipped" in text


def test_nothing_is_written_when_no_output_path_is_given(repo, capsys, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["audit_package.py", "--repo", str(repo), "--id", "AUD-TEST-5"])
    ap.main()
    assert "NO APROBADO" in capsys.readouterr().out


def test_accents_and_symbols_in_content_do_not_break_the_package(repo):
    (repo / "nota.md").write_text("¿Cuánto cuesta? Ñandú, código, «comillas» — ok\n", encoding="utf-8")
    (repo / "app.py").write_text("print('dos ñ')\n", encoding="utf-8")
    text = ap.build(repo, "AUD-TEST-6")
    assert "nota.md" in text
    assert len(ap.fingerprint(repo)) == 16
