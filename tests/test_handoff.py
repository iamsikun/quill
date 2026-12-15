"""Controlled handoff enforcement boundary, cache fingerprinting, and author exceptions."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from quill.cli import main
from quill.contracts import (
    ApprovedException,
    parse_brief,
    parse_independent_reading,
    parse_plan,
    parse_plan_alignment,
    reading_digest,
    sha256_bytes,
)
from quill.handoff import VerificationCache, controlled_handoff
from quill.review import ReviewStore
from quill.verify import alignment_prompt_for, reading_prompt_for, verify_draft

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = ROOT / "evals/fixtures/school-ranking"


def _receipt(prompt: str, tool: str) -> dict:
    """The receipt `quill reader run` / `quill align run` would record for this exact prompt."""
    return {"tool": tool, "quill_version": "test", "host": "claude", "host_version": "test",
            "prompt_sha256": sha256_bytes(prompt.encode("utf-8")), "response_sha256": "0" * 64}


def _fixture_inputs():
    return (parse_brief(json.loads((FIXTURE_DIR / "brief.json").read_bytes())),
            parse_plan(json.loads((FIXTURE_DIR / "plan.json").read_bytes())),
            (FIXTURE_DIR / "draft.tex").read_bytes())


def _model_reading(reading):
    """`reading` as if `quill reader run` had produced it: a model origin with a matching receipt."""
    brief, _plan, draft_bytes = _fixture_inputs()
    raw = reading.to_dict()
    raw["origin"]["kind"] = "independent_model"
    raw["origin"]["run"] = _receipt(reading_prompt_for(draft_bytes, brief, reading), "quill reader run")
    return parse_independent_reading(raw)


def _align(reading, *, kind: str | None = None):
    """The fixture alignment, pinned to `reading` as a fresh comparison step would pin it.

    A `comparison_model` alignment gets the receipt `quill align run` would record.
    """
    raw = json.loads((FIXTURE_DIR / "alignment_simulated.json").read_text(encoding="utf-8"))
    raw["reading_digest"] = reading_digest(reading)
    raw["draft_sha256"] = reading.draft_sha256
    if kind is not None:
        raw["origin"]["kind"] = kind
    if kind == "comparison_model":
        brief, plan, draft_bytes = _fixture_inputs()
        raw["origin"]["run"] = _receipt(alignment_prompt_for(draft_bytes, brief, plan, reading), "quill align run")
    return parse_plan_alignment(raw)


def _load_all():
    brief_bytes = (FIXTURE_DIR / "brief.json").read_bytes()
    plan_bytes = (FIXTURE_DIR / "plan.json").read_bytes()
    draft_bytes = (FIXTURE_DIR / "draft.tex").read_bytes()
    reading_bytes = (FIXTURE_DIR / "reading_simulated.json").read_bytes()
    return (
        parse_brief(json.loads(brief_bytes)),
        sha256_bytes(brief_bytes),
        parse_plan(json.loads(plan_bytes)),
        sha256_bytes(plan_bytes),
        draft_bytes,
        parse_independent_reading(json.loads(reading_bytes)),
        sha256_bytes(reading_bytes),
    )


def test_handoff_accepts_verified_real_reading_and_rejects_simulated_without_opt_in():
    brief, b_sha, plan, p_sha, draft_bytes, sim_reading, r_sha = _load_all()

    # Simulated fixture rejected by default in production handoff (exit 2 incomplete).
    res_default = controlled_handoff(
        draft_bytes=draft_bytes,
        draft_name="evals/fixtures/school-ranking/draft.tex",
        locked_brief=brief,
        locked_brief_sha256=b_sha,
        plan=plan,
        plan_sha256=p_sha,
        reading=sim_reading,
        alignment=_align(sim_reading),
        reading_sha256=r_sha,
        allow_simulated_reading=False,
    )
    assert res_default.exit_code == 2
    assert any(f.rule_id == "HANDOFF.SIMULATED_READING_REJECTED" for f in res_default.findings)
    assert any(f.rule_id == "HANDOFF.SIMULATED_ALIGNMENT_REJECTED" for f in res_default.findings)

    # Explicit offline opt-in accepts simulated fixture.
    res_sim_ok = controlled_handoff(
        draft_bytes=draft_bytes,
        draft_name="evals/fixtures/school-ranking/draft.tex",
        locked_brief=brief,
        locked_brief_sha256=b_sha,
        plan=plan,
        plan_sha256=p_sha,
        reading=sim_reading,
        alignment=_align(sim_reading),
        reading_sha256=r_sha,
        allow_simulated_reading=True,
    )
    assert res_sim_ok.exit_code == 0
    assert res_sim_ok.summary["handoff_accepted"] is True

    # A model reading produced by `quill reader run` passes without --allow-simulated.
    real_reading = _model_reading(sim_reading)
    res_real = controlled_handoff(
        draft_bytes=draft_bytes,
        draft_name="evals/fixtures/school-ranking/draft.tex",
        locked_brief=brief,
        locked_brief_sha256=b_sha,
        plan=plan,
        plan_sha256=p_sha,
        reading=real_reading,
        alignment=_align(real_reading, kind="comparison_model"),
        allow_simulated_reading=False,
    )
    assert res_real.exit_code == 0
    assert res_real.summary["handoff_accepted"] is True


def test_handoff_rejects_edited_draft_weakened_brief_manual_attestation_and_self_check(tmp_path):
    brief, b_sha, plan, p_sha, draft_bytes, sim_reading, r_sha = _load_all()
    cert = verify_draft(
        draft_bytes,
        "evals/fixtures/school-ranking/draft.tex",
        brief,
        plan,
        reading=sim_reading,
        alignment=_align(sim_reading),
        brief_sha256=b_sha,
        plan_sha256=p_sha,
        reading_sha256=r_sha,
    ).to_dict()

    # 1. Editing the draft after verification fails handoff (and preserves draft access).
    edited_bytes = draft_bytes + b"\n% post-verify sneak edit\n"
    res_edited = controlled_handoff(
        draft_bytes=edited_bytes,
        draft_name="evals/fixtures/school-ranking/draft.tex",
        locked_brief=brief,
        locked_brief_sha256=b_sha,
        plan=plan,
        plan_sha256=p_sha,
        reading=sim_reading,
        alignment=_align(sim_reading),
        supplied_record=cert,
        allow_simulated_reading=True,
    )
    assert res_edited.exit_code == 1
    rules = {f.rule_id for f in res_edited.findings}
    assert "HANDOFF.DRAFT_EDITED_AFTER_VERIFY" in rules
    assert "VERIFY.READING_STALE_DIGEST" in rules
    assert res_edited.summary["user_draft_preserved"] is True

    # 2. Weakening the brief fails handoff.
    weakened = copy.deepcopy(brief.to_dict())
    weakened["outcomes"][0]["mandatory"] = False
    weak_sha = sha256_bytes(json.dumps(weakened).encode("utf-8"))
    res_weak = controlled_handoff(
        draft_bytes=draft_bytes,
        draft_name="evals/fixtures/school-ranking/draft.tex",
        locked_brief=brief,
        locked_brief_sha256=b_sha,
        plan=plan,
        plan_sha256=p_sha,
        reading=sim_reading,
        alignment=_align(sim_reading),
        candidate_brief_sha256=weak_sha,
        allow_simulated_reading=True,
    )
    assert res_weak.exit_code == 1
    assert any(f.rule_id == "HANDOFF.WEAKENED_OR_MODIFIED_BRIEF" for f in res_weak.findings)

    # 3. Supplying an old manual `quill review record` attestation fails handoff!
    project = tmp_path / "proj"
    (project / ".git").mkdir(parents=True)
    draft_file = project / "draft.tex"
    draft_file.write_bytes(draft_bytes)
    store = ReviewStore.for_project(project)
    store.record(draft_file, summary="manual ok")
    attestation = json.loads(store.record_path("draft.tex").read_text(encoding="utf-8"))
    assert attestation["record_kind"] == "attestation"

    res_attest = controlled_handoff(
        draft_bytes=draft_bytes,
        draft_name="evals/fixtures/school-ranking/draft.tex",
        locked_brief=brief,
        locked_brief_sha256=b_sha,
        plan=plan,
        plan_sha256=p_sha,
        reading=sim_reading,
        alignment=_align(sim_reading),
        supplied_record=attestation,
        allow_simulated_reading=True,
    )
    assert res_attest.exit_code == 1
    assert any(f.rule_id == "HANDOFF.ATTESTATION_NOT_CERTIFICATE" for f in res_attest.findings)

    # 4. Writer self-check or non-blind reading rejected.
    self_raw = sim_reading.to_dict()
    self_raw["origin"]["kind"] = "self_check"
    self_raw["origin"]["blind"] = False
    res_self = controlled_handoff(
        draft_bytes=draft_bytes,
        draft_name="evals/fixtures/school-ranking/draft.tex",
        locked_brief=brief,
        locked_brief_sha256=b_sha,
        plan=plan,
        plan_sha256=p_sha,
        reading=parse_independent_reading(self_raw),
        alignment=_align(parse_independent_reading(self_raw)),
        allow_simulated_reading=True,
    )
    assert res_self.exit_code == 1
    self_rules = {f.rule_id for f in res_self.findings}
    assert "HANDOFF.SELF_CHECK_REJECTED" in self_rules
    assert "HANDOFF.NON_BLIND_READING_REJECTED" in self_rules


def test_handoff_stale_policy_and_late_discovery_brief_revision():
    brief, b_sha, plan, p_sha, draft_bytes, sim_reading, r_sha = _load_all()

    # Stale policy version rejected.
    res_policy = controlled_handoff(
        draft_bytes=draft_bytes,
        draft_name="evals/fixtures/school-ranking/draft.tex",
        locked_brief=brief,
        locked_brief_sha256=b_sha,
        plan=plan,
        plan_sha256=p_sha,
        reading=sim_reading,
        alignment=_align(sim_reading),
        expected_policy_version="2.0",
        allow_simulated_reading=True,
    )
    assert res_policy.exit_code == 1
    assert any(f.rule_id == "HANDOFF.STALE_POLICY_VERSION" for f in res_policy.findings)

    # Late discovery revises brief (new revision/central claim) without updating plan.brief_sha256 -> rejected!
    revised_dict = brief.to_dict()
    revised_dict["revision"] = 2
    revised_dict["claims"][3]["statement"] = "Revised central claim after late discovery."
    revised_bytes = json.dumps(revised_dict).encode("utf-8")
    res_late = controlled_handoff(
        draft_bytes=draft_bytes,
        draft_name="evals/fixtures/school-ranking/draft.tex",
        locked_brief=parse_brief(revised_dict),
        locked_brief_sha256=sha256_bytes(revised_bytes),
        plan=plan,
        plan_sha256=p_sha,
        reading=sim_reading,
        alignment=_align(sim_reading),
        allow_simulated_reading=True,
    )
    assert res_late.exit_code == 1
    assert any(f.rule_id == "PLAN.STALE_BRIEF_DIGEST" for f in res_late.findings)


def test_author_approved_exception_is_digest_pinned_and_auditable():
    brief, b_sha, plan, p_sha, draft_bytes, sim_reading, _r_sha = _load_all()
    # Trigger a protected-span change by altering one word inside Proposition 3.
    altered_bytes = draft_bytes.replace(b"resampling regime", b"bootstrap regime")
    alt_sha = sha256_bytes(altered_bytes)
    alt_reading_raw = sim_reading.to_dict()
    alt_reading_raw["draft_sha256"] = alt_sha
    # Spans are located from their quotes, so the shorter word inside Proposition 3 moves no offsets by hand.
    alt_reading = parse_independent_reading(alt_reading_raw)

    # Without exception -> fails on VERIFY.PROTECTED_SPAN_CHANGED.
    rec_fail = verify_draft(
        altered_bytes, "evals/fixtures/school-ranking/draft.tex", brief, plan, reading=alt_reading, alignment=_align(alt_reading), brief_sha256=b_sha
    )
    assert rec_fail.exit_code == 1
    assert any(f.rule_id == "VERIFY.PROTECTED_SPAN_CHANGED" for f in rec_fail.findings)

    # With author-approved exception pinned to WRONG digest -> still fails!
    wrong_exc = (ApprovedException("VERIFY.PROTECTED_SPAN_CHANGED", "author", "Approved edit", "deadbeef", "2026-12-15T12:00:00Z"),)
    rec_wrong = verify_draft(
        altered_bytes, "evals/fixtures/school-ranking/draft.tex", brief, plan, reading=alt_reading, alignment=_align(alt_reading), brief_sha256=b_sha, exceptions=wrong_exc
    )
    assert rec_wrong.exit_code == 1

    # With author-approved exception pinned to EXACT altered_bytes digest -> passes with auditable record!
    exact_exc = (ApprovedException("VERIFY.PROTECTED_SPAN_CHANGED", "Sikun Xu", "Terminology aligned to bootstrap regime", alt_sha, "2026-12-15T12:00:00Z"),)
    rec_ok = verify_draft(
        altered_bytes, "evals/fixtures/school-ranking/draft.tex", brief, plan, reading=alt_reading, alignment=_align(alt_reading), brief_sha256=b_sha, exceptions=exact_exc
    )
    assert rec_ok.exit_code == 0
    assert len(rec_ok.exceptions) == 1 and rec_ok.exceptions[0].approver == "Sikun Xu"


def test_verification_cache_uses_private_gitignored_store_and_fingerprints(tmp_path, monkeypatch, capsys):
    project = tmp_path / "paper"
    (project / ".git").mkdir(parents=True)
    draft = project / "draft.tex"
    draft.write_bytes((FIXTURE_DIR / "draft.tex").read_bytes())
    brief = project / "brief.json"
    brief_data = json.loads((FIXTURE_DIR / "brief.json").read_text(encoding="utf-8"))
    brief_data["scope"]["files"] = [str(draft)]
    brief_data["scope"]["protected_ranges"][0]["file"] = str(draft)
    brief.write_text(json.dumps(brief_data, indent=2), encoding="utf-8")
    plan_data = json.loads((FIXTURE_DIR / "plan.json").read_text(encoding="utf-8"))
    plan_data.pop("brief_sha256", None)
    plan = project / "plan.json"
    plan.write_text(json.dumps(plan_data, indent=2), encoding="utf-8")
    reading_data = json.loads((FIXTURE_DIR / "reading_simulated.json").read_text(encoding="utf-8"))
    for sp in reading_data["spans"]:
        sp["file"] = str(draft)
    reading_data["draft_path"] = str(draft)
    reading = project / "reading.json"
    reading.write_text(json.dumps(reading_data, indent=2), encoding="utf-8")
    alignment = project / "alignment.json"
    alignment.write_text(json.dumps(_align(parse_independent_reading(reading_data)).to_dict(), indent=2), encoding="utf-8")

    monkeypatch.chdir(project)
    with pytest.raises(SystemExit) as s1:
        main(["verify", str(draft), "--brief", str(brief), "--plan", str(plan), "--observed", str(reading), "--alignment", str(alignment), "--cache", "--json"])
    assert s1.value.code == 0
    capsys.readouterr()

    cache_dir = project / ".quill/verify"
    assert (cache_dir / ".gitignore").read_text(encoding="utf-8") == "*\n"
    assert len(list(cache_dir.glob("*.json"))) == 1

    # Second run hits exact cache entry.
    with pytest.raises(SystemExit) as s2:
        main(["verify", str(draft), "--brief", str(brief), "--plan", str(plan), "--observed", str(reading), "--alignment", str(alignment), "--cache"])
    assert s2.value.code == 0
    assert "cached result" in capsys.readouterr().out


def test_handoff_requires_alignment_and_refuses_readings_that_saw_the_plan():
    brief, b_sha, plan, p_sha, draft_bytes, sim_reading, r_sha = _load_all()
    real_raw = sim_reading.to_dict()
    real_raw["origin"]["kind"] = "independent_model"
    real_reading = parse_independent_reading(real_raw)

    # A blind reading alone cannot reach the plan: handoff is incomplete without the comparison step.
    res_no_alignment = controlled_handoff(
        draft_bytes=draft_bytes,
        draft_name="evals/fixtures/school-ranking/draft.tex",
        locked_brief=brief,
        locked_brief_sha256=b_sha,
        plan=plan,
        plan_sha256=p_sha,
        reading=real_reading,
    )
    assert res_no_alignment.exit_code == 2
    rules = {f.rule_id for f in res_no_alignment.findings}
    assert {"HANDOFF.MISSING_ALIGNMENT", "VERIFY.MISSING_ALIGNMENT"} <= rules

    # A "blind" reading that names plan IDs was not blind: a warning in verify, a refusal at handoff.
    peeked_raw = copy.deepcopy(real_raw)
    peeked_raw["spans"][5]["summary"] = "Realizes results.interpret for claim.bias_vs_mae_compatible."
    peeked = parse_independent_reading(peeked_raw)
    rec = verify_draft(
        draft_bytes, "evals/fixtures/school-ranking/draft.tex", brief, plan,
        reading=peeked, alignment=_align(peeked, kind="comparison_model"), brief_sha256=b_sha,
    )
    assert rec.exit_code == 0
    leak = next(f for f in rec.findings if f.rule_id == "VERIFY.READING_CONTAINS_PLAN_IDS")
    assert leak.severity == "warning"
    assert set(leak.evidence_path) == {"results.interpret", "claim.bias_vs_mae_compatible"}

    res_peeked = controlled_handoff(
        draft_bytes=draft_bytes,
        draft_name="evals/fixtures/school-ranking/draft.tex",
        locked_brief=brief,
        locked_brief_sha256=b_sha,
        plan=plan,
        plan_sha256=p_sha,
        reading=peeked,
        alignment=_align(peeked, kind="comparison_model"),
    )
    assert res_peeked.exit_code == 1
    assert any(f.rule_id == "HANDOFF.READING_NOT_INDEPENDENT" for f in res_peeked.findings)
