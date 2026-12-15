"""Readings and alignments from a model carry a receipt of the prompt Quill sent.

The `run` commands choose the prompt and fill in the origin themselves; `verify` rebuilds
the prompt from the current inputs and compares; `handoff` refuses model output that has
no receipt. Host calls are replaced with a fake that answers from the fixture.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from quill import plan_cli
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
from quill.handoff import controlled_handoff
from quill.hosts import HostRun, extract_json_object, final_text
from quill.verify import alignment_prompt_for, reading_prompt_for, verify_draft

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = ROOT / "evals/fixtures/school-ranking"


def _inputs():
    return (parse_brief(json.loads((FIXTURE_DIR / "brief.json").read_bytes())),
            parse_plan(json.loads((FIXTURE_DIR / "plan.json").read_bytes())),
            (FIXTURE_DIR / "draft.tex").read_bytes(),
            json.loads((FIXTURE_DIR / "reading_simulated.json").read_text(encoding="utf-8")),
            json.loads((FIXTURE_DIR / "alignment_simulated.json").read_text(encoding="utf-8")))


def _receipt(prompt: str, tool: str) -> dict:
    return {"tool": tool, "quill_version": "test", "host": "claude", "host_version": "test",
            "prompt_sha256": sha256_bytes(prompt.encode("utf-8")), "response_sha256": "0" * 64}


B_SHA = sha256_bytes((FIXTURE_DIR / "brief.json").read_bytes())


def _cli(argv) -> int:
    with pytest.raises(SystemExit) as stopped:
        main(argv)
    return stopped.value.code


def _rules(record, severity=None):
    return {f.rule_id for f in record.findings if severity is None or f.severity == severity}


def test_receipt_parses_round_trips_and_leaves_receiptless_digests_unchanged():
    *_x, reading_raw, alignment_raw = _inputs()
    plain = parse_independent_reading(reading_raw)
    assert "run" not in plain.to_dict()["origin"]
    assert parse_independent_reading(plain.to_dict()) == plain

    with_run = copy.deepcopy(reading_raw)
    with_run["origin"]["run"] = _receipt("p", "quill reader run")
    parsed = parse_independent_reading(with_run)
    assert parsed.origin.run.prompt_sha256 == sha256_bytes(b"p")
    assert parse_independent_reading(parsed.to_dict()) == parsed
    assert reading_digest(parsed) != reading_digest(plain)

    bad = copy.deepcopy(with_run)
    bad["origin"]["run"]["prompt_sha256"] = "not-a-hash"
    with pytest.raises(ContractError):
        parse_independent_reading(bad)
    bad = copy.deepcopy(with_run)
    bad["origin"]["run"]["extra"] = 1
    with pytest.raises(ContractError):
        parse_independent_reading(bad)

    align = copy.deepcopy(alignment_raw)
    align["origin"]["run"] = _receipt("q", "quill align run")
    assert parse_plan_alignment(align).origin.run.tool == "quill align run"


def test_verify_checks_receipts_against_the_rebuilt_prompts():
    brief, plan, draft, reading_raw, alignment_raw = _inputs()
    base = parse_independent_reading(reading_raw)

    raw = copy.deepcopy(reading_raw)
    raw["origin"]["kind"] = "independent_model"
    raw["origin"]["run"] = _receipt(reading_prompt_for(draft, brief, base), "quill reader run")
    reading = parse_independent_reading(raw)
    a_raw = copy.deepcopy(alignment_raw)
    a_raw["reading_digest"] = reading_digest(reading)
    a_raw["origin"]["kind"] = "comparison_model"
    a_raw["origin"]["run"] = _receipt(alignment_prompt_for(draft, brief, plan, reading), "quill align run")
    record = verify_draft(draft, "evals/fixtures/school-ranking/draft.tex", brief, plan,
                          reading=reading, alignment=parse_plan_alignment(a_raw), brief_sha256=B_SHA)
    assert record.exit_code == 0
    assert not {r for r in _rules(record) if "PROMPT_MISMATCH" in r or "ORIGIN_UNRECORDED" in r}

    # A reader that was shown the plan has a receipt for a different prompt.
    peeked = copy.deepcopy(raw)
    peeked["origin"]["run"] = _receipt(reading_prompt_for(draft, brief, base) + json.dumps(plan.to_dict()),
                                       "quill reader run")
    peeked_reading = parse_independent_reading(peeked)
    a_raw2 = copy.deepcopy(a_raw)
    a_raw2["reading_digest"] = reading_digest(peeked_reading)
    a_raw2["origin"]["run"] = _receipt("an older plan", "quill align run")
    record = verify_draft(draft, "evals/fixtures/school-ranking/draft.tex", brief, plan,
                          reading=peeked_reading, alignment=parse_plan_alignment(a_raw2), brief_sha256=B_SHA)
    assert record.exit_code == 1
    assert {"VERIFY.READING_PROMPT_MISMATCH", "VERIFY.ALIGNMENT_PROMPT_MISMATCH"} <= _rules(record, "error")

    # A model origin with no receipt is only an advisory in verify ...
    bare = copy.deepcopy(reading_raw)
    bare["origin"]["kind"] = "independent_model"
    bare_reading = parse_independent_reading(bare)
    a_bare = copy.deepcopy(alignment_raw)
    a_bare["reading_digest"] = reading_digest(bare_reading)
    a_bare["origin"]["kind"] = "comparison_model"
    bare_alignment = parse_plan_alignment(a_bare)
    record = verify_draft(draft, "evals/fixtures/school-ranking/draft.tex", brief, plan,
                          reading=bare_reading, alignment=bare_alignment, brief_sha256=B_SHA)
    assert record.exit_code == 0
    assert {"VERIFY.READING_ORIGIN_UNRECORDED", "VERIFY.ALIGNMENT_ORIGIN_UNRECORDED"} <= _rules(record, "advisory")

    # ... and a refusal at handoff.
    b_sha = sha256_bytes((FIXTURE_DIR / "brief.json").read_bytes())
    res = controlled_handoff(draft_bytes=draft, draft_name="evals/fixtures/school-ranking/draft.tex",
                             locked_brief=brief, locked_brief_sha256=b_sha, plan=plan,
                             plan_sha256=sha256_bytes((FIXTURE_DIR / "plan.json").read_bytes()),
                             reading=bare_reading, alignment=bare_alignment)
    assert res.exit_code == 2
    assert {"HANDOFF.READING_ORIGIN_UNPROVEN", "HANDOFF.ALIGNMENT_ORIGIN_UNPROVEN"} <= _rules(res, "unverified")

    # A human reading needs no receipt; it is the reviewer's own attestation.
    human = copy.deepcopy(reading_raw)
    human["origin"]["kind"] = "human_reader"
    human_reading = parse_independent_reading(human)
    record = verify_draft(draft, "evals/fixtures/school-ranking/draft.tex", brief, plan, reading=human_reading, brief_sha256=B_SHA)
    assert "VERIFY.READING_ORIGIN_UNRECORDED" not in _rules(record)


def test_final_text_and_json_extraction():
    claude = "\n".join([json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "x"}]}}),
                        json.dumps({"type": "result", "result": "done"})])
    assert final_text(claude) == "done"
    codex = json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "hi"}})
    assert final_text(codex) == "hi"
    assert extract_json_object('Here it is:\n```json\n{"a": {"b": 1}}\n```\nthanks') == {"a": {"b": 1}}
    assert extract_json_object('{broken} then {"ok": true}') == {"ok": True}
    with pytest.raises(ValueError):
        extract_json_object("no json here")


def _fake_host(answers, seen):
    """Replaces run_host: records each prompt and replies with the next canned JSON answer."""
    def run(host, prompt, *, timeout=600):
        seen.append(prompt)
        body = answers.pop(0)
        stdout = json.dumps({"type": "result", "result": body})
        return HostRun(host=host, host_version="9.9 (fake)", command=(host, "-p"), exit_code=0,
                       stdout=stdout, stderr="", text=body)
    return run


def test_reader_run_and_align_run_record_receipts_that_verify_and_handoff_accept(tmp_path, monkeypatch, capsys):
    brief, plan, draft, reading_raw, alignment_raw = _inputs()
    # The model's answer: observations only, with a wrong origin and path that Quill must overwrite.
    model_reading = copy.deepcopy(reading_raw)
    model_reading["origin"] = {"kind": "self_check", "blind": False, "withheld_plan": False,
                               "producer": "me", "recorded_at": "never"}
    model_reading["draft_sha256"] = "0" * 64
    seen: list[str] = []
    # First answer is invalid (an unknown field), so the command retries with the same prompt.
    invalid = copy.deepcopy(model_reading)
    invalid["grade"] = "A"
    monkeypatch.setattr(plan_cli, "run_host", _fake_host(
        ["sorry, " + json.dumps(invalid), "```json\n" + json.dumps(model_reading) + "\n```"], seen))

    draft_rel = "evals/fixtures/school-ranking/draft.tex"
    monkeypatch.chdir(ROOT)
    out = tmp_path / "reading.json"
    assert _cli(["reader", "run", draft_rel, "--brief", str(FIXTURE_DIR / "brief.json"),
                 "--host", "claude", "--out", str(out)]) == 0
    assert len(seen) == 2 and seen[0] == seen[1]
    written = json.loads(out.read_text())
    assert written["origin"]["kind"] == "independent_model"
    assert written["origin"]["blind"] is True and written["draft_sha256"] == sha256_bytes(draft)
    assert written["origin"]["run"]["prompt_sha256"] == sha256_bytes(seen[0].encode("utf-8"))
    transcript = json.loads((tmp_path / "reading.json.transcript.json").read_text())
    assert len(transcript["attempts"]) == 2 and "rejected" in transcript["attempts"][0]
    assert "results.interpret" not in seen[0] and "claim." not in seen[0]

    reading = parse_independent_reading(written)
    model_alignment = copy.deepcopy(alignment_raw)
    model_alignment["reading_digest"] = "stale"
    seen_a: list[str] = []
    monkeypatch.setattr(plan_cli, "run_host", _fake_host([json.dumps(model_alignment)], seen_a))
    a_out = tmp_path / "alignment.json"
    assert _cli(["align", "run", draft_rel, "--brief", str(FIXTURE_DIR / "brief.json"),
                 "--plan", str(FIXTURE_DIR / "plan.json"), "--observed", str(out),
                 "--host", "claude", "--out", str(a_out)]) == 0
    a_written = json.loads(a_out.read_text())
    assert a_written["reading_digest"] == reading_digest(reading)
    assert a_written["origin"]["kind"] == "comparison_model"

    capsys.readouterr()
    code = _cli(["handoff", "check", draft_rel, "--brief", str(FIXTURE_DIR / "brief.json"),
                 "--plan", str(FIXTURE_DIR / "plan.json"), "--observed", str(out),
                 "--alignment", str(a_out), "--json"])
    record = json.loads(capsys.readouterr().out)
    assert code == 0, [f["rule_id"] for f in record["findings"] if f["severity"] in ("error", "unverified")]
    assert record["summary"]["handoff_accepted"] is True


def test_run_commands_fail_cleanly_without_a_valid_answer(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(plan_cli, "run_host", _fake_host(["no json", "still none"], []))
    monkeypatch.chdir(ROOT)
    out = tmp_path / "reading.json"
    code = _cli(["reader", "run", "evals/fixtures/school-ranking/draft.tex",
                 "--brief", str(FIXTURE_DIR / "brief.json"), "--host", "claude", "--out", str(out)])
    assert code == 2
    assert not out.exists()
    assert (tmp_path / "reading.json.failed.json").exists()
    assert "no valid answer after 2 attempt(s)" in capsys.readouterr().err
