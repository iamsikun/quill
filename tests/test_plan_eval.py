"""Tests for the three-arm planning evaluation harness, prompt hygiene, and blind bundles."""
from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_plan_eval():
    spec = importlib.util.spec_from_file_location("quill_plan_eval", ROOT / "evals/plan_eval.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_prompts_withhold_private_grading_and_transfer_answers():
    mod = _load_plan_eval()
    case = mod.default_school_ranking_case()
    case["grading_notes"] = "SECRET_GRADING_NOTE"
    for arm in mod.ARMS:
        prompt = mod.build_arm_prompt(case, arm, ".claude/skills/quill/SKILL.md")
        assert "SECRET_GRADING_NOTE" not in prompt
        assert "(-3, +3)" not in prompt
        assert "must_preserve" not in prompt
        assert "must_not" not in prompt
        assert "Proposition 3" in prompt
    assert "quill plan check" in mod.build_arm_prompt(case, "C", ".claude/skills/quill/SKILL.md")
    assert "quill plan check" not in mod.build_arm_prompt(case, "B", ".claude/skills/quill/SKILL.md")
    assert "planning.md" not in mod.build_arm_prompt(case, "A", ".claude/skills/quill/SKILL.md")


def _baseline_commit(mod) -> str:
    try:
        return mod.resolve_baseline(mod.BASELINE_REF)
    except RuntimeError:
        pytest.skip(f"baseline tag {mod.BASELINE_REF} is not in this checkout")


def _committed_skill_hashes(commit: str) -> dict[str, str]:
    names = subprocess.run(
        ["git", "-C", str(ROOT), "ls-tree", "-r", "--name-only", commit, "skills/quill"],
        capture_output=True, text=True, check=True,
    ).stdout.split()
    return {
        name.removeprefix("skills/quill/"): hashlib.sha256(
            subprocess.run(["git", "-C", str(ROOT), "show", f"{commit}:{name}"], capture_output=True, check=True).stdout
        ).hexdigest()
        for name in names
    }


def test_baseline_arm_installs_the_released_skill_exactly():
    mod = _load_plan_eval()
    commit = _baseline_commit(mod)
    record = mod.run_arm(case_spec=mod.default_school_ranking_case(), fixture_dir=ROOT / "evals/fixtures/school-ranking",
                         arm="A", host="claude", dry_run=True)
    assert record["skill_source"] == {"kind": "git", "ref": mod.BASELINE_REF, "commit": commit}
    # Byte-for-byte the committed release: every file, nothing from the working tree added or removed.
    assert record["skill_hashes"] == _committed_skill_hashes(commit)


def test_unknown_baseline_ref_fails_instead_of_falling_back():
    mod = _load_plan_eval()
    with pytest.raises(RuntimeError, match="not in this checkout"):
        mod.run_arm(case_spec=mod.default_school_ranking_case(), fixture_dir=ROOT / "evals/fixtures/school-ranking",
                    arm="A", host="claude", baseline_ref="no-such-ref-for-quill", dry_run=True)


def test_dry_run_exercises_arms_freezes_first_draft_and_conceals_blind_bundle():
    mod = _load_plan_eval()
    _baseline_commit(mod)
    case = mod.default_school_ranking_case()
    fixture = ROOT / "evals/fixtures/school-ranking"

    records = [mod.run_arm(case_spec=case, fixture_dir=fixture, arm=arm, host="claude", dry_run=True) for arm in mod.ARMS]
    by_arm = {r["arm"]: r for r in records}

    # Arm A is the released skill (no planning reference); Arms B and C use the working tree.
    assert "references/planning.md" not in by_arm["A"]["skill_hashes"]
    assert "references/planning.md" in by_arm["B"]["skill_hashes"]
    assert "references/planning.md" in by_arm["C"]["skill_hashes"]
    assert by_arm["B"]["skill_source"]["kind"] == by_arm["C"]["skill_source"]["kind"] == "working_tree"

    # Arm C exercises actual `quill plan check` and `quill verify` CLI commands cleanly.
    assert by_arm["C"]["plan_check_exit"] == 0
    assert by_arm["C"]["verify_exit"] == 0
    # The writer ran `quill plan check`; the blind reading, alignment and verify are the controller's.
    assert [e["args"][:2] for e in by_arm["C"]["cli_events"]] == [["plan", "check"]]
    assert by_arm["C"]["writer_check"]["verify_exit"] == 0
    for arm in ("A", "B", "C"):
        check = by_arm[arm]["controller_check"]
        assert check["verify_exit"] == 0 and check["blocking_rules"] == [], (arm, check)
        assert check["reading"]["draft_path"] == "draft.tex"
    assert by_arm["A"]["writer_check"] is None and by_arm["B"]["writer_check"] is None
    assert by_arm["A"]["cli_events"] == [] and by_arm["B"]["cli_events"] == []

    # First draft is frozen with exact SHA-256.
    assert all(r["first_draft"] and len(r["first_draft_sha256"]) == 64 for r in records)

    # Blind bundle conceals arm labels, tool traces, and skill hashes.
    bundle, key = mod.build_blind_bundle(records, seed=42)
    assert bundle["blind"] is True
    assert len(bundle["candidates"]) == 3
    for cand in bundle["candidates"]:
        assert "arm" not in cand
        assert "cli_events" not in cand
        assert "skill_hashes" not in cand
        assert "skill_source" not in cand
        # Check outcomes would reveal which arm planned with the CLI.
        assert "controller_check" not in cand and "writer_check" not in cand
        assert "evidence_reversal_first_pair" in cand["diagnostics"]
    assert {m["arm"] for m in key["mapping"]} == {"A", "B", "C"}
    assert all(m["controller_check"]["verify_exit"] == 0 for m in key["mapping"])
