"""Blind readers quote passages; Quill locates them in the draft bytes."""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import pytest

from quill.contracts import ContractError, parse_brief, parse_independent_reading, parse_plan, sha256_bytes
from quill.verify import locate_quote, verify_draft

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = ROOT / "evals/fixtures/school-ranking"


def test_locate_quote_exact_whitespace_ambiguous_and_missing():
    raw = "Alpha beta.\nGamma délta ends here.\n\nAlpha beta.\n".encode("utf-8")
    exact = locate_quote(raw, "Gamma délta ends")
    assert exact["status"] == "exact"
    start, end = exact["range"]
    assert raw[start:end].decode("utf-8") == "Gamma délta ends"

    # A reader that reflowed the line break still matches, and offsets count UTF-8 bytes.
    reflowed = locate_quote(raw, "beta. Gamma  délta")
    assert reflowed["status"] == "whitespace"
    start, end = reflowed["range"]
    assert raw[start:end] == "beta.\nGamma délta".encode("utf-8")

    assert locate_quote(raw, "Alpha beta.")["status"] == "ambiguous"
    second = locate_quote(raw, "Alpha beta.", occurrence=2)
    assert second["status"] == "exact" and second["range"][0] == raw.rindex(b"Alpha beta.")
    assert locate_quote(raw, "Alpha beta.", occurrence=3)["status"] == "occurrence_out_of_range"
    # Whitespace may differ; words may not.
    assert locate_quote(raw, "Gamma delta ends")["status"] == "not_found"


def test_span_contract_offsets_are_optional_but_consistent():
    reading = json.loads((FIXTURE_DIR / "reading_simulated.json").read_text(encoding="utf-8"))
    assert all("start_byte" not in s for s in reading["spans"])
    parsed = parse_independent_reading(reading)
    # to_dict writes null offsets; they round-trip as "locate the quote".
    assert parse_independent_reading(parsed.to_dict()) == parsed

    half = copy.deepcopy(reading)
    half["spans"][0]["start_byte"] = 18
    both = copy.deepcopy(reading)
    both["spans"][0].update(start_byte=18, end_byte=213, occurrence=1)
    zero = copy.deepcopy(reading)
    zero["spans"][0]["occurrence"] = 0
    for bad in (half, both, zero):
        with pytest.raises(ContractError):
            parse_independent_reading(bad)


def _verify(reading_raw, draft_bytes):
    brief = parse_brief(json.loads((FIXTURE_DIR / "brief.json").read_text(encoding="utf-8")))
    plan = parse_plan(json.loads((FIXTURE_DIR / "plan.json").read_text(encoding="utf-8")))
    brief_sha = sha256_bytes((FIXTURE_DIR / "brief.json").read_bytes())
    return verify_draft(draft_bytes, "evals/fixtures/school-ranking/draft.tex", brief, plan,
                        reading=parse_independent_reading(reading_raw), brief_sha256=brief_sha)


def _rules(record, severity):
    return {f.rule_id for f in record.findings if f.severity == severity}


def test_verify_resolves_quotes_and_reports_failures():
    draft = (FIXTURE_DIR / "draft.tex").read_bytes()
    reading = json.loads((FIXTURE_DIR / "reading_simulated.json").read_text(encoding="utf-8"))

    record = _verify(reading, draft)
    resolved = record.summary["resolved_spans"]
    s5 = next(s for s in reading["spans"] if s["span_id"] == "s5")
    assert draft[resolved["s5"]["start_byte"]:resolved["s5"]["end_byte"]].decode("utf-8") == s5["quote"]
    assert {r["method"] for r in resolved.values()} == {"exact"}

    mangled = copy.deepcopy(reading)
    mangled["spans"][4]["quote"] = mangled["spans"][4]["quote"].replace(" ", "\n  ", 3)
    record = _verify(mangled, draft)
    assert "VERIFY.SPAN_QUOTE_WHITESPACE_NORMALIZED" in _rules(record, "advisory")
    assert record.summary["resolved_spans"]["s5"] == {**resolved["s5"], "method": "whitespace"}

    invented = copy.deepcopy(reading)
    invented["spans"][4]["quote"] = invented["spans"][4]["quote"].replace("0.03", "0.02")
    assert "VERIFY.SPAN_QUOTE_NOT_FOUND" in _rules(_verify(invented, draft), "error")

    wrong_offsets = copy.deepcopy(reading)
    wrong_offsets["spans"][4].update(start_byte=0, end_byte=10)
    assert "VERIFY.INVALID_SPAN_QUOTE" in _rules(_verify(wrong_offsets, draft), "error")

    # A passage repeated verbatim cannot be pinned without `occurrence`.
    sentence = s5["quote"].encode("utf-8")
    doubled = draft + b"\n" + sentence + b"\n"
    repeated = copy.deepcopy(reading)
    repeated["draft_sha256"] = sha256_bytes(doubled)
    record = _verify(repeated, doubled)
    assert record.exit_code == 2
    assert "VERIFY.SPAN_QUOTE_AMBIGUOUS" in _rules(record, "unverified")
    repeated["spans"][4]["occurrence"] = 2
    record = _verify(repeated, doubled)
    assert "VERIFY.SPAN_QUOTE_AMBIGUOUS" not in _rules(record, "unverified")
    assert record.summary["resolved_spans"]["s5"]["start_byte"] == doubled.rindex(sentence)


def test_rendered_quotes_match_latex_source_but_numbers_must_agree():
    draft = (FIXTURE_DIR / "draft.tex").read_bytes()
    typeset = ("Across 500 resamples, our bias correction reduces mean signed bias for the top-ranked school "
               "while mean absolute error rises slightly; Section 3 compares both measures and resolves the "
               "apparent conflict.")
    found = locate_quote(draft, typeset)
    assert found["status"] == "rendered"
    start, end = found["range"]
    located = draft[start:end].decode("utf-8")
    assert located.startswith("Across 500 resamples") and located.endswith("conflict")
    assert "\\ref{sec:results}" in located
    assert found["similarity"][0] >= 0.8

    # A changed or invented number never matches approximately.
    assert locate_quote(draft, typeset.replace("500", "400"))["status"] == "not_found"
    # Unless the number can be a typeset reference and the passage has a reference there.
    assert locate_quote(draft, typeset.replace("Section 3", "Section 4"))["status"] == "rendered"
    # Short quotes must match exactly: too few words to tell passages apart.
    assert locate_quote(draft, "Section 3 compares both measures")["status"] == "not_found"
    # Different wording is not a rendering difference.
    assert locate_quote(draft, "Across 500 resamples, the new method improves every outcome for all "
                               "schools and ends the debate.")["status"] == "not_found"


def test_rendered_matching_handles_commands_citations_and_repeats():
    raw = ("Prior work \\citep{smith2020,lee2021} finds the effect is \\emph{not} robust to "
           "clustering at the school level.\n\n% a comment the reader never sees\n"
           "We cluster at the district level instead and the effect is robust to that choice of level.\n"
           "Prior work \\citep{smith2020,lee2021} finds the effect is \\emph{not} robust to "
           "clustering at the school level.\n").encode("utf-8")
    quote = "Prior work [4, 7] finds the effect is not robust to clustering at the school level."
    assert locate_quote(raw, quote)["status"] == "ambiguous"
    second = locate_quote(raw, quote, occurrence=2)
    assert second["status"] == "rendered"
    assert second["range"][0] == raw.rindex(b"Prior work")
    assert locate_quote(raw, quote, occurrence=3)["status"] == "occurrence_out_of_range"


def test_verify_reports_a_rendered_quote_as_advisory():
    draft = (FIXTURE_DIR / "draft.tex").read_bytes()
    reading = json.loads((FIXTURE_DIR / "reading_simulated.json").read_text(encoding="utf-8"))
    rendered = copy.deepcopy(reading)
    span = next(s for s in rendered["spans"] if "\\ref{" in s["quote"])
    span["quote"] = re.sub(r"~?\\ref\{[^}]*\}", " 3", span["quote"]).replace("  ", " ")
    record = _verify(rendered, draft)
    # Only the (deliberately absent) alignment keeps this from passing.
    assert not _rules(record, "error")
    assert _rules(record, "unverified") == {"VERIFY.MISSING_ALIGNMENT"}
    assert "VERIFY.SPAN_QUOTE_RENDERED" in _rules(record, "advisory")
    assert record.summary["resolved_spans"][span["span_id"]]["method"] == "rendered"
