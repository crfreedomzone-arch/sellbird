"""Assisted audit: questions, index, and import with an ID check. Fictional data, temp folders."""

import pytest

from sellbird import audit_manual as am

GOOD = (
    "AUDIT-ID: AUD-T-1\n"
    "DECISIÓN A: ACEPTAR — la secuencia de migraciones es correcta.\n"
    "DECISIÓN B: CAMBIAR — revisar ambigüedades antes de bloquear.\n"
    "RIESGOS NUEVOS: ninguno.\n"
    "REQUIERE AUTORIZACIÓN DEL PROPIETARIO: sí, para fusionar.\n"
)


def test_a_new_audit_is_pending_and_listed_as_pending(tmp_path):
    am.new(tmp_path, "AUD-T-1", "Decision A: migrations.")
    assert am.list_audits(tmp_path) == [("AUD-T-1", am.PENDING)]
    index = (tmp_path / "docs" / "audit_outbox" / "INDEX.md").read_text(encoding="utf-8")
    assert "Pendientes: **1**" in index
    assert "PENDIENTE DE AUDITORÍA" in (tmp_path / "docs" / "audit_outbox" / "AUD-T-1.md").read_text(encoding="utf-8")


def test_an_existing_id_is_refused(tmp_path):
    am.new(tmp_path, "AUD-T-2", "x")
    with pytest.raises(am.ManualAuditError):
        am.new(tmp_path, "AUD-T-2", "y")


def test_bad_ids_and_empty_context_are_refused(tmp_path):
    with pytest.raises(am.ManualAuditError):
        am.new(tmp_path, "../x", "a")
    with pytest.raises(am.ManualAuditError):
        am.new(tmp_path, "AUD-T-3", "   ")


def test_an_answer_for_the_right_id_is_imported_and_the_audit_is_answered(tmp_path):
    am.new(tmp_path, "AUD-T-1", "Decision A.")
    am.import_answer(tmp_path, "AUD-T-1", GOOD)
    assert am.list_audits(tmp_path) == [("AUD-T-1", am.ANSWERED)]
    saved = (tmp_path / "docs" / "audit_inbox" / "AUD-T-1.md").read_text(encoding="utf-8")
    assert am.ANSWERED in saved and "SHA-256" in saved
    index = (tmp_path / "docs" / "audit_outbox" / "INDEX.md").read_text(encoding="utf-8")
    assert "Pendientes: **0**" in index


def test_an_answer_for_another_id_is_refused_and_nothing_is_saved(tmp_path):
    am.new(tmp_path, "AUD-T-1", "Decision A.")
    with pytest.raises(am.ManualAuditError, match="not AUD-T-1"):
        am.import_answer(tmp_path, "AUD-T-1", GOOD.replace("AUD-T-1", "AUD-T-9"))
    assert am.status_of(tmp_path, "AUD-T-1") == am.PENDING


def test_an_answer_without_an_id_line_is_refused(tmp_path):
    am.new(tmp_path, "AUD-T-1", "Decision A.")
    with pytest.raises(am.ManualAuditError, match="no 'AUDIT-ID"):
        am.import_answer(tmp_path, "AUD-T-1", "DECISIÓN A: ACEPTAR — ok")


def test_an_answer_without_a_decision_line_is_refused(tmp_path):
    am.new(tmp_path, "AUD-T-1", "Decision A.")
    with pytest.raises(am.ManualAuditError, match="no decision line"):
        am.import_answer(tmp_path, "AUD-T-1", "AUDIT-ID: AUD-T-1\nTodo bien.")


def test_an_import_for_an_unknown_audit_is_refused(tmp_path):
    with pytest.raises(am.ManualAuditError, match="no audit"):
        am.import_answer(tmp_path, "AUD-NOPE", GOOD.replace("AUD-T-1", "AUD-NOPE"))


def test_a_second_import_for_the_same_audit_is_refused(tmp_path):
    am.new(tmp_path, "AUD-T-1", "Decision A.")
    am.import_answer(tmp_path, "AUD-T-1", GOOD)
    with pytest.raises(am.ManualAuditError, match="already imported"):
        am.import_answer(tmp_path, "AUD-T-1", GOOD)


def test_the_status_comes_only_from_an_imported_answer(tmp_path):
    am.new(tmp_path, "AUD-T-1", "Decision A.")
    am.new(tmp_path, "AUD-T-2", "Decision B.")
    am.import_answer(tmp_path, "AUD-T-1", GOOD)
    states = dict(am.list_audits(tmp_path))
    assert states == {"AUD-T-1": am.ANSWERED, "AUD-T-2": am.PENDING}
