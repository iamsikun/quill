"""Complete regression matrix for strict contracts, plan verification, and draft verification."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from quill.cli import main
from quill.contracts import (
    ContractError,
    export_json_schemas,
    parse_brief,
    parse_independent_reading,
    parse_plan,
    parse_plan_alignment,
    parse_strict_json,
    parse_strict_yaml,
    reading_digest,
    sha256_bytes,
)
from quill.plan_check import affected_moves, check_plan
from quill.verify import build_alignment_prompt, build_blind_reader_prompt, verify_draft

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = ROOT / "evals/fixtures/school-ranking"


def _load_fixture():
    brief_bytes = (FIXTURE_DIR / "brief.json").read_bytes()
    brief_raw = json.loads(brief_bytes.decode("utf-8"))
    plan_raw = json.loads((FIXTURE_DIR / "plan.json").read_text(encoding="utf-8"))
    alt_raw = json.loads((FIXTURE_DIR / "plan_alt_combined_table.json").read_text(encoding="utf-8"))
    draft_bytes = (FIXTURE_DIR / "draft.tex").read_bytes()
    reading_raw = json.loads((FIXTURE_DIR / "reading_simulated.json").read_text(encoding="utf-8"))
    return brief_raw, plan_raw, alt_raw, draft_bytes, reading_raw, sha256_bytes(brief_bytes)


def _pinned_alignment(reading_raw: dict, alignment_raw: dict | None = None):
    """Parse the fixture alignment re-pinned to `reading_raw` (as a fresh comparison step would be)."""
    raw = copy.deepcopy(alignment_raw or json.loads((FIXTURE_DIR / "alignment_simulated.json").read_text(encoding="utf-8")))
    raw["reading_digest"] = reading_digest(parse_independent_reading(reading_raw))
    raw["draft_sha256"] = reading_raw["draft_sha256"]
    return parse_plan_alignment(raw)


def _find_move(plan_dict: dict, move_id: str) -> dict:
    for sec in plan_dict["sections"]:
        for para in sec["paragraphs"]:
            for m in para["moves"]:
                if m["id"] == move_id:
                    return m
    raise KeyError(move_id)


def _rule_ids(record) -> set[str]:
    return {f.rule_id for f in record.findings}


# --- Strict parser & contract controls ---


def test_strict_json_rejects_duplicate_keys_nonfinite_and_malformed():
    with pytest.raises(ContractError) as exc:
        parse_strict_json('{"a": 1, "a": 2}')
    assert exc.value.rule_id == "INPUT.DUPLICATE_KEY"

    with pytest.raises(ContractError) as exc:
        parse_strict_json('{"x": NaN}')
    assert exc.value.rule_id == "INPUT.NONFINITE"

    with pytest.raises(ContractError) as exc:
        parse_strict_json('{"x": Infinity}')
    assert exc.value.rule_id == "INPUT.NONFINITE"

    with pytest.raises(ContractError) as exc:
        parse_strict_json('{"unclosed": [1, 2')
    assert exc.value.rule_id == "INPUT.MALFORMED_JSON"


def test_strict_yaml_rejects_duplicates_and_prevents_bool_or_date_coercion():
    parsed = parse_strict_yaml("role: on\nid: 2026-12-15\n")
    assert parsed["role"] == "on" and isinstance(parsed["role"], str)
    assert parsed["id"] == "2026-12-15" and isinstance(parsed["id"], str)

    with pytest.raises(ContractError) as exc:
        parse_strict_yaml("a: 1\na: 2\n")
    assert exc.value.rule_id == "INPUT.DUPLICATE_KEY"


def test_strict_contracts_reject_unknown_fields_bad_version_bool_as_int_blank_objective_and_invalid_role():
    brief_raw, plan_raw, *_ = _load_fixture()

    bad_ver = copy.deepcopy(brief_raw)
    bad_ver["schema_version"] = "9.9"
    with pytest.raises(ContractError) as exc:
        parse_brief(bad_ver)
    assert exc.value.rule_id == "INPUT.UNSUPPORTED_VERSION"

    extra = copy.deepcopy(brief_raw)
    extra["unexpected_key"] = True
    with pytest.raises(ContractError) as exc:
        parse_brief(extra)
    assert exc.value.rule_id == "INPUT.UNKNOWN_FIELD"

    bool_int = copy.deepcopy(brief_raw)
    bool_int["revision"] = True
    with pytest.raises(ContractError):
        parse_brief(bool_int)

    blank_obj = copy.deepcopy(plan_raw)
    _find_move(blank_obj, "results.interpret")["objective"] = "   "
    with pytest.raises(ContractError) as exc:
        parse_plan(blank_obj)
    assert exc.value.rule_id == "INPUT.EMPTY_STRING"

    bad_role = copy.deepcopy(plan_raw)
    _find_move(bad_role, "results.interpret")["roles"] = ["magic_persuasion"]
    with pytest.raises(ContractError) as exc:
        parse_plan(bad_role)
    assert exc.value.rule_id == "INPUT.INVALID_ENUM"


# --- Core 13 prototype scenarios + additional mutations from Brief §7 ---


def test_01_preview_followed_by_later_evidence_accepted():
    brief_raw, plan_raw, *_ = _load_fixture()
    plan_raw.pop("brief_sha256", None)
    record = check_plan(parse_brief(brief_raw), parse_plan(plan_raw))
    assert record.exit_code == 0
    assert record.stage == "plan_only"
    assert record.status == "passed"
    assert "Plan-only" in record.summary["plan_only_notice"]


def test_02_applied_reader_missing_metric_distinction_flagged():
    brief_raw, plan_raw, *_ = _load_fixture()
    plan_raw.pop("brief_sha256", None)
    # Remove the theory.metric_distinction paragraph for both readers.
    plan_raw["sections"][1]["paragraphs"] = [plan_raw["sections"][1]["paragraphs"][1]]
    record = check_plan(parse_brief(brief_raw), parse_plan(plan_raw))
    assert record.exit_code == 1
    prereq = [f for f in record.findings if f.rule_id == "PLAN.PREREQ_MISSING"]
    assert any(f.location.get("reader_id") == "applied_reviewer" and f.location.get("move_id") == "theory.prop3" for f in prereq)
    # Specialist reader should NOT be flagged for metric_distinction!
    assert not any(f.location.get("reader_id") == "specialist_reviewer" for f in prereq)


def test_03_specialist_already_knows_distinction_accepted_without_redundant_setup():
    brief_raw, plan_raw, *_ = _load_fixture()
    plan_raw.pop("brief_sha256", None)
    # Keep only the specialist reader and drop the redundant metric distinction paragraph.
    brief_raw["readers"] = [r for r in brief_raw["readers"] if r["id"] == "specialist_reviewer"]
    brief_raw["outcomes"] = [o for o in brief_raw["outcomes"] if o["reader_id"] == "specialist_reviewer"]
    plan_raw["sections"][1]["paragraphs"] = [plan_raw["sections"][1]["paragraphs"][1]]
    for sec in plan_raw["sections"]:
        for p in sec["paragraphs"]:
            for m in p["moves"]:
                m["serves"] = [s for s in m.get("serves", []) if s != "reader.choose_metric"]
    record = check_plan(parse_brief(brief_raw), parse_plan(plan_raw))
    assert record.exit_code == 0, record.findings


def test_04_results_depend_on_scope_introduced_too_late_flags_first_unmet_prereq():
    brief_raw, plan_raw, *_ = _load_fixture()
    plan_raw.pop("brief_sha256", None)
    # Swap Theory and Results sections so Results runs before Theory establishes theorem.scope and resampling_regime.
    plan_raw["sections"][1], plan_raw["sections"][2] = plan_raw["sections"][2], plan_raw["sections"][1]
    record = check_plan(parse_brief(brief_raw), parse_plan(plan_raw))
    assert record.exit_code == 1
    assert "PLAN.PREREQ_MISSING" in _rule_ids(record)
    # First unmet prerequisite reported on results.evidence, without cascading duplicate errors for its outputs.
    prereq_moves = [f.location.get("move_id") for f in record.findings if f.rule_id == "PLAN.PREREQ_MISSING"]
    assert "results.evidence" in prereq_moves


def test_05_promised_comparison_deleted_identifies_unmet_promise_and_outcome():
    brief_raw, plan_raw, *_ = _load_fixture()
    plan_raw.pop("brief_sha256", None)
    # Delete the resolving move's `resolves` claim (simulating deleted promised comparison/reconciliation).
    _find_move(plan_raw, "results.interpret")["resolves"] = []
    record = check_plan(parse_brief(brief_raw), parse_plan(plan_raw))
    assert record.exit_code == 1
    unmet = [f for f in record.findings if f.rule_id == "PLAN.OBLIGATION_UNMET"]
    assert unmet
    assert any("reader.choose_metric" in f.evidence_path for f in unmet)


def test_06_result_restated_without_evidence_rejected():
    brief_raw, plan_raw, *_ = _load_fixture()
    plan_raw.pop("brief_sha256", None)
    ev = _find_move(plan_raw, "results.evidence")
    ev["supports"] = [
        {"claim_id": "claim.signed_bias_drops", "ground_type": "summary"},
        {"claim_id": "claim.mae_rises", "ground_type": "summary"},
    ]
    record = check_plan(parse_brief(brief_raw), parse_plan(plan_raw))
    assert record.exit_code == 1
    assert "PLAN.UNSUPPORTED_RESTATEMENT" in _rule_ids(record)


def test_07_circular_justification_without_independent_base_rejected():
    brief_raw, plan_raw, *_ = _load_fixture()
    plan_raw.pop("brief_sha256", None)
    # Make signed_bias_drops and mae_rises justify each other in a cycle with no source base.
    ev = _find_move(plan_raw, "results.evidence")
    ev["supports"] = [
        {"claim_id": "claim.signed_bias_drops", "ground_type": "derivation", "requires_all": ["claim.mae_rises"]},
        {"claim_id": "claim.mae_rises", "ground_type": "derivation", "requires_all": ["claim.signed_bias_drops"]},
    ]
    record = check_plan(parse_brief(brief_raw), parse_plan(plan_raw))
    assert record.exit_code == 1
    assert "PLAN.CIRCULAR_SUPPORT" in _rule_ids(record)


def test_08_valid_alternative_combined_table_accepted():
    brief_raw, _plan_raw, alt_raw, _d, _r, b_sha = _load_fixture()
    record = check_plan(parse_brief(brief_raw), parse_plan(alt_raw), brief_sha256=b_sha)
    assert record.exit_code == 0, record.findings


def test_09_missing_interpretation_flags_mandatory_outcome():
    brief_raw, plan_raw, *_ = _load_fixture()
    plan_raw.pop("brief_sha256", None)
    # Remove results.interpret paragraph altogether.
    plan_raw["sections"][2]["paragraphs"] = [plan_raw["sections"][2]["paragraphs"][0]]
    record = check_plan(parse_brief(brief_raw), parse_plan(plan_raw))
    assert record.exit_code == 1
    assert "PLAN.MANDATORY_OUTCOME_UNMET" in _rule_ids(record)
    assert "PLAN.OBLIGATION_UNMET" in _rule_ids(record)


def test_10_standalone_caption_borrowing_body_only_assumption_flagged():
    brief_raw, plan_raw, *_ = _load_fixture()
    plan_raw.pop("brief_sha256", None)
    cap = _find_move(plan_raw, "table_note.caption")
    cap["local_context"] = []  # drops local resampling_regime & metric_distinction while still requiring them
    record = check_plan(parse_brief(brief_raw), parse_plan(plan_raw))
    assert record.exit_code == 1
    assert "PLAN.STANDALONE_MISSING_CONTEXT" in _rule_ids(record)


def test_11_assumption_expires_before_use_flagged():
    brief_raw, plan_raw, *_ = _load_fixture()
    plan_raw.pop("brief_sha256", None)
    # Expire resampling_regime at the end of theory.prop3 before results.evidence uses it.
    _find_move(plan_raw, "theory.prop3")["expires"] = ["resampling_regime"]
    record = check_plan(parse_brief(brief_raw), parse_plan(plan_raw))
    assert record.exit_code == 1
    assert "PLAN.ASSUMPTION_EXPIRED" in _rule_ids(record)


def test_12_unknown_evidence_id_rejected():
    brief_raw, plan_raw, *_ = _load_fixture()
    plan_raw.pop("brief_sha256", None)
    ev = _find_move(plan_raw, "results.evidence")
    ev["supports"][0]["source_bindings"][0]["source_id"] = "src.nonexistent_table_99"
    record = check_plan(parse_brief(brief_raw), parse_plan(plan_raw))
    assert record.exit_code == 1
    assert "PLAN.UNKNOWN_SOURCE" in _rule_ids(record)


def test_13_empty_praise_retaining_valid_labels_never_certified_without_semantic_assessment():
    brief_raw, plan_raw, _alt, draft_bytes, reading_raw, b_sha = _load_fixture()
    brief = parse_brief(brief_raw)
    plan = parse_plan(plan_raw)

    # Case 13a: Semantic assessment left unassessed -> exit 2 (incomplete), NEVER 0!
    unassessed = copy.deepcopy(reading_raw)
    unassessed["spans"][5]["semantic_assessment"] = {"status": "unassessed"}
    rec_unassessed = verify_draft(
        draft_bytes, "evals/fixtures/school-ranking/draft.tex", brief, plan,
        reading=parse_independent_reading(unassessed), alignment=_pinned_alignment(unassessed), brief_sha256=b_sha,
    )
    assert rec_unassessed.exit_code == 2
    assert "VERIFY.SEMANTIC_UNASSESSED" in _rule_ids(rec_unassessed)
    assert rec_unassessed.layers["semantic_assessment"] == "unverified"

    # Case 13b: Semantic assessment flags empty generic praise -> exit 1 (hard violation)!
    empty_praise = copy.deepcopy(reading_raw)
    empty_praise["spans"][5]["semantic_assessment"] = {
        "status": "assessed",
        "substantive": False,
        "reason": "Generic wrap-up praising the method without explaining signed-bias vs MAE compatibility.",
        "provenance": "observed_text",
    }
    rec_empty = verify_draft(
        draft_bytes, "evals/fixtures/school-ranking/draft.tex", brief, plan,
        reading=parse_independent_reading(empty_praise), alignment=_pinned_alignment(empty_praise), brief_sha256=b_sha,
    )
    assert rec_empty.exit_code == 1
    assert "VERIFY.SEMANTIC_EMPTY_OR_UNSUPPORTED" in _rule_ids(rec_empty)


# --- Additional mutations & controls from Brief §7 ---


def test_swapped_signed_and_absolute_rows_fail_source_binding():
    brief_raw, plan_raw, *_ = _load_fixture()
    plan_raw.pop("brief_sha256", None)
    ev = _find_move(plan_raw, "results.evidence")
    # Swap values/direction on signed_bias binding to MAE numbers (0.21 -> 0.23 increase).
    ev["supports"][0]["source_bindings"][0]["baseline"] = 0.21
    ev["supports"][0]["source_bindings"][0]["value"] = 0.23
    ev["supports"][0]["source_bindings"][0]["direction"] = "increase"
    record = check_plan(parse_brief(brief_raw), parse_plan(plan_raw))
    assert record.exit_code == 1
    assert "PLAN.SOURCE_BINDING_MISMATCH" in _rule_ids(record)


def test_citation_moved_exclusively_into_caption_without_explicit_link_fails():
    brief_raw, plan_raw, *_ = _load_fixture()
    plan_raw.pop("brief_sha256", None)
    ev = _find_move(plan_raw, "results.evidence")
    moved_supports = ev["supports"]
    ev["supports"] = []
    ev["roles"] = ["central_argument"]  # asserts claims in body without evidence
    cap = _find_move(plan_raw, "table_note.caption")
    cap["supports"] = moved_supports  # only inside independent caption, no explicit link!
    record = check_plan(parse_brief(brief_raw), parse_plan(plan_raw))
    assert record.exit_code == 1
    assert "PLAN.CAPTION_ONLY_SUPPORT" in _rule_ids(record)


def test_second_preview_cannot_resolve_first_preview():
    brief_raw, plan_raw, *_ = _load_fixture()
    plan_raw.pop("brief_sha256", None)
    # Turn results.interpret into a second preview trying to resolve opening.apparent_conflict.
    interp = _find_move(plan_raw, "results.interpret")
    interp["roles"] = ["preview"]
    record = check_plan(parse_brief(brief_raw), parse_plan(plan_raw))
    assert record.exit_code == 1
    assert "PLAN.PREVIEW_CANNOT_RESOLVE_PREVIEW" in _rule_ids(record)


def test_missing_audience_stakes_flagged_despite_connected_graph():
    brief_raw, plan_raw, *_ = _load_fixture()
    plan_raw.pop("brief_sha256", None)
    brief_raw["readers"][0]["stakes"] = ""
    record = check_plan(parse_brief(brief_raw), parse_plan(plan_raw))
    assert record.exit_code == 1
    assert "PLAN.MISSING_AUDIENCE_STAKES" in _rule_ids(record)


def test_independent_studies_or_support_and_legitimate_recap_accepted():
    brief_raw, plan_raw, *_ = _load_fixture()
    plan_raw.pop("brief_sha256", None)
    # Add an independent second study source as an OR support rule plus a legitimate recap move.
    brief_raw["sources"].append({
        "id": "src.independent_study_b",
        "locator": "study_b:table_2",
        "quantity": "mean signed bias",
        "direction": "decrease",
        "provenance": "supplied_fact",
    })
    brief_raw["claims"][0]["allowed_sources"].append("src.independent_study_b")
    _find_move(plan_raw, "results.evidence")["supports"].append({
        "claim_id": "claim.signed_bias_drops",
        "ground_type": "source",
        "source_bindings": [{"source_id": "src.independent_study_b", "direction": "decrease"}],
    })
    plan_raw["sections"][2]["paragraphs"][1]["moves"].append({
        "id": "results.recap",
        "objective": "Briefly recap what Proposition 3 and the resampling comparison establish together.",
        "roles": ["recap", "synthesis"],
        "requires": ["compatible_changes"],
        "supports": [{"claim_id": "claim.bias_vs_mae_compatible", "ground_type": "summary"}],
        "serves": ["reader.choose_metric"],
    })
    record = check_plan(parse_brief(brief_raw), parse_plan(plan_raw))
    assert record.exit_code == 0, record.findings


def test_inaccessible_source_marks_unverified_not_missing_analysis():
    brief_raw, plan_raw, *_ = _load_fixture()
    plan_raw.pop("brief_sha256", None)
    brief_raw["sources"][0]["accessible"] = False
    record = check_plan(parse_brief(brief_raw), parse_plan(plan_raw))
    assert record.exit_code == 2
    assert record.status == "incomplete"
    assert "VERIFY.SOURCE_INACCESSIBLE" in _rule_ids(record)
    assert "PLAN.UNVERIFIED_SUPPORT" in _rule_ids(record)


def test_repeated_caveats_application_and_standalone_figure_control():
    """Control from Brief §7: independence holds in theory, doubtful in application, warning required on standalone figure."""
    draft_text = (
        "Section 3.1: Under Assumption 2 (sites are independent), the corrected estimate is consistent.\n\n"
        "Section 3.2: Under Assumption 2, the interval attains nominal coverage asymptotically.\n\n"
        "Section 4: In the cluster-randomized application, sites within a region share supply shocks, "
        "so Assumption 2 is doubtful there; we report the estimate as descriptive.\n\n"
        "Figure 3 caption: Corrected regional estimates (descriptive; sites within a region share supply shocks, "
        "making site independence doubtful).\n"
    )
    draft_bytes = draft_text.encode("utf-8")
    draft_sha = sha256_bytes(draft_bytes)
    brief = parse_brief({
        "schema_version": "1.0",
        "brief_id": "repeated-caveats-control",
        "scope": {"mode": "section_revision", "files": ["excerpts.md"]},
        "readers": [{
            "id": "applied_reader",
            "name": "Applied economist",
            "task": "Interpret regional estimates in Figure 3 and Section 4.",
            "prior_knowledge": ["asymptotic_coverage"],
            "problem": "Distinguish theoretical guarantees from descriptive cluster-randomized estimates.",
            "stakes": "Treating descriptive regional estimates as covered by theoretical independence guarantees misleads policy decisions.",
            "desired_change": "See where Assumption 2 holds in theory vs why Section 4 and Figure 3 are descriptive.",
        }],
        "outcomes": [{
            "id": "reader.interpret_application",
            "reader_id": "applied_reader",
            "description": "Reader sees theoretical guarantee under Assumption 2 and descriptive caveat in application and Figure 3.",
            "mandatory": True,
            "required_claims": ["claim.application_descriptive"],
        }],
        "sources": [{"id": "src.app_design", "locator": "sec4:cluster_design", "provenance": "supplied_fact"}],
        "claims": [{
            "id": "claim.application_descriptive",
            "priority": "main",
            "statement": "Regional application estimates are descriptive because shared supply shocks make Assumption 2 doubtful.",
            "allowed_sources": ["src.app_design"],
        }],
    })
    plan = parse_plan({
        "schema_version": "1.0",
        "plan_id": "repeated-caveats-plan",
        "brief_id": "repeated-caveats-control",
        "sections": [
            {
                "id": "sec4",
                "title": "Application",
                "kind": "results",
                "objective": "Report regional estimates as descriptive.",
                "paragraphs": [{
                    "id": "sec4.p1",
                    "objective": "State regional shock caveat and descriptive status.",
                    "moves": [{
                        "id": "sec4.app",
                        "objective": "Report application estimates with regional supply-shock caveat.",
                        "roles": ["motivation", "evidence", "qualification"],
                        "claims": ["claim.application_descriptive"],
                        "supports": [{"claim_id": "claim.application_descriptive", "source_bindings": [{"source_id": "src.app_design"}]}],
                        "qualifies": [{
                            "claim_id": "claim.application_descriptive",
                            "qualification": "shared regional supply shocks make independence doubtful; descriptive estimate",
                            "setting": "cluster-randomized application",
                            "entry_points": ["fig3_caption"],
                        }],
                        "serves": ["reader.interpret_application"],
                    }],
                }],
            },
            {
                "id": "fig3_caption",
                "title": "Figure 3",
                "kind": "display",
                "objective": "Standalone figure caption with application-specific warning.",
                "independent_entry": True,
                "paragraphs": [{
                    "id": "fig3.p1",
                    "objective": "Keep application-specific warning visible to skimming readers.",
                    "moves": [{
                        "id": "fig3.cap",
                        "objective": "State descriptive status and regional shock doubt.",
                        "roles": ["caption", "qualification"],
                        "local_context": ["cluster_randomized_application"],
                        "qualifies": [{
                            "claim_id": "claim.application_descriptive",
                            "qualification": "shared regional supply shocks make independence doubtful; descriptive estimate",
                            "setting": "cluster-randomized application",
                            "entry_points": ["fig3_caption"],
                        }],
                        "serves": ["reader.interpret_application"],
                    }],
                }],
            },
        ],
    })
    # Dropping the qualification from fig3_caption in the plan MUST fail!
    bad_plan_dict = plan.to_dict()
    bad_plan_dict["sections"][1]["paragraphs"][0]["moves"][0]["qualifies"] = []
    # Normalize to raw JSON dict structure cleanly
    bad_plan_res = check_plan(brief, parse_plan(json.loads(json.dumps(bad_plan_dict))))
    assert bad_plan_res.exit_code == 1
    assert "PLAN.QUALIFICATION_MISSING_AT_ENTRY_POINT" in _rule_ids(bad_plan_res)

    # Good plan passes, and standalone figure reading WITH warning passes while reading WITHOUT warning fails!
    assert check_plan(brief, plan).exit_code == 0
    cap_line = "Figure 3 caption: Corrected regional estimates (descriptive; sites within a region share supply shocks, making site independence doubtful)."
    s_idx = draft_bytes.index(cap_line.encode("utf-8"))
    e_idx = s_idx + len(cap_line.encode("utf-8"))
    reading_fig_missing_raw = {
        "schema_version": "1.0",
        "draft_path": "excerpts.md",
        "draft_sha256": draft_sha,
        "reader_id": "applied_reader",
        "entry_point": "fig3_caption",
        "origin": {"kind": "simulated_fixture", "blind": True, "withheld_plan": True, "producer": "test", "recorded_at": "2026-12-15T00:00:00Z"},
        "reconstructed_stakes": "Avoid mistaking descriptive estimates for independent guarantees.",
        "reconstructed_main_claims": ["Regional estimates are shown."],
        "spans": [{
            "span_id": "f1",
            "file": "excerpts.md",
            "start_byte": s_idx,
            "end_byte": e_idx,
            "quote": cap_line,
            "roles": ["caption"],
            "summary": "Caption without warning.",
            "qualifications": [],
            "semantic_assessment": {"status": "assessed", "substantive": True, "reason": "ok"},
        }],
    }
    fig_alignment = {
        "schema_version": "1.0",
        "draft_sha256": draft_sha,
        "reading_digest": "",
        "brief_id": "repeated-caveats-control",
        "plan_id": "repeated-caveats-plan",
        "origin": {"kind": "simulated_fixture", "producer": "test", "recorded_at": "2026-12-15T00:00:00Z"},
        "moves": [{"move_id": "fig3.cap", "span_ids": ["f1"], "confidence": "aligned"}],
    }
    rec_missing_warn = verify_draft(
        draft_bytes, "excerpts.md", brief, plan,
        reading=parse_independent_reading(reading_fig_missing_raw),
        alignment=_pinned_alignment(reading_fig_missing_raw, fig_alignment),
    )
    assert rec_missing_warn.exit_code == 1
    assert "VERIFY.QUALIFICATION_MISSING_IN_STANDALONE_DRAFT" in _rule_ids(rec_missing_warn)

    # The same caption, read blind with its warning observed and aligned to the planned qualification, passes.
    reading_fig_ok_raw = copy.deepcopy(reading_fig_missing_raw)
    reading_fig_ok_raw["spans"][0]["qualifications"] = [{
        "text": "sites within a region share supply shocks, making site independence doubtful; descriptive",
        "applies_to": "corrected regional estimates",
    }]
    ok_alignment = copy.deepcopy(fig_alignment)
    ok_alignment["qualifications"] = [{
        "claim_id": "claim.application_descriptive",
        "qualification": "shared regional supply shocks make independence doubtful; descriptive estimate",
        "confidence": "aligned",
        "observed": [{"span_id": "f1", "index": 0}],
    }]
    rec_warn_ok = verify_draft(
        draft_bytes, "excerpts.md", brief, plan,
        reading=parse_independent_reading(reading_fig_ok_raw),
        alignment=_pinned_alignment(reading_fig_ok_raw, ok_alignment),
    )
    assert rec_warn_ok.exit_code == 0, [f.rule_id for f in rec_warn_ok.findings]


def test_ai_no_change_reordered_numbers_partial_paragraph_scope_and_quote_inference_mismatch():
    """Catches swapped 61%/67%, edits to another line of the same paragraph, and true quote attached to wrong inference."""
    orig = (
        "We randomized 1,204 households to receive either a text reminder or no reminder before each bill was due.\n"
        "Reminders raised on-time payment from 61% to 67%.\n"
        "We do not observe whether households paid late bills from other accounts, so the reminders may have shifted rather than reduced arrears.\n"
    )
    swapped = orig.replace("61% to 67%", "67% to 61%")
    brief_raw, plan_raw, _alt, _draft_bytes, _reading_raw, _bsha = _load_fixture()
    brief_raw["scope"] = {
        "mode": "copyedit",
        "files": ["para.md"],
        "authorized_spans": [{"file": "para.md", "start_line": 1, "end_line": 1}],
    }
    brief_raw["requirements"]["require_independent_reading"] = False
    plan_raw.pop("brief_sha256", None)
    brief = parse_brief(brief_raw)
    plan = parse_plan(plan_raw)

    # Swapping 61% and 67% on line 2 (same paragraph, different line from authorized line 1!) catches BOTH errors!
    rec = verify_draft(
        swapped.encode("utf-8"), "para.md", brief, plan,
        against_bytes=orig.encode("utf-8"), fmt="markdown",
    )
    assert rec.exit_code == 1
    assert "VERIFY.NUMBERS_REORDERED" in _rule_ids(rec)
    assert "VERIFY.OUTSIDE_AUTHORIZED_LINES" in _rule_ids(rec)

    # Unchanged effective prose passes cleanly!
    rec_ok = verify_draft(
        orig.encode("utf-8"), "para.md", brief, plan,
        against_bytes=orig.encode("utf-8"), fmt="markdown",
    )
    assert rec_ok.exit_code == 0

    # True quote attached to wrong inference caught!
    brief_raw2, plan_raw2, _alt2, draft_bytes2, reading_raw2, b_sha2 = _load_fixture()
    bad_inf = copy.deepcopy(reading_raw2)
    bad_inf["spans"][4]["claims"][0]["inference_matches_quote"] = False
    rec_inf = verify_draft(
        draft_bytes2, "evals/fixtures/school-ranking/draft.tex",
        parse_brief(brief_raw2), parse_plan(plan_raw2),
        reading=parse_independent_reading(bad_inf), alignment=_pinned_alignment(bad_inf), brief_sha256=b_sha2,
    )
    assert rec_inf.exit_code == 1
    assert "VERIFY.QUOTE_INFERENCE_MISMATCH" in _rule_ids(rec_inf)


def test_missing_reading_returns_exit_2_and_unparseable_format_marks_unavailable():
    brief_raw, plan_raw, _alt, draft_bytes, _reading, b_sha = _load_fixture()
    brief = parse_brief(brief_raw)
    plan = parse_plan(plan_raw)

    # Missing independent reading -> exit 2 (never silently downgraded to 0!).
    rec_missing = verify_draft(
        draft_bytes, "evals/fixtures/school-ranking/draft.tex", brief, plan, reading=None, brief_sha256=b_sha
    )
    assert rec_missing.exit_code == 2
    assert rec_missing.status == "incomplete"
    assert "VERIFY.MISSING_INDEPENDENT_READING" in _rule_ids(rec_missing)

    # Unbalanced LaTeX environment marks format_parse unverified and prose_candidates unavailable.
    broken_tex = draft_bytes + b"\n\\begin{theorem}\nUnclosed environment.\n"
    rec_broken = verify_draft(
        broken_tex, "evals/fixtures/school-ranking/draft.tex", brief, plan, reading=None, brief_sha256=b_sha
    )
    assert rec_broken.exit_code == 2
    assert rec_broken.layers["format_parse"] == "unverified"
    assert any(u["check"] == "prose_candidates" for u in rec_broken.checks_unavailable)


def test_reverse_dependency_invalidation_and_blind_reader_prompt_hygiene():
    brief_raw, plan_raw, _alt, draft_bytes, _reading, _bsha = _load_fixture()
    brief = parse_brief(brief_raw)
    plan = parse_plan(plan_raw)

    local_dep = affected_moves(plan, ["results.evidence"])
    assert not local_dep["global_invalidation"]
    assert "results.evidence" in local_dep["affected_moves"]
    assert "results.interpret" in local_dep["affected_moves"]
    assert "opening.stakes" not in local_dep["affected_moves"]

    global_dep = affected_moves(plan, [], brief_changed=True)
    assert global_dep["global_invalidation"]
    assert "opening.stakes" in global_dep["affected_moves"]

    # Blind reader prompt must withhold plan IDs, move IDs, and transfer question answers.
    prompt = build_blind_reader_prompt(
        draft_bytes.decode("utf-8"),
        "evals/fixtures/school-ranking/draft.tex",
        sha256_bytes(draft_bytes),
        brief,
        reader_id="applied_reviewer",
        entry_point="opening_only",
    )
    assert "school-ranking-canonical-v1" not in prompt
    assert "results.interpret" not in prompt
    assert "claim." not in prompt and "src." not in prompt
    assert "-3" not in prompt
    assert "Applied policy reviewer" in prompt

    # The comparison prompt runs after the reading: it carries the plan IDs and pins the reading digest.
    reading = parse_independent_reading(json.loads((FIXTURE_DIR / "reading_simulated.json").read_text(encoding="utf-8")))
    align_prompt = build_alignment_prompt(draft_bytes.decode("utf-8"), sha256_bytes(draft_bytes), brief, plan, reading)
    assert reading_digest(reading) in align_prompt
    assert "results.interpret" in align_prompt and "claim.bias_vs_mae_compatible" in align_prompt


def test_cli_plan_verify_schema_and_stdin(monkeypatch, capsys):
    def run_cli(*args, code=0, stdin_bytes: bytes | None = None):
        if stdin_bytes is not None:
            import io
            class _FakeStdin:
                buffer = io.BytesIO(stdin_bytes)
            monkeypatch.setattr("sys.stdin", _FakeStdin())
        with pytest.raises(SystemExit) as stopped:
            main(list(args))
        out = capsys.readouterr()
        assert stopped.value.code == code, out
        return out.out

    schema_out = json.loads(run_cli("plan", "schema", "--kind", "all"))
    assert set(schema_out) == {"brief", "plan", "reading", "alignment", "verification"}
    assert export_json_schemas()["brief"]["properties"]["schema_version"]["const"] == "1.0"

    # Pipe plan.json via stdin (`--plan -`).
    plan_bytes = (FIXTURE_DIR / "plan.json").read_bytes()
    out = json.loads(
        run_cli("plan", "check", "--brief", str(FIXTURE_DIR / "brief.json"), "--plan", "-", "--json", stdin_bytes=plan_bytes)
    )
    assert out["status"] == "passed" and out["stage"] == "plan_only"

    # Invalid JSON via stdin exits 2.
    bad_out = json.loads(
        run_cli("plan", "check", "--brief", str(FIXTURE_DIR / "brief.json"), "--plan", "-", "--json", code=2, stdin_bytes=b'{"a":1,"a":2}')
    )
    assert bad_out["rule_id"] == "INPUT.DUPLICATE_KEY"
