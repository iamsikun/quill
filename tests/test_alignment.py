"""The blind reading and the plan alignment are separate contracts checked in separate steps."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from quill.cli import main
from quill.contracts import (
    ContractError,
    parse_brief,
    parse_independent_reading,
    parse_plan,
    parse_plan_alignment,
    reading_digest,
    sha256_bytes,
)
from quill.verify import verify_draft

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = ROOT / "evals/fixtures/school-ranking"
DRAFT = "evals/fixtures/school-ranking/draft.tex"


def _fixture():
    brief_bytes = (FIXTURE_DIR / "brief.json").read_bytes()
    return (
        parse_brief(json.loads(brief_bytes)),
        sha256_bytes(brief_bytes),
        parse_plan(json.loads((FIXTURE_DIR / "plan.json").read_text(encoding="utf-8"))),
        (FIXTURE_DIR / "draft.tex").read_bytes(),
        json.loads((FIXTURE_DIR / "reading_simulated.json").read_text(encoding="utf-8")),
        json.loads((FIXTURE_DIR / "alignment_simulated.json").read_text(encoding="utf-8")),
    )


def _verify(reading_raw, alignment_raw, *, draft_bytes=None, pin=True):
    brief, b_sha, plan, fixture_draft, _r, _a = _fixture()
    reading = parse_independent_reading(reading_raw)
    alignment = None
    if alignment_raw is not None:
        alignment_raw = copy.deepcopy(alignment_raw)
        if pin:
            alignment_raw["reading_digest"] = reading_digest(reading)
            alignment_raw["draft_sha256"] = reading_raw["draft_sha256"]
        alignment = parse_plan_alignment(alignment_raw)
    return verify_draft(
        draft_bytes or fixture_draft, DRAFT, brief, plan,
        reading=reading, alignment=alignment, brief_sha256=b_sha,
    )


def _rules(record, severity: str | None = None) -> set[str]:
    return {f.rule_id for f in record.findings if severity is None or f.severity == severity}


def test_fixture_reading_and_alignment_verify_cleanly():
    *_x, reading_raw, alignment_raw = _fixture()
    record = _verify(reading_raw, alignment_raw)
    assert record.exit_code == 0, [(f.rule_id, f.failed_condition) for f in record.findings if f.severity != "advisory"]
    assert record.layers["independent_reading"] == "passed"
    assert record.layers["alignment"] == "passed"
    assert record.inputs["alignment_origin"] == "simulated_fixture"
    assert not _rules(record, "warning")


def test_blind_reading_rejects_plan_side_fields():
    *_x, reading_raw, _a = _fixture()
    with_claim_id = copy.deepcopy(reading_raw)
    with_claim_id["spans"][4]["claims"][0]["claim_id"] = "claim.signed_bias_drops"
    with_bindings = copy.deepcopy(reading_raw)
    with_bindings["spans"][4]["evidence_bindings"] = [{"source_id": "src.resample_signed_bias"}]
    with_alignments = copy.deepcopy(reading_raw)
    with_alignments["alignments"] = [{"span_id": "s1", "target_id": "opening.stakes"}]
    for bad in (with_claim_id, with_bindings, with_alignments):
        with pytest.raises(ContractError) as exc:
            parse_independent_reading(bad)
        assert exc.value.rule_id == "INPUT.UNKNOWN_FIELD"


def test_alignment_parser_rejects_confident_mappings_without_observations_and_duplicates():
    *_x, alignment_raw = _fixture()
    empty_claim = copy.deepcopy(alignment_raw)
    empty_claim["claims"][0]["observed"] = []
    empty_evidence = copy.deepcopy(alignment_raw)
    del empty_evidence["evidence"][0]["source_id"]
    duplicate = copy.deepcopy(alignment_raw)
    duplicate["claims"].append(copy.deepcopy(duplicate["claims"][0]))
    for bad, rule in ((empty_claim, "INPUT.EMPTY_ALIGNMENT"), (empty_evidence, "INPUT.EMPTY_ALIGNMENT"),
                      (duplicate, "INPUT.DUPLICATE_ID")):
        with pytest.raises(ContractError) as exc:
            parse_plan_alignment(bad)
        assert exc.value.rule_id == rule


def test_missing_alignment_leaves_reading_checked_but_verification_incomplete():
    *_x, reading_raw, _a = _fixture()
    record = _verify(reading_raw, None)
    assert record.exit_code == 2
    assert "VERIFY.MISSING_ALIGNMENT" in _rules(record)
    assert record.layers["independent_reading"] == "passed"
    assert record.layers["alignment"] == "unverified"


def test_alignment_is_pinned_to_the_exact_reading_and_draft():
    *_x, reading_raw, alignment_raw = _fixture()
    changed = copy.deepcopy(reading_raw)
    changed["reconstructed_objections"].append("Is one top-ranked school enough to judge the method?")
    record = _verify(changed, alignment_raw, pin=False)
    assert record.exit_code == 1
    assert "VERIFY.ALIGNMENT_STALE_READING" in _rules(record, "error")

    other_plan = copy.deepcopy(alignment_raw)
    other_plan["plan_id"] = "another-plan"
    assert "VERIFY.ALIGNMENT_WRONG_PLAN" in _rules(_verify(reading_raw, other_plan), "error")


def test_swapped_rows_in_the_draft_fail_against_sources_using_the_readers_numbers():
    # Swap the two results in the body; the reader quotes the swapped sentence.
    *_x, draft_bytes, reading_raw, alignment_raw = _fixture()
    a, b = b"from 0.18 to 0.03", b"from 0.21 to 0.23"
    first = draft_bytes.index(a)
    second = draft_bytes.index(b, first)
    swapped = draft_bytes[:first] + b + draft_bytes[first + len(a):second] + a + draft_bytes[second + len(b):]
    reading = copy.deepcopy(reading_raw)
    reading["draft_sha256"] = sha256_bytes(swapped)
    span = reading["spans"][4]
    span["quote"] = span["quote"].replace("0.18 to 0.03", "@").replace("0.21 to 0.23", "0.18 to 0.03").replace("@", "0.21 to 0.23")
    assert span["quote"].encode("utf-8") in swapped
    # A blind reader reports what the swapped text says; the comparer still maps by quantity name.
    span["evidence"][0].update(baseline=0.21, value=0.23, direction="increase")
    span["evidence"][1].update(baseline=0.18, value=0.03, direction="decrease")
    record = _verify(reading, alignment_raw, draft_bytes=swapped)
    assert record.exit_code == 1
    mismatches = [f for f in record.findings if f.rule_id == "PLAN.SOURCE_BINDING_MISMATCH"]
    assert {f.location["span_id"] for f in mismatches} == {"s5"}
    assert all(f.stage == "evidence" for f in mismatches)


def test_every_observed_quantity_must_be_bound_to_a_source():
    *_x, reading_raw, alignment_raw = _fixture()
    unaligned = copy.deepcopy(alignment_raw)
    unaligned["evidence"] = [e for e in unaligned["evidence"] if e["span_id"] != "s7"]
    record = _verify(reading_raw, unaligned)
    assert record.exit_code == 2
    assert "VERIFY.EVIDENCE_UNALIGNED" in _rules(record, "unverified")

    unsourced = copy.deepcopy(alignment_raw)
    unsourced["evidence"][2] = {"span_id": "s7", "index": 0, "confidence": "unmapped"}
    record = _verify(reading_raw, unsourced)
    assert record.exit_code == 1
    assert "VERIFY.EVIDENCE_WITHOUT_SOURCE" in _rules(record, "error")


def test_dangling_references_cannot_credit_unobserved_text():
    *_x, reading_raw, alignment_raw = _fixture()
    dangling = copy.deepcopy(alignment_raw)
    dangling["claims"][3]["observed"] = [{"span_id": "s6", "index": 4}]
    dangling["claims"][3]["main_claim_indices"] = []
    record = _verify(reading_raw, dangling)
    assert record.exit_code == 1
    assert {"VERIFY.ALIGNMENT_DANGLING_REF", "VERIFY.MAIN_CLAIM_MISSING_IN_DRAFT"} <= _rules(record, "error")


def test_main_claim_survival_uncertainty_and_prominence():
    *_x, reading_raw, alignment_raw = _fixture()
    missing = copy.deepcopy(alignment_raw)
    missing["claims"] = [c for c in missing["claims"] if c["claim_id"] != "claim.bias_vs_mae_compatible"]
    record = _verify(reading_raw, missing)
    assert record.exit_code == 1
    assert "VERIFY.MAIN_CLAIM_MISSING_IN_DRAFT" in _rules(record, "error")

    uncertain = copy.deepcopy(alignment_raw)
    uncertain["claims"][3] = {"claim_id": "claim.bias_vs_mae_compatible", "confidence": "uncertain"}
    record = _verify(reading_raw, uncertain)
    assert record.exit_code == 2
    assert "VERIFY.ESSENTIAL_ALIGNMENT_UNCERTAIN" in _rules(record, "unverified")

    # Present in the text but not what the reader took away as the main point: a warning, not a failure.
    buried = copy.deepcopy(alignment_raw)
    buried["claims"][3]["main_claim_indices"] = []
    record = _verify(reading_raw, buried)
    assert record.exit_code == 0
    assert {"VERIFY.MAIN_CLAIM_NOT_RECOVERED_AS_MAIN", "VERIFY.READER_MAIN_CLAIM_UNPLANNED"} <= _rules(record, "warning")


def test_planned_qualifications_must_be_observed_and_named_verbatim():
    *_x, reading_raw, alignment_raw = _fixture()
    dropped = copy.deepcopy(alignment_raw)
    dropped["qualifications"] = dropped["qualifications"][:1]
    record = _verify(reading_raw, dropped)
    assert record.exit_code == 1
    assert "VERIFY.QUALIFICATION_DROPPED_IN_DRAFT" in _rules(record, "error")

    paraphrased = copy.deepcopy(alignment_raw)
    paraphrased["qualifications"][1]["qualification"] = "no decomposition of variance"
    record = _verify(reading_raw, paraphrased)
    assert record.exit_code == 1
    assert {"VERIFY.ALIGNMENT_UNKNOWN_TARGET", "VERIFY.QUALIFICATION_DROPPED_IN_DRAFT"} <= _rules(record, "error")


def test_unrealized_moves_and_unplanned_claims_are_reported_without_blocking():
    *_x, reading_raw, alignment_raw = _fixture()
    alignment = copy.deepcopy(alignment_raw)
    alignment["moves"] = [m for m in alignment["moves"] if m["move_id"] != "theory.metric_distinction"]
    alignment["claims"] = [c for c in alignment["claims"] if c["claim_id"] != "claim.prop3_scope"]
    record = _verify(reading_raw, alignment)
    assert record.exit_code == 0
    assert "VERIFY.PLANNED_MOVE_NOT_REALIZED" in _rules(record, "warning")
    assert "VERIFY.UNPLANNED_OBSERVED_CLAIM" in _rules(record, "advisory")


def test_identifier_check_ignores_ordinary_words():
    *_x, reading_raw, alignment_raw = _fixture()
    plain = copy.deepcopy(reading_raw)
    plain["spans"][4]["summary"] = "Reports the results and the theory behind them for the opening question."
    assert "VERIFY.READING_CONTAINS_PLAN_IDS" not in _rules(_verify(plain, alignment_raw))


def test_cli_align_prompt_and_verify_with_alignment(capsys):
    args = ["--brief", str(FIXTURE_DIR / "brief.json"), "--plan", str(FIXTURE_DIR / "plan.json")]
    with pytest.raises(SystemExit) as stopped:
        main(["align", "prompt", DRAFT, *args, "--observed", str(FIXTURE_DIR / "reading_simulated.json")])
    assert stopped.value.code == 0
    prompt = capsys.readouterr().out
    alignment = json.loads((FIXTURE_DIR / "alignment_simulated.json").read_text(encoding="utf-8"))
    assert alignment["reading_digest"] in prompt
    assert "claim.bias_vs_mae_compatible" in prompt

    with pytest.raises(SystemExit) as stopped:
        main(["verify", DRAFT, *args, "--observed", str(FIXTURE_DIR / "reading_simulated.json"),
              "--alignment", str(FIXTURE_DIR / "alignment_simulated.json"), "--json"])
    out = json.loads(capsys.readouterr().out)
    assert stopped.value.code == 0
    assert out["inputs"]["alignment_origin"] == "simulated_fixture"

    with pytest.raises(SystemExit) as stopped:
        main(["verify", DRAFT, *args, "--observed", str(FIXTURE_DIR / "reading_simulated.json"), "--json"])
    assert stopped.value.code == 2
    assert any(f["rule_id"] == "VERIFY.MISSING_ALIGNMENT" for f in json.loads(capsys.readouterr().out)["findings"])
