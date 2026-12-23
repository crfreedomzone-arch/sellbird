"""Consent evidence check: enabled, pending and excluded. Fictional contacts only."""

import csv

from sellbird import consent_check as cc

HEADER = "phone,first_name,plan,origin,consent_words,consent_date,evidence,do_not_contact\n"


def _write(tmp_path, body):
    src = tmp_path / "contacts.csv"
    src.write_text(HEADER + body, encoding="utf-8")
    return src


def _names(path):
    with open(path, encoding="utf-8") as f:
        return [r["first_name"] for r in csv.DictReader(f)]


def test_complete_individual_evidence_is_enabled(tmp_path):
    src = _write(tmp_path, "+13035550101,Ana,ACA,web_form,yes I want texts,2026-12-01,form-001,\n")
    counts = cc.check_file(src, tmp_path / "out")
    assert counts == {"enabled": 1, "pending": 0, "excluded": 0}
    assert _names(tmp_path / "out" / "enabled.csv") == ["Ana"]


def test_clinic_authorisation_is_not_individual_consent(tmp_path):
    src = _write(tmp_path, "+13035550102,Bruno,ACA,clinic,yes,2026-12-01,clinic-letter,\n")
    cc_result = cc.classify(cc_rows(src))
    assert cc_result["enabled"] == []
    assert "not individual consent" in cc_result["pending"][0]["reason"]


def test_medicare_is_excluded(tmp_path):
    src = _write(tmp_path, "+13035550103,Carla,Medicare Advantage,web_form,yes,2026-12-01,form-002,\n")
    result = cc.classify(cc_rows(src))
    assert result["excluded"][0]["reason"] == "Medicare plan is excluded"


def test_do_not_contact_and_invalid_phone_are_excluded(tmp_path):
    src = _write(tmp_path, "+13035550104,Dani,ACA,web_form,yes,2026-12-01,form-003,yes\n"
                           "not-a-phone,Eva,ACA,web_form,yes,2026-12-01,form-004,\n")
    result = cc.classify(cc_rows(src))
    reasons = {r["first_name"]: r["reason"] for r in result["excluded"]}
    assert reasons == {"Dani": "do-not-contact flag", "Eva": "invalid phone"}


def test_an_opt_out_wording_is_excluded(tmp_path):
    src = _write(tmp_path, "+13035550105,Fede,ACA,web_form,STOP por favor,2026-12-01,form-005,\n")
    assert cc.classify(cc_rows(src))["excluded"][0]["reason"] == "consent wording is an opt-out"


def test_missing_evidence_or_a_bad_date_is_pending(tmp_path):
    src = _write(tmp_path, "+13035550106,Gabi,ACA,web_form,yes,,form-006,\n"
                           "+13035550107,Hugo,ACA,web_form,yes,2026/12/01,form-007,\n"
                           "+13035550108,Inés,ACA,web_form,yes,2027-06-01,form-008,\n")
    reasons = [r["reason"] for r in cc.classify(cc_rows(src))["pending"]]
    assert reasons == ["missing: consent_date", "consent date is not YYYY-MM-DD",
                       "consent date is in the future"]


def test_a_repeated_phone_is_pending_on_both_rows(tmp_path):
    src = _write(tmp_path, "+13035550109,Jota,ACA,web_form,yes,2026-12-01,form-009,\n"
                           "+13035550109,Kiko,ACA,web_form,yes,2026-12-01,form-010,\n")
    result = cc.classify(cc_rows(src))
    assert result["enabled"] == []
    assert [r["reason"] for r in result["pending"]] == ["phone appears more than once"] * 2


def test_a_file_without_the_required_columns_is_refused(tmp_path):
    src = tmp_path / "bad.csv"
    src.write_text("phone,first_name\n+13035550110,Lupe\n", encoding="utf-8")
    try:
        cc.check_file(src, tmp_path / "out")
    except ValueError as e:
        assert "missing columns" in str(e)
    else:
        raise AssertionError("expected refusal")


def cc_rows(src):
    with open(src, encoding="utf-8-sig", newline="") as f:
        return [{k: (v or "") for k, v in r.items()} for r in csv.DictReader(f)]
