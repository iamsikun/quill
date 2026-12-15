"""Deterministic draft verification, exact UTF-8 byte spans, and plan-draft alignment (Algorithm G).

Pure verification over draft bytes, the brief and plan, a blind IndependentReading,
and the separate PlanAlignment that maps the reading to the plan; host and file I/O
live elsewhere. Never silently downgrades a missing reading, a missing alignment or
an unassessed semantic check to a passing verification.
"""
from __future__ import annotations

import difflib
import json
from pathlib import Path
import re
from typing import Any

from . import __version__
from .check import is_latex, mask, style_candidates
from .contracts import (
    CONFIDENT_ALIGNMENTS,
    DIRECTIONS,
    MOVE_ROLES,
    ApprovedException,
    AuthorizedSpan,
    Brief,
    Finding,
    IndependentReading,
    ObservationRef,
    Plan,
    PlanAlignment,
    ProtectedRange,
    SCHEMA_VERSION,
    SourceBinding,
    VerificationRecord,
    reading_digest,
    sha256_bytes,
    sha256_json,
)
from .plan_check import _finding, _index_plan, check_plan, check_source_binding
from .style import TOUCHES

NUMBER_RE = re.compile(r"(?<![A-Za-z\\])\d+(?:[.,]\d+)*%?")
LATEX_BEGIN_RE = re.compile(r"\\begin\{([A-Za-z*]+)\}")
LATEX_END_RE = re.compile(r"\\end\{([A-Za-z*]+)\}")
MD_FENCE_RE = re.compile(r"^[ \t]*(```|~~~)", re.M)


def validate_utf8_byte_range(raw: bytes, start_byte: int, end_byte: int, expected_quote: str | None = None) -> tuple[bool, str, str | None]:
    """Verify half-open UTF-8 byte range [start_byte, end_byte), char boundaries, and exact quote equality."""
    if start_byte < 0 or end_byte > len(raw) or end_byte <= start_byte:
        return False, f"byte range [{start_byte}, {end_byte}) out of bounds for file length {len(raw)}", None
    # Check UTF-8 character boundaries (a UTF-8 continuation byte has top bits 10xxxxxx).
    if start_byte < len(raw) and (raw[start_byte] & 0xC0) == 0x80:
        return False, f"start_byte {start_byte} splits a multi-byte UTF-8 character", None
    if end_byte < len(raw) and (raw[end_byte] & 0xC0) == 0x80:
        return False, f"end_byte {end_byte} splits a multi-byte UTF-8 character", None
    try:
        actual = raw[start_byte:end_byte].decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        return False, f"byte slice [{start_byte}, {end_byte}) is not valid UTF-8: {exc}", None
    if expected_quote is not None and actual != expected_quote:
        return False, f"quote mismatch at [{start_byte}, {end_byte}): expected {expected_quote!r}, actual {actual!r}", actual
    return True, "ok", actual


def _exact_hits(raw: bytes, needle: bytes) -> list[int]:
    hits: list[int] = []
    start = raw.find(needle)
    while start != -1:
        hits.append(start)
        start = raw.find(needle, start + 1)
    return hits


# Rendered matching: readers often quote the typeset text, not the source. They write
# "Section 3" for `\ref{sec:results}`, "[12]" for `\cite{key}`, "β" for `$\beta$`, and drop
# `\emph{}`. These patterns tokenize LaTeX source and rendered quotes the same way.
_RENDER_TOKEN = re.compile(
    r"(?P<comment>(?<!\\)%[^\n]*)"
    r"|(?P<ref>\\(?:eqref|ref|cref|Cref|autoref|pageref|cite[a-zA-Z]*|citep|citet)\*?(?:\[[^\]]*\])*\{[^}]*\})"
    r"|(?P<label>\\label\{[^}]*\})"
    r"|(?P<command>\\[a-zA-Z]+\*?)"
    r"|(?P<escape>\\.)"
    r"|(?P<word>[^\W_]+(?:[.,][0-9]+)*)",
    re.UNICODE,
)
_CROSSREF_WORDS = frozenset({
    "section", "sec", "sections", "table", "tables", "figure", "fig", "figures", "equation", "eq", "eqs",
    "equations", "appendix", "theorem", "lemma", "proposition", "corollary", "assumption", "assumptions",
    "definition", "remark", "algorithm", "chapter", "condition", "example", "step", "part",
})
RENDERED_MIN_TOKENS = 6
RENDERED_MIN_RATIO = 0.8


def _is_number(token: str) -> bool:
    return any(c.isdigit() for c in token)


def _render_tokens(text: str) -> list[tuple[str, int, int]]:
    """(token, char start, char end) for words and numbers; references become a `\x00ref` token."""
    out: list[tuple[str, int, int]] = []
    for m in _RENDER_TOKEN.finditer(text):
        kind = m.lastgroup
        if kind == "word":
            out.append((m.group().casefold(), m.start(), m.end()))
        elif kind == "ref":
            out.append(("\x00ref", m.start(), m.end()))
    return out


def _quote_numbers(quote: str) -> list[tuple[str, bool]]:
    """Numbers in a rendered quote, flagged when they may stand for a reference (`Table 2`, `[12]`)."""
    out: list[tuple[str, bool]] = []
    previous = ""
    for m in re.finditer(r"\[[^\]]*\]|[^\W_]+(?:[.,][0-9]+)*", quote):
        tok = m.group()
        if tok.startswith("["):
            out += [(n, True) for n in re.findall(r"[0-9]+(?:[.,][0-9]+)*", tok)]
            previous = ""
            continue
        if _is_number(tok):
            out.append((tok, previous.casefold().rstrip(".") in _CROSSREF_WORDS))
        previous = tok
    return out


def _numbers_consistent(quote: str, window_tokens: list[str]) -> bool:
    """Every number the reader quotes must appear, in order, in the matched draft passage.

    A number that may be a rendered reference only needs a reference in the passage.
    This keeps a quote with a changed or swapped number from matching approximately.
    """
    draft_numbers = [t for t in window_tokens if _is_number(t)]
    has_ref = "\x00ref" in window_tokens
    i = 0
    for number, maybe_ref in _quote_numbers(quote):
        j = i
        while j < len(draft_numbers) and draft_numbers[j] != number:
            j += 1
        if j < len(draft_numbers):
            i = j + 1
        elif not (maybe_ref and has_ref):
            return False
    return True


def _rendered_matches(text: str, quote: str) -> list[tuple[int, int, float]]:
    """Approximate matches of a rendered quote in LaTeX or Markdown source, best first.

    Compares word tokens (case-folded, LaTeX commands dropped, references as placeholders)
    over windows anchored where the quote's opening words occur. A window qualifies when
    its similarity is at least RENDERED_MIN_RATIO and its numbers agree with the quote's.
    Returns non-overlapping (char start, char end, ratio) candidates.
    """
    q_tokens = [t for t, _s, _e in _render_tokens(quote) if t != "\x00ref"]
    if len(q_tokens) < RENDERED_MIN_TOKENS:
        return []
    d = _render_tokens(text)
    d_tokens = [t for t, _s, _e in d]
    n = len(q_tokens)
    anchors = set(q_tokens[:4]) | set(q_tokens[-4:])
    starts: set[int] = set()
    for i, tok in enumerate(d_tokens):
        if tok in anchors:
            for k in range(min(n, 8)):
                if q_tokens[k] == tok:
                    starts.add(max(0, i - k))
            for k in range(max(0, n - 8), n):
                if q_tokens[k] == tok:
                    starts.add(max(0, i - k))
    matcher = difflib.SequenceMatcher(None, autojunk=False)
    matcher.set_seq2(q_tokens)
    scored: list[tuple[float, int, int]] = []
    slack = max(2, n // 5)
    for start in sorted(starts):
        best: tuple[float, int] | None = None
        for length in range(max(1, n - slack), n + slack + 1):
            end = start + length
            if end > len(d_tokens):
                break
            window = [t for t in d_tokens[start:end] if t != "\x00ref"]
            matcher.set_seq1(window)
            ratio = matcher.ratio()
            if best is None or ratio > best[0]:
                best = (ratio, end)
        if best and best[0] >= RENDERED_MIN_RATIO and _numbers_consistent(quote, d_tokens[start:best[1]]):
            scored.append((best[0], start, best[1]))
    chosen: list[tuple[int, int, float]] = []
    taken: list[tuple[int, int]] = []
    for ratio, start, end in sorted(scored, key=lambda x: (-x[0], x[1])):
        if any(start < e and s < end for s, e in taken):
            continue
        taken.append((start, end))
        chosen.append((d[start][1], d[end - 1][2], ratio))
    return chosen


def locate_quote(raw: bytes, quote: str, occurrence: int | None = None) -> dict[str, Any]:
    """Find a reader's quote in the draft bytes; the quote identifies the passage.

    Tries an exact byte match first. If none exists, retries with any run of
    whitespace in the quote matching any run of whitespace in the draft, since
    readers often reflow line breaks; every other character must match exactly.
    If that fails too, the quote may be the rendered text of LaTeX source (references
    typeset as numbers, commands dropped): a quote of at least RENDERED_MIN_TOKENS
    words matches a passage whose words are at least RENDERED_MIN_RATIO similar and
    whose numbers agree exactly. Returns `status` (`exact`, `whitespace`, `rendered`,
    `not_found`, `ambiguous` or `occurrence_out_of_range`), the candidate byte ranges,
    the chosen range, and for `rendered` the similarity of each candidate.
    """
    needle = quote.encode("utf-8")
    ranges = [(h, h + len(needle)) for h in _exact_hits(raw, needle)] if needle else []
    method = "exact"
    if not ranges:
        tokens = quote.split()
        text = raw.decode("utf-8", errors="strict")
        if tokens:
            pattern = re.compile(r"\s+".join(re.escape(t) for t in tokens))
            ranges = [
                (len(text[: m.start()].encode("utf-8")), len(text[: m.end()].encode("utf-8")))
                for m in pattern.finditer(text)
            ]
        method = "whitespace"
    ratios: list[float] = []
    if not ranges:
        text = raw.decode("utf-8", errors="strict")
        found = _rendered_matches(text, quote)
        # Keep document order so `occurrence` counts passages as they appear.
        found.sort(key=lambda m: m[0])
        ranges = [(len(text[:a].encode("utf-8")), len(text[:b].encode("utf-8"))) for a, b, _r in found]
        ratios = [round(r, 3) for _a, _b, r in found]
        method = "rendered"
    if not ranges:
        return {"status": "not_found", "candidates": [], "range": None}
    if method == "rendered" and occurrence is None and len(ranges) > 1:
        # Two approximate matches: take the clearly better one, otherwise ask for `occurrence`.
        best = max(range(len(ratios)), key=lambda i: ratios[i])
        if all(ratios[best] - r >= 0.1 for i, r in enumerate(ratios) if i != best):
            return {"status": method, "candidates": ranges, "range": ranges[best], "similarity": ratios}
    if method == "rendered":
        result = locate_quote_choice(ranges, occurrence, method)
        result["similarity"] = ratios
        return result
    return locate_quote_choice(ranges, occurrence, method)


def locate_quote_choice(ranges: list[tuple[int, int]], occurrence: int | None, method: str) -> dict[str, Any]:
    """Pick one of several candidate ranges by `occurrence`, or report ambiguity."""
    if occurrence is not None:
        if occurrence > len(ranges):
            return {"status": "occurrence_out_of_range", "candidates": ranges, "range": None}
        return {"status": method, "candidates": ranges, "range": ranges[occurrence - 1]}
    if len(ranges) > 1:
        return {"status": "ambiguous", "candidates": ranges, "range": None}
    return {"status": method, "candidates": ranges, "range": ranges[0]}


def resolve_spans(draft_bytes: bytes, reading: IndependentReading) -> dict[str, dict[str, Any]]:
    """Resolve every observed span to exact draft bytes.

    A span with offsets is checked as given (`status` `offsets` or `invalid_offsets`);
    a span without them is located from its quote with `locate_quote`.
    """
    out: dict[str, dict[str, Any]] = {}
    for span in reading.spans:
        if span.start_byte is not None and span.end_byte is not None:
            ok, msg, _actual = validate_utf8_byte_range(draft_bytes, span.start_byte, span.end_byte, span.quote)
            out[span.span_id] = {
                "status": "offsets" if ok else "invalid_offsets",
                "range": (span.start_byte, span.end_byte) if ok else None,
                "message": msg,
                "candidates": [],
            }
        else:
            out[span.span_id] = locate_quote(draft_bytes, span.quote, span.occurrence)
    return out


def check_format_parse_safety(text: str, fmt: str) -> tuple[bool, list[str]]:
    """Verify Markdown or LaTeX structure can be parsed safely without silent mis-masking."""
    issues: list[str] = []
    if fmt == "latex":
        # Strip escaped percent comments before balancing environments.
        uncommented = re.sub(r"(?<!\\)%.*", "", text)
        stack: list[str] = []
        tokens = sorted(
            [(m.start(), "begin", m.group(1)) for m in LATEX_BEGIN_RE.finditer(uncommented)]
            + [(m.start(), "end", m.group(1)) for m in LATEX_END_RE.finditer(uncommented)],
            key=lambda x: x[0],
        )
        for _pos, kind, env in tokens:
            if kind == "begin":
                stack.append(env)
            else:
                if not stack or stack[-1] != env:
                    issues.append(f"unbalanced LaTeX \\end{{{env}}}")
                    break
                stack.pop()
        if stack:
            issues.append(f"unclosed LaTeX environment(s): {stack}")
    elif fmt == "markdown":
        fences = MD_FENCE_RE.findall(text)
        if len(fences) % 2 != 0:
            issues.append("unclosed Markdown fenced code block")
    return len(issues) == 0, issues


def check_protected_ranges(
    draft_bytes: bytes,
    draft_name: str,
    protected_ranges: tuple[ProtectedRange, ...],
) -> list[Finding]:
    """Verify every immutable protected range byte-for-byte against exact file bytes."""
    findings: list[Finding] = []
    for pr in protected_ranges:
        if pr.file not in (draft_name, Path(draft_name).name):
            continue
        ok, msg, actual = validate_utf8_byte_range(draft_bytes, pr.start_byte, pr.end_byte, pr.quote)
        if not ok:
            findings.append(
                _finding(
                    "VERIFY.PROTECTED_SPAN_CHANGED",
                    ("U3", "S2"),
                    "error",
                    "draft_spans",
                    {"file": draft_name, "start_byte": pr.start_byte, "end_byte": pr.end_byte},
                    f"Protected range [{pr.start_byte}, {pr.end_byte}) altered or invalid: {msg}",
                    (pr.file, pr.reason or "protected_range"),
                    "author_decision",
                    "Immutable theorem, template, checklist, or protected passage was modified.",
                    "Restore the protected bytes verbatim or record an explicit author-approved exception.",
                )
            )
            continue
        if pr.sha256 is not None:
            actual_sha = sha256_bytes(draft_bytes[pr.start_byte : pr.end_byte])
            if actual_sha != pr.sha256:
                findings.append(
                    _finding(
                        "VERIFY.PROTECTED_SPAN_CHANGED",
                        ("U3", "S2"),
                        "error",
                        "draft_spans",
                        {"file": draft_name, "start_byte": pr.start_byte, "end_byte": pr.end_byte},
                        f"Protected range [{pr.start_byte}, {pr.end_byte}) SHA-256 mismatch (expected {pr.sha256[:12]}..., got {actual_sha[:12]}...).",
                        (pr.file, pr.reason or "protected_range"),
                        "author_decision",
                        "Immutable protected bytes changed.",
                        "Restore the protected bytes verbatim.",
                    )
                )
    return findings


def check_exact_line_and_byte_scope(
    before_bytes: bytes,
    after_bytes: bytes,
    draft_name: str,
    authorized_spans: tuple[AuthorizedSpan, ...],
    mode: str,
) -> list[Finding]:
    """Strict diff scope check: catches partial-paragraph edits outside authorized lines/bytes and review-only edits."""
    findings: list[Finding] = []
    if mode == "review_only":
        if before_bytes != after_bytes:
            findings.append(
                _finding(
                    "VERIFY.REVIEW_ONLY_MODIFIED",
                    ("R2", "U3"),
                    "error",
                    "draft_spans",
                    {"file": draft_name},
                    "File bytes changed during a review-only request.",
                    (draft_name,),
                    "author_decision",
                    "Review-only requests must leave all manuscript files byte-identical.",
                    "Revert every edit to the file.",
                )
            )
        return findings

    relevant = [sp for sp in authorized_spans if sp.file in (draft_name, Path(draft_name).name)]
    if not relevant:
        return findings

    # Byte-level authorization check when byte spans are specified.
    byte_spans = [(sp.start_byte, sp.end_byte) for sp in relevant if sp.start_byte is not None and sp.end_byte is not None]
    if byte_spans:
        matcher = difflib.SequenceMatcher(None, before_bytes, after_bytes, autojunk=False)
        for tag, i1, i2, _j1, _j2 in matcher.get_opcodes():
            if tag == "equal":
                continue
            # Every changed byte position in `before` must fall inside at least one authorized byte span.
            inside = any(sb <= i1 and i2 <= eb for sb, eb in byte_spans)
            if not inside:
                findings.append(
                    _finding(
                        "VERIFY.OUTSIDE_AUTHORIZED_BYTES",
                        ("U3",),
                        "error",
                        "draft_spans",
                        {"file": draft_name, "before_start_byte": i1, "before_end_byte": i2},
                        f"Edit ({tag}) at original byte range [{i1}, {i2}) falls outside authorized byte spans {byte_spans}.",
                        (draft_name,),
                        "author_decision",
                        "Unauthorized text (including possibly a different sentence in the same paragraph) was edited.",
                        "Revert changes outside the authorized byte range.",
                    )
                )

    # Exact line-level check (fixes paragraph-overlap coarseness: catches edits to a different line of the same paragraph!).
    line_spans = [(sp.start_line, sp.end_line) for sp in relevant if sp.start_line is not None and sp.end_line is not None]
    if line_spans:
        old_lines = before_bytes.decode("utf-8", errors="strict").splitlines(keepends=True)
        new_lines = after_bytes.decode("utf-8", errors="strict").splitlines(keepends=True)
        matcher = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
        for tag, i1, i2, _j1, _j2 in matcher.get_opcodes():
            if tag == "equal":
                continue
            # 1-indexed line range in original file.
            start_l = i1 + 1
            end_l = max(start_l, i2)
            inside = all(
                any(sl <= line_no <= el for sl, el in line_spans)
                for line_no in range(start_l, end_l + 1)
            )
            if not inside:
                findings.append(
                    _finding(
                        "VERIFY.OUTSIDE_AUTHORIZED_LINES",
                        ("U3",),
                        "error",
                        "draft_spans",
                        {"file": draft_name, "start_line": start_l, "end_line": end_l},
                        f"Edit ({tag}) touches original line(s) {start_l}-{end_l}, outside authorized line span(s) {line_spans}.",
                        (draft_name,),
                        "author_decision",
                        "An edit modified a line outside the explicitly authorized range.",
                        "Restore untouched lines byte-identically.",
                    )
                )
    return findings


def check_ordered_numeric_fidelity(before_text: str, after_text: str, draft_name: str, latex: bool) -> list[Finding]:
    """Order-sensitive numeric sequence check (catches swaps like 61% <-> 67% that Counter misses)."""
    findings: list[Finding] = []
    before_prose = mask(before_text, latex)
    after_prose = mask(after_text, latex)
    old_nums = NUMBER_RE.findall(before_prose)
    new_nums = NUMBER_RE.findall(after_prose)
    if old_nums != new_nums:
        # Distinguish reordering (same multiset, different order) from added/removed numbers.
        if sorted(old_nums) == sorted(new_nums):
            findings.append(
                _finding(
                    "VERIFY.NUMBERS_REORDERED",
                    ("U1", "D3"),
                    "error",
                    "draft_spans",
                    {"file": draft_name},
                    f"Numeric sequence reordered (same values, swapped order): before={old_nums} vs after={new_nums}.",
                    (draft_name,),
                    "supplied_fact",
                    "Swapped numbers (e.g., baseline and treatment values reversed) invert the empirical direction.",
                    "Restore the exact order and pairing of numerical values from the source.",
                )
            )
        else:
            findings.append(
                _finding(
                    "VERIFY.NUMBERS_CHANGED",
                    ("U1", "D3"),
                    "warning",
                    "draft_spans",
                    {"file": draft_name},
                    f"Numeric tokens changed relative to baseline: before={old_nums} vs after={new_nums}.",
                    (draft_name,),
                    "supplied_fact",
                    "Reported quantities changed relative to the previous draft; confirm against authoritative sources.",
                    "Verify every changed number against brief.sources or restore the original quantity.",
                )
            )
    return findings


FULL_ENTRY_POINTS = ("full", "main")


def _layer(findings: list[Finding], stages: tuple[str, ...]) -> str:
    rel = [f for f in findings if f.stage in stages]
    if any(f.severity == "error" for f in rel):
        return "failed"
    if any(f.severity == "unverified" for f in rel):
        return "unverified"
    if any(f.severity == "warning" for f in rel):
        return "warning"
    return "passed"


def _plan_identifiers(brief: Brief, plan: Plan) -> set[str]:
    """Identifiers only the brief and plan define, distinctive enough to signal a peek.

    Identifiers without `.` or `_` (such as a section called `results`) are ordinary
    words a blind reader may write, so they are left out.
    """
    ids: set[str] = {brief.brief_id, plan.plan_id}
    ids.update(c.id for c in brief.claims)
    ids.update(s.id for s in brief.sources)
    ids.update(o.id for o in brief.outcomes)
    for r in brief.readers:
        ids.update(r.prior_knowledge)
    for sec in plan.sections:
        ids.add(sec.id)
        for para in sec.paragraphs:
            ids.add(para.id)
            for m in para.moves:
                ids.add(m.id)
                ids.update(x.id for x in m.requires)
                ids.update(x.id for x in m.introduces)
                ids.update(m.provides)
                ids.update(x.id for x in m.assumes)
                ids.update(o.id for o in m.previews + m.asks)
                ids.update(m.resolves)
                ids.update(m.local_context)
    return {i for i in ids if i and ("." in i or "_" in i)}


def _reading_free_text(reading: IndependentReading) -> list[tuple[str, str]]:
    """(field path, text) pairs a blind reader wrote, excluding quotes copied from the draft."""
    out: list[tuple[str, str]] = [("reconstructed_stakes", reading.reconstructed_stakes)]
    out += [(f"reconstructed_main_claims[{i}]", t) for i, t in enumerate(reading.reconstructed_main_claims)]
    out += [(f"reconstructed_objections[{i}]", t) for i, t in enumerate(reading.reconstructed_objections)]
    out += [(f"unknowns[{i}]", t) for i, t in enumerate(reading.unknowns)]
    if reading.transfer_response:
        out.append(("transfer_response", reading.transfer_response))
    for sp in reading.spans:
        base = f"spans[{sp.span_id}]"
        out.append((f"{base}.summary", sp.summary))
        out.append((f"{base}.semantic_assessment.reason", sp.semantic_assessment.reason))
        for name in ("concepts_introduced", "concepts_assumed", "promises_opened", "promises_resolved"):
            out += [(f"{base}.{name}[{i}]", t) for i, t in enumerate(getattr(sp, name))]
        out += [(f"{base}.claims[{i}]", c.statement) for i, c in enumerate(sp.claims)]
        for i, q in enumerate(sp.qualifications):
            out += [(f"{base}.qualifications[{i}].text", q.text), (f"{base}.qualifications[{i}].applies_to", q.applies_to)]
        for i, e in enumerate(sp.evidence):
            for attr in ("quantity", "units", "setting", "population"):
                val = getattr(e, attr)
                if val:
                    out.append((f"{base}.evidence[{i}].{attr}", val))
    for i, rel in enumerate(reading.relations):
        out.append((f"relations[{i}].kind", rel.kind))
    return out


def find_plan_identifier_leaks(brief: Brief, plan: Plan, reading: IndependentReading) -> list[tuple[str, str]]:
    """Return (field path, identifier) pairs where a blind reading uses a brief or plan identifier."""
    ids = _plan_identifiers(brief, plan)
    if not ids:
        return []
    pattern = re.compile(
        r"(?<![\w.])(" + "|".join(re.escape(i) for i in sorted(ids, key=len, reverse=True)) + r")(?![\w])"
    )
    leaks: list[tuple[str, str]] = []
    for path, text in _reading_free_text(reading):
        for m in pattern.finditer(text or ""):
            leaks.append((path, m.group(1)))
    return leaks


def _check_blind_reading(
    brief: Brief,
    plan: Plan,
    draft_bytes: bytes,
    draft_name: str,
    draft_sha: str,
    reading: IndependentReading,
) -> list[Finding]:
    """Checks that need only the draft and the blind reading itself."""
    findings: list[Finding] = []

    if reading.draft_sha256 != draft_sha:
        findings.append(_finding(
            "VERIFY.READING_STALE_DIGEST", ("U1", "U3"), "error", "reading", {"file": draft_name},
            f"Independent reading draft_sha256 ({reading.draft_sha256[:12]}...) does not match current draft ({draft_sha[:12]}...).",
            (draft_name,), "observed_text",
            "The draft was modified after the independent reading was produced.",
            "Re-run the independent reading on the current draft bytes.",
        ))

    if reading.reader_id not in {r.id for r in brief.readers}:
        findings.append(_finding(
            "VERIFY.UNKNOWN_READER", ("E4",), "error", "reading", {"reader_id": reading.reader_id},
            f"Independent reading references unknown reader_id {reading.reader_id!r}.",
            (reading.reader_id,), "observed_text",
            "Reading cannot be checked against the brief's reader profiles.",
            "Use a reader_id declared in brief.readers.",
        ))

    if reading.origin.kind == "simulated_fixture":
        findings.append(_finding(
            "VERIFY.SIMULATED_READING_NOTICE", ("R1",), "advisory", "reading", {"file": draft_name},
            "Independent reading is explicitly marked as `simulated_fixture` (offline development/testing only).",
            (reading.origin.producer,), "observed_text",
            "Simulated observations test verification mechanics, not genuine reader comprehension.",
            "Use a real independent reader (`independent_model` or `human_reader`) before production handoff.",
        ))

    if not reading.origin.blind or not reading.origin.withheld_plan:
        findings.append(_finding(
            "VERIFY.READING_NOT_BLIND", ("R1",), "warning", "reading", {"file": draft_name},
            f"Reading origin indicates blind={reading.origin.blind}, withheld_plan={reading.origin.withheld_plan}.",
            (reading.origin.producer,), "observed_text",
            "A reader given the intended outline or author reasoning may confirm intent rather than observed text.",
            "Re-run reading with the outline, author reasoning, and grading fields withheld.",
        ))

    leaks = find_plan_identifier_leaks(brief, plan, reading)
    if leaks:
        shown = sorted({ident for _p, ident in leaks})
        findings.append(_finding(
            "VERIFY.READING_CONTAINS_PLAN_IDS", ("R1",), "warning", "reading",
            {"file": draft_name, "fields": sorted({p for p, _i in leaks})[:10]},
            f"Blind reading uses brief or plan identifiers it could not have seen: {shown[:10]}.",
            tuple(shown[:10]), "observed_text",
            "A reader that saw the plan may report what the author intended rather than what the text says.",
            "Re-run the reading from `quill reader prompt`, which shows only the draft and the reader's task; "
            "put plan identifiers in the alignment instead.",
        ))

    unassessed: list[str] = []
    resolved = resolve_spans(draft_bytes, reading)
    for span in reading.spans:
        where = resolved[span.span_id]
        rng = where["range"]
        loc = {"span_id": span.span_id, "file": span.file,
               "start_byte": rng[0] if rng else span.start_byte, "end_byte": rng[1] if rng else span.end_byte}
        status = where["status"]
        if status == "invalid_offsets":
            findings.append(_finding(
                "VERIFY.INVALID_SPAN_QUOTE", ("U1", "R1"), "error", "draft_spans", loc,
                f"Observed span {span.span_id!r} failed exact byte/quote check: {where['message']}",
                (span.span_id,), "observed_text",
                "Observation does not match the actual bytes of the draft.",
                "Drop the offsets so Quill locates the quote, or fix them against the current draft file.",
            ))
        elif status == "not_found":
            findings.append(_finding(
                "VERIFY.SPAN_QUOTE_NOT_FOUND", ("U1", "R1"), "error", "draft_spans", loc,
                f"Quote of span {span.span_id!r} does not occur in the draft, even allowing for reflowed whitespace or typeset LaTeX.",
                (span.span_id,), "observed_text",
                "The reader reports a passage the draft does not contain.",
                "Copy the passage verbatim from the current draft.",
            ))
        elif status == "ambiguous":
            findings.append(_finding(
                "VERIFY.SPAN_QUOTE_AMBIGUOUS", ("R1",), "unverified", "draft_spans",
                {**loc, "candidates": [list(c) for c in where["candidates"]]},
                f"Quote of span {span.span_id!r} occurs {len(where['candidates'])} times in the draft.",
                (span.span_id,), "observed_text",
                "Quill cannot tell which of the identical passages the reader means.",
                "Lengthen the quote until it is unique, or set `occurrence` (1-based).",
            ))
        elif status == "occurrence_out_of_range":
            findings.append(_finding(
                "VERIFY.SPAN_QUOTE_AMBIGUOUS", ("R1",), "error", "draft_spans",
                {**loc, "occurrence": span.occurrence, "candidates": [list(c) for c in where["candidates"]]},
                f"Span {span.span_id!r} asks for occurrence {span.occurrence} of a quote found "
                f"{len(where['candidates'])} time(s).",
                (span.span_id,), "observed_text",
                "The observation points at a passage that does not exist.",
                "Correct `occurrence` or lengthen the quote.",
            ))
        elif status == "rendered":
            similarity = max(where.get("similarity") or [0.0])
            findings.append(_finding(
                "VERIFY.SPAN_QUOTE_RENDERED", ("R1",), "advisory", "draft_spans", {**loc, "similarity": similarity},
                f"Quote of span {span.span_id!r} matched the draft source only approximately "
                f"(word similarity {similarity:.2f}; every quoted number matched).",
                (span.span_id,), "observed_text",
                "The reader quoted typeset text: references, citations or LaTeX commands read differently from the source.",
                "No action needed if the located passage is the one meant; quote the source text to match exactly.",
            ))
        elif status == "whitespace":
            findings.append(_finding(
                "VERIFY.SPAN_QUOTE_WHITESPACE_NORMALIZED", ("R1",), "advisory", "draft_spans", loc,
                f"Quote of span {span.span_id!r} matched the draft only after collapsing whitespace.",
                (span.span_id,), "observed_text",
                "Line breaks or spacing in the quote differ from the draft; the words match exactly.",
                "No action needed; copy the passage verbatim to match exactly.",
            ))

        for ci, oc in enumerate(span.claims):
            if not oc.inference_matches_quote or not oc.supported_by_quote:
                findings.append(_finding(
                    "VERIFY.QUOTE_INFERENCE_MISMATCH", ("U1", "A2", "A7"), "error", "reading", {**loc, "claim_index": ci},
                    f"Span {span.span_id!r} draws an inference its own words do not support: {oc.statement!r}.",
                    (span.span_id,), "observed_text",
                    "A quote that exists in the draft does not actually license the claimed inference.",
                    "Revise the drafted prose so the stated inference matches the quoted evidence.",
                ))

        sem = span.semantic_assessment
        if sem.status == "unassessed":
            unassessed.append(span.span_id)
        elif sem.status == "uncertain":
            findings.append(_finding(
                "VERIFY.SEMANTIC_UNCERTAIN", ("E2", "A1"), "unverified", "semantic", loc,
                f"Span {span.span_id!r} semantic assessment is uncertain: {sem.reason or 'no reason supplied'}.",
                (span.span_id,), sem.provenance,
                "Reader could not determine whether the drafted prose substantively delivers its claimed role.",
                "Inspect the span directly or collect a human/independent semantic check.",
            ))
        elif sem.status == "assessed" and sem.substantive is False:
            findings.append(_finding(
                "VERIFY.SEMANTIC_EMPTY_OR_UNSUPPORTED", ("E2", "A2", "A6"), "error", "semantic", loc,
                f"Span {span.span_id!r} carries structural role label(s) {list(span.roles)} but failed semantic assessment: {sem.reason or 'generic or non-substantive prose'}.",
                (span.span_id,), sem.provenance,
                "Prose retains plausible labels (e.g., empty praise or generic wrap-up) without delivering actual meaning.",
                "Replace generic prose with concrete, source-supported reasoning for this role.",
            ))

    if unassessed:
        findings.append(_finding(
            "VERIFY.SEMANTIC_UNASSESSED", ("E2", "A1"), "unverified", "semantic",
            {"file": draft_name, "spans": unassessed},
            f"Span(s) {unassessed} lack a completed semantic assessment. Structural graph checks alone cannot establish prose meaning.",
            tuple(unassessed), "unknown",
            "Structurally valid labels could conceal empty praise or meaningless prose.",
            "Complete semantic_assessment (status='assessed', substantive=true|false) from an independent reader.",
        ))

    if brief.scope.mode not in ("copyedit", "exploratory") and reading.entry_point in ("full", "main", "opening_only"):
        if not reading.reconstructed_stakes.strip():
            findings.append(_finding(
                "VERIFY.STAKES_NOT_RECOVERED", ("A1", "S1"), "error", "reading",
                {"file": draft_name, "entry_point": reading.entry_point},
                "Independent reader recovered no concrete stakes from the draft.",
                (reading.reader_id, reading.entry_point), "observed_text",
                "After reading the opening/draft, the intended reader cannot explain why the question matters.",
                "Make the reader's decision, tension, or cost/gain explicit in the opening.",
            ))
    return findings


def _as_number(v: Any) -> Any:
    if isinstance(v, str):
        try:
            return float(v.strip())
        except ValueError:
            return v
    return v


def _check_alignment(
    brief: Brief,
    plan: Plan,
    draft_sha: str,
    reading: IndependentReading,
    alignment: PlanAlignment,
) -> list[Finding]:
    """Check the comparison step's mapping against the blind reading, the brief and the plan."""
    findings: list[Finding] = []
    moves, parents, _order = _index_plan(plan)
    claims_by_id = {c.id: c for c in brief.claims}
    sources_by_id = {s.id: s for s in brief.sources}
    spans = {s.span_id: s for s in reading.spans}

    def err(rule: str, rules: tuple[str, ...], loc: dict[str, Any], cond: str, path: tuple[str, ...], effect: str, repair: str,
            severity: str = "error", stage: str = "alignment", prov: str = "inferred_alignment") -> None:
        findings.append(_finding(rule, rules, severity, stage, loc, cond, path, prov, effect, repair))

    # 1. Pin the alignment to this exact draft, reading, brief and plan.
    if alignment.draft_sha256 != draft_sha:
        err("VERIFY.ALIGNMENT_STALE_DRAFT", ("U3", "R1"), {"draft_sha256": alignment.draft_sha256},
            "Alignment was produced for different draft bytes.", (alignment.draft_sha256,),
            "Mappings may point at text that no longer exists.", "Re-run the alignment on the current draft and reading.")
    if alignment.reading_digest != reading_digest(reading):
        err("VERIFY.ALIGNMENT_STALE_READING", ("R1",), {"reading_digest": alignment.reading_digest},
            "Alignment does not pin the supplied reading (reading_digest mismatch).", (alignment.reading_digest,),
            "An alignment for another reading could credit observations this reader never made.",
            "Re-run `quill align prompt` with this reading and use the digest it prints.")
    if alignment.brief_id != brief.brief_id or alignment.plan_id != plan.plan_id:
        err("VERIFY.ALIGNMENT_WRONG_PLAN", ("A10",), {"brief_id": alignment.brief_id, "plan_id": alignment.plan_id},
            f"Alignment targets brief {alignment.brief_id!r} / plan {alignment.plan_id!r}, not {brief.brief_id!r} / {plan.plan_id!r}.",
            (alignment.brief_id, alignment.plan_id), "Mappings refer to another plan.", "Align against the current brief and plan.")
    if alignment.origin.kind == "simulated_fixture":
        err("VERIFY.SIMULATED_ALIGNMENT_NOTICE", ("R1",), {"producer": alignment.origin.producer},
            "Alignment is marked `simulated_fixture` (offline development/testing only).", (alignment.origin.producer,),
            "Simulated mappings test verification mechanics, not a real comparison.",
            "Produce the alignment with a comparison model or human reviewer before handoff.", severity="advisory")

    def ref_ok(ref: ObservationRef, field_name: str, where: str) -> bool:
        span = spans.get(ref.span_id)
        if span is None or ref.index >= len(getattr(span, field_name)):
            err("VERIFY.ALIGNMENT_DANGLING_REF", ("R1",), {"where": where, "span_id": ref.span_id, "index": ref.index},
                f"{where} points at spans[{ref.span_id!r}].{field_name}[{ref.index}], which the reading does not contain.",
                (ref.span_id,), "The alignment credits an observation the blind reader never made.",
                "Point at an observation that exists in the reading.")
            return False
        return True

    # 2. Moves: which planned moves the text realizes.
    realized_moves: set[str] = set()
    uncertain_moves: set[str] = set()
    for ma in alignment.moves:
        if ma.move_id not in moves:
            err("VERIFY.ALIGNMENT_UNKNOWN_TARGET", ("A10",), {"move_id": ma.move_id},
                f"Alignment maps to unknown plan move {ma.move_id!r}.", (ma.move_id,),
                "Plan-draft mapping references a nonexistent move.", "Use a move ID from plan.json.")
            continue
        bad = [s for s in ma.span_ids if s not in spans]
        if bad:
            err("VERIFY.ALIGNMENT_DANGLING_REF", ("R1",), {"move_id": ma.move_id, "span_ids": bad},
                f"Move {ma.move_id!r} is mapped to span(s) {bad} absent from the reading.", tuple(bad),
                "The alignment credits text the blind reader did not observe.", "Map the move to observed spans.")
            continue
        if ma.confidence in CONFIDENT_ALIGNMENTS:
            realized_moves.add(ma.move_id)
        elif ma.confidence == "uncertain":
            uncertain_moves.add(ma.move_id)

    if reading.entry_point in FULL_ENTRY_POINTS:
        expected_moves = list(moves)
    else:
        expected_moves = [mid for mid in moves if parents[mid][0].id == reading.entry_point]
    if reading.entry_point != "opening_only":
        for mid in expected_moves:
            if mid in realized_moves:
                continue
            if mid in uncertain_moves:
                err("VERIFY.MOVE_ALIGNMENT_UNCERTAIN", ("A10",), {"move_id": mid},
                    f"Realization of planned move {mid!r} is uncertain.", (mid,),
                    "A planned step may be missing or merged.", "Confirm where the move is realized.", severity="advisory")
            else:
                err("VERIFY.PLANNED_MOVE_NOT_REALIZED", ("A3", "A10"), {"move_id": mid},
                    f"No span in the draft was aligned to planned move {mid!r} ({moves[mid].objective}).", (mid,),
                    "A planned step of the argument may be missing from the draft.",
                    "Write the move, or revise the plan if the draft found a better path.", severity="warning")

    # 3. Claims: which brief claims survive, and which observations are new.
    cited_claims: set[tuple[str, int]] = set()
    cited_main: set[int] = set()
    survived: dict[str, set[str]] = {}
    uncertain_claims: set[str] = set()
    for ca in alignment.claims:
        if ca.claim_id not in claims_by_id:
            err("VERIFY.ALIGNMENT_UNKNOWN_TARGET", ("A10",), {"claim_id": ca.claim_id},
                f"Alignment maps to unknown claim {ca.claim_id!r}.", (ca.claim_id,),
                "Plan-draft mapping references an unknown claim.", "Use a claim ID from brief.json.")
            continue
        refs_ok = [r for r in ca.observed if ref_ok(r, "claims", f"claim alignment {ca.claim_id!r}")]
        idx_ok = []
        for idx in ca.main_claim_indices:
            if idx >= len(reading.reconstructed_main_claims):
                err("VERIFY.ALIGNMENT_DANGLING_REF", ("R1",), {"claim_id": ca.claim_id, "main_claim_index": idx},
                    f"Claim alignment {ca.claim_id!r} points at reconstructed_main_claims[{idx}], which does not exist.",
                    (ca.claim_id,), "The alignment credits a main claim the reader never stated.",
                    "Point at an existing reconstructed main claim.")
            else:
                idx_ok.append(idx)
        cited_claims.update((r.span_id, r.index) for r in refs_ok)
        cited_main.update(idx_ok)
        if ca.confidence in CONFIDENT_ALIGNMENTS and (refs_ok or idx_ok):
            kinds = survived.setdefault(ca.claim_id, set())
            if refs_ok:
                kinds.add("span")
            if idx_ok:
                kinds.add("main")
        elif ca.confidence == "uncertain":
            uncertain_claims.add(ca.claim_id)

    if reading.entry_point in FULL_ENTRY_POINTS:
        for claim in brief.claims:
            if claim.priority != "main":
                continue
            if claim.id not in survived:
                if claim.id in uncertain_claims:
                    err("VERIFY.ESSENTIAL_ALIGNMENT_UNCERTAIN", ("A1", "A10"), {"claim_id": claim.id},
                        f"Alignment for main claim {claim.id!r} is marked uncertain; cannot certify survival.", (claim.id,),
                        "Disputed mapping affects whether a central contribution survives in the draft.",
                        "Resolve the disputed alignment before certifying the draft.", severity="unverified", prov="contested")
                else:
                    err("VERIFY.MAIN_CLAIM_MISSING_IN_DRAFT", ("A1", "A10"), {"claim_id": claim.id},
                        f"Promised main claim {claim.id!r} ({claim.statement}) was not recovered or aligned in the draft.",
                        (claim.id,), "A central planned contribution disappeared during drafting.",
                        "Restore the claim with its supporting evidence in the draft, or revise the brief intentionally.")
            elif "main" not in survived[claim.id]:
                err("VERIFY.MAIN_CLAIM_NOT_RECOVERED_AS_MAIN", ("A1",), {"claim_id": claim.id},
                    f"Main claim {claim.id!r} appears in the draft, but the blind reader did not report it as a main claim.",
                    (claim.id,), "Readers may finish without seeing the central contribution as central.",
                    "Give the claim more prominence in the opening and where its evidence lands.", severity="warning")
        for idx, text in enumerate(reading.reconstructed_main_claims):
            if idx not in cited_main:
                err("VERIFY.READER_MAIN_CLAIM_UNPLANNED", ("A1", "A10"), {"main_claim_index": idx},
                    f"The reader's main claim {text!r} maps to no claim in the brief.", (str(idx),),
                    "Readers take away a central message the brief did not plan; it may be drift or a better contribution.",
                    "Decide whether to revise the draft or deliberately revise the brief.", severity="warning")
    for span in reading.spans:
        for ci, oc in enumerate(span.claims):
            if (span.span_id, ci) not in cited_claims:
                err("VERIFY.UNPLANNED_OBSERVED_CLAIM", ("A10", "U1"), {"span_id": span.span_id, "claim_index": ci},
                    f"Span {span.span_id!r} makes a claim no brief claim covers: {oc.statement!r}.", (span.span_id,),
                    "The draft may assert something the brief never licensed.",
                    "Check the claim against the sources; add it to the brief or remove it.", severity="advisory")

    # 4. Evidence: every number the reader observed must be bound to an authoritative source.
    bound: set[tuple[str, int]] = set()
    for ea in alignment.evidence:
        loc = {"span_id": ea.span_id, "evidence_index": ea.index}
        if not ref_ok(ObservationRef(ea.span_id, ea.index), "evidence", "evidence alignment"):
            continue
        bound.add((ea.span_id, ea.index))
        obs = spans[ea.span_id].evidence[ea.index]
        if ea.confidence == "unmapped":
            err("VERIFY.EVIDENCE_WITHOUT_SOURCE", ("U1", "A2"), loc,
                f"Observed evidence {obs.quantity!r} in span {ea.span_id!r} matches no authoritative source.",
                (ea.span_id,), "The draft reports a quantity the brief's sources do not supply.",
                "Remove the quantity or add its source to the brief.", stage="evidence")
            continue
        if ea.confidence == "uncertain":
            err("VERIFY.EVIDENCE_ALIGNMENT_UNCERTAIN", ("U1",), loc,
                f"Source for observed evidence {obs.quantity!r} in span {ea.span_id!r} is uncertain.", (ea.span_id,),
                "The quantity cannot be checked against its source.", "Resolve which source the quantity reports.",
                severity="unverified", stage="evidence")
            continue
        if ea.claim_id is not None and ea.claim_id not in claims_by_id:
            err("VERIFY.ALIGNMENT_UNKNOWN_TARGET", ("A10",), {**loc, "claim_id": ea.claim_id},
                f"Evidence alignment names unknown claim {ea.claim_id!r}.", (ea.claim_id,),
                "Evidence cannot be checked against the claim's authorized sources.", "Use a claim ID from brief.json.")
            continue
        context = ea.context
        if context is None and ea.claim_id is not None:
            for m in moves.values():
                for rule in m.supports:
                    if rule.claim_id != ea.claim_id:
                        continue
                    for b in rule.source_bindings:
                        if b.source_id == ea.source_id and b.context is not None:
                            context = b.context
        binding = SourceBinding(
            source_id=ea.source_id or "",
            claim_id=ea.claim_id,
            value=_as_number(obs.value),
            baseline=_as_number(obs.baseline),
            direction=obs.direction,
            context=context,
        )
        allowed = claims_by_id[ea.claim_id].allowed_sources if ea.claim_id is not None else None
        _ok, b_findings = check_source_binding(binding, sources_by_id, ea.claim_id, allowed or None, loc, stage="evidence")
        findings.extend(b_findings)
    for span in reading.spans:
        for ei, obs in enumerate(span.evidence):
            if (span.span_id, ei) not in bound:
                err("VERIFY.EVIDENCE_UNALIGNED", ("U1", "D3"), {"span_id": span.span_id, "evidence_index": ei},
                    f"Observed evidence {obs.quantity!r} in span {span.span_id!r} has no alignment to a source.",
                    (span.span_id,), "A reported quantity went unchecked against the sources.",
                    "Align every observed quantity to its source, or mark it unmapped.", severity="unverified", stage="evidence")

    # 5. Qualifications: planned limitations must survive where readers need them.
    planned_quals: dict[tuple[str, str], set[str]] = {}
    for m in moves.values():
        for q in m.qualifies:
            planned_quals.setdefault((q.claim_id, q.qualification), set()).update(q.entry_points)
    realized_quals: set[tuple[str, str]] = set()
    uncertain_quals: set[tuple[str, str]] = set()
    for qa in alignment.qualifications:
        key = (qa.claim_id, qa.qualification)
        if key not in planned_quals:
            err("VERIFY.ALIGNMENT_UNKNOWN_TARGET", ("A8",), {"claim_id": qa.claim_id, "qualification": qa.qualification},
                f"Alignment names qualification {qa.qualification!r} for {qa.claim_id!r}, which the plan does not declare.",
                key, "The mapping cannot be checked against a planned limitation.",
                "Copy the qualification verbatim from plan.json.")
            continue
        refs_ok = [r for r in qa.observed if ref_ok(r, "qualifications", f"qualification alignment {qa.qualification!r}")]
        if qa.confidence in CONFIDENT_ALIGNMENTS and refs_ok:
            realized_quals.add(key)
        elif qa.confidence == "uncertain":
            uncertain_quals.add(key)
    for key, entry_points in planned_quals.items():
        claim_id, text = key
        if reading.entry_point in FULL_ENTRY_POINTS:
            rule, rules = "VERIFY.QUALIFICATION_DROPPED_IN_DRAFT", ("A8", "U1")
            effect = "A material limitation or scope condition disappeared between plan and draft."
        elif reading.entry_point in entry_points:
            rule, rules = "VERIFY.QUALIFICATION_MISSING_IN_STANDALONE_DRAFT", ("A8", "D4")
            effect = "Skimming readers of the standalone display miss a material application-specific warning."
        else:
            continue
        if key in realized_quals:
            continue
        if key in uncertain_quals:
            err("VERIFY.QUALIFICATION_ALIGNMENT_UNCERTAIN", ("A8",), {"claim_id": claim_id, "entry_point": reading.entry_point},
                f"Whether qualification {text!r} survives in {reading.entry_point!r} is uncertain.", key,
                effect, "Confirm the qualification is stated where readers need it.", severity="unverified")
        else:
            err(rule, rules, {"claim_id": claim_id, "entry_point": reading.entry_point},
                f"Planned qualification {text!r} for claim {claim_id!r} was not observed in {reading.entry_point!r}.",
                key, effect, f"State {text!r} where claim {claim_id!r} affects interpretation.", prov="observed_text")
    return findings


def reading_prompt_for(draft_bytes: bytes, brief: Brief, reading: IndependentReading) -> str:
    """The blind prompt `quill reader run` would send for this draft, reader and entry point."""
    return build_blind_reader_prompt(
        draft_bytes.decode("utf-8", errors="strict"), reading.draft_path, sha256_bytes(draft_bytes), brief,
        reader_id=reading.reader_id, entry_point=reading.entry_point,
    )


def alignment_prompt_for(draft_bytes: bytes, brief: Brief, plan: Plan, reading: IndependentReading) -> str:
    """The comparison prompt `quill align run` would send for this draft, plan and reading."""
    return build_alignment_prompt(
        draft_bytes.decode("utf-8", errors="strict"), sha256_bytes(draft_bytes), brief, plan, reading,
    )


def _check_provenance(
    brief: Brief,
    plan: Plan,
    draft_bytes: bytes,
    draft_name: str,
    reading: IndependentReading,
    alignment: PlanAlignment | None,
) -> list[Finding]:
    """Compare run receipts with the prompts Quill would build from the current inputs.

    A receipt whose prompt hash differs means the model was shown something else, such as
    an older plan, a different reader profile, or the plan itself. Stale drafts are already
    reported by the digest checks, so a mismatch is only raised when the draft is current.
    """
    findings: list[Finding] = []
    draft_sha = sha256_bytes(draft_bytes)
    run = reading.origin.run
    if run is not None and reading.draft_sha256 == draft_sha:
        expected = sha256_bytes(reading_prompt_for(draft_bytes, brief, reading).encode("utf-8"))
        if run.prompt_sha256 != expected:
            findings.append(_finding(
                "VERIFY.READING_PROMPT_MISMATCH", ("R1",), "error", "reading", {"file": draft_name},
                "The reading's run receipt names a prompt other than the blind prompt for this draft and reader.",
                (reading.reader_id, reading.entry_point), "observed_text",
                "The reader was shown something other than the blind prompt, so it may not have been blind.",
                "Re-run the reading with `quill reader run` on the current draft and brief.",
            ))
    elif run is None and reading.origin.kind == "independent_model":
        findings.append(_finding(
            "VERIFY.READING_ORIGIN_UNRECORDED", ("R1",), "advisory", "reading", {"file": draft_name},
            "The reading says it came from an independent model but carries no run receipt.",
            (reading.origin.producer,), "unknown",
            "Nothing records what the reader was shown; controlled handoff will not accept it.",
            "Produce model readings with `quill reader run`, which records the prompt it sent.",
        ))
    if alignment is not None:
        arun = alignment.origin.run
        if arun is not None and alignment.draft_sha256 == draft_sha and alignment.reading_digest == reading_digest(reading):
            expected = sha256_bytes(alignment_prompt_for(draft_bytes, brief, plan, reading).encode("utf-8"))
            if arun.prompt_sha256 != expected:
                findings.append(_finding(
                    "VERIFY.ALIGNMENT_PROMPT_MISMATCH", ("R1",), "error", "alignment", {"file": draft_name},
                    "The alignment's run receipt names a prompt other than the comparison prompt for this draft, plan and reading.",
                    (alignment.plan_id,), "observed_text",
                    "The comparer worked from different inputs than the ones being verified.",
                    "Re-run the comparison with `quill align run` on the current inputs.",
                ))
        elif arun is None and alignment.origin.kind == "comparison_model":
            findings.append(_finding(
                "VERIFY.ALIGNMENT_ORIGIN_UNRECORDED", ("R1",), "advisory", "alignment", {"file": draft_name},
                "The alignment says it came from a comparison model but carries no run receipt.",
                (alignment.origin.producer,), "unknown",
                "Nothing records what the comparer was shown; controlled handoff will not accept it.",
                "Produce model alignments with `quill align run`, which records the prompt it sent.",
            ))
    return findings


def _check_reading_and_alignment(
    brief: Brief,
    plan: Plan,
    draft_bytes: bytes,
    draft_name: str,
    draft_sha: str,
    reading: IndependentReading | None,
    alignment: PlanAlignment | None,
) -> tuple[dict[str, str], list[Finding], list[dict[str, str]]]:
    """Algorithm G in two steps: the blind reading alone, then its alignment to the plan."""
    findings: list[Finding] = []
    unavailable: list[dict[str, str]] = []
    required = brief.requirements.require_independent_reading

    if reading is None:
        if required:
            findings.append(_finding(
                "VERIFY.MISSING_INDEPENDENT_READING", ("A1", "U1", "R1"), "unverified", "reading", {"file": draft_name},
                "No independent reading (--observed) supplied; prose meaning and alignment cannot be verified.",
                (draft_name,), "unknown",
                "Structural plan checks alone cannot confirm what a fresh reader recovers from the drafted prose.",
                "Generate a blind reading (`quill reader prompt`) and pass it via `--observed reading.json`.",
            ))
            unavailable.append({"check": "independent_reading", "reason": "no --observed reading supplied"})
            status = "unverified"
        else:
            unavailable.append({"check": "independent_reading", "reason": "not required by brief"})
            status = "not_run"
        if alignment is not None:
            unavailable.append({"check": "alignment", "reason": "an alignment needs the reading it maps"})
        return ({"independent_reading": status, "semantic_assessment": status, "alignment": status},
                findings, unavailable)

    findings.extend(_check_blind_reading(brief, plan, draft_bytes, draft_name, draft_sha, reading))
    provenance = _check_provenance(brief, plan, draft_bytes, draft_name, reading, alignment)
    findings.extend(f for f in provenance if f.stage == "reading")
    layers = {
        "independent_reading": _layer(findings, ("reading",)),
        "semantic_assessment": _layer(findings, ("semantic",)),
    }

    if alignment is None:
        if required:
            findings.append(_finding(
                "VERIFY.MISSING_ALIGNMENT", ("A10", "R1"), "unverified", "alignment", {"file": draft_name},
                "No plan alignment (--alignment) supplied; the blind reading cannot be compared with the plan.",
                (draft_name,), "unknown",
                "Without the comparison step, surviving claims, sources and qualifications are unchecked.",
                "Build the comparison with `quill align prompt` and pass it via `--alignment alignment.json`.",
            ))
            unavailable.append({"check": "alignment", "reason": "no --alignment supplied"})
            layers["alignment"] = "unverified"
        else:
            unavailable.append({"check": "alignment", "reason": "not required by brief"})
            layers["alignment"] = "not_run"
        return layers, findings, unavailable

    a_findings = _check_alignment(brief, plan, draft_sha, reading, alignment)
    a_findings += [f for f in provenance if f.stage == "alignment"]
    findings.extend(a_findings)
    layers["alignment"] = _layer(a_findings, ("alignment", "evidence"))
    return layers, findings, unavailable


def verify_draft(
    draft_bytes: bytes,
    draft_name: str,
    brief: Brief,
    plan: Plan,
    *,
    reading: IndependentReading | None = None,
    alignment: PlanAlignment | None = None,
    against_bytes: bytes | None = None,
    fmt: str = "auto",
    brief_sha256: str | None = None,
    plan_sha256: str | None = None,
    reading_sha256: str | None = None,
    alignment_sha256: str | None = None,
    exceptions: tuple[ApprovedException, ...] = (),
) -> VerificationRecord:
    """Run full verification over a draft file, its brief and plan, a blind reading, and its alignment.

    Exit code precedence:
      1 = any demonstrated hard violation (blocking error) not waived by a valid matching exception
      2 = incomplete/unverified required assessment or unparseable format (never downgraded to 0!)
      0 = all required stages verified and passed
    """
    draft_sha = sha256_bytes(draft_bytes)
    b_sha = brief_sha256 or sha256_json(brief.to_dict())
    p_sha = plan_sha256 or sha256_json(plan.to_dict())
    r_sha = reading_sha256 or (sha256_json(reading.to_dict()) if reading is not None else None)
    a_sha = alignment_sha256 or (sha256_json(alignment.to_dict()) if alignment is not None else None)

    try:
        draft_text = draft_bytes.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        err = _finding(
            "VERIFY.INVALID_UTF8",
            ("U1",),
            "error",
            "input",
            {"file": draft_name},
            f"Draft is not valid UTF-8: {exc}",
            (draft_name,),
            "observed_text",
            "Exact byte-range verification requires valid UTF-8.",
            "Re-encode the manuscript file as UTF-8.",
        )
        return VerificationRecord(
            schema_version=SCHEMA_VERSION,
            record_kind="verification_certificate",
            stage="draft_verify",
            status="failed",
            exit_code=2,
            inputs={"draft_path": draft_name, "draft_sha256": draft_sha, "quill_version": __version__},
            checks_run=("utf8_decode",),
            checks_unavailable=({"check": "all", "reason": "draft is not valid UTF-8"},),
            layers={"input_validation": "failed"},
            findings=(err,),
        )

    detected_fmt = fmt
    if detected_fmt == "auto":
        detected_fmt = "latex" if is_latex(Path(draft_name), draft_text) else "markdown"

    # Stage 1: Plan verification.
    plan_record = check_plan(brief, plan, brief_sha256=b_sha, plan_sha256=p_sha)
    findings: list[Finding] = list(plan_record.findings)
    checks_run: list[str] = list(plan_record.checks_run)
    checks_unavailable: list[dict[str, str]] = []
    layers: dict[str, str] = {
        k: v for k, v in plan_record.layers.items() if k not in ("draft_verification", "independent_reading")
    }

    # Stage 2: Format parse safety (LaTeX/Markdown).
    checks_run.append("format_parse")
    parse_ok, parse_issues = check_format_parse_safety(draft_text, detected_fmt)
    if not parse_ok:
        layers["format_parse"] = "unverified"
        for issue in parse_issues:
            findings.append(
                _finding(
                    "VERIFY.FORMAT_PARSE_UNAVAILABLE",
                    ("U1", "S2"),
                    "unverified",
                    "draft_spans",
                    {"file": draft_name, "format": detected_fmt},
                    f"Cannot safely parse {detected_fmt} structure: {issue}. Affected prose checks marked unavailable.",
                    (draft_name,),
                    "observed_text",
                    "Commands, math, or code blocks cannot be separated safely from prose.",
                    "Fix unbalanced environments or code fences before rerunning verification.",
                )
            )
            checks_unavailable.append({"check": "prose_candidates", "reason": issue})
    else:
        layers["format_parse"] = "passed"

    # Stage 3: Protected spans & exact byte/line scope & ordered numeric fidelity.
    checks_run.append("protected_spans")
    prot_findings = check_protected_ranges(draft_bytes, draft_name, brief.scope.protected_ranges)
    findings.extend(prot_findings)

    scope_findings: list[Finding] = []
    num_findings: list[Finding] = []
    if against_bytes is not None:
        checks_run.append("scope_and_numeric_diff")
        scope_findings = check_exact_line_and_byte_scope(
            against_bytes, draft_bytes, draft_name, brief.scope.authorized_spans, brief.scope.mode
        )
        findings.extend(scope_findings)
        if parse_ok:
            before_text = against_bytes.decode("utf-8", errors="strict")
            num_findings = check_ordered_numeric_fidelity(
                before_text, draft_text, draft_name, detected_fmt == "latex"
            )
            findings.extend(num_findings)

    # Style candidates (advisory signals, never a score; skipped cleanly if parse unsafe).
    style_hits: list[dict[str, Any]] = []
    if parse_ok:
        checks_run.append("style_candidates")
        style_hits = style_candidates(draft_text, latex=(detected_fmt == "latex"))
        for hit in style_hits:
            findings.append(
                _finding(
                    f"STYLE.{hit['rule']}",
                    (hit["rule"],),
                    "advisory",
                    "draft_spans",
                    {"file": draft_name, "line": hit["line"]},
                    f"Style candidate ({hit['name']}): {hit['match']!r}",
                    (draft_name,),
                    "observed_text",
                    "Candidate editorial pattern; judge in context rather than deleting mechanically.",
                    f"Review line {hit['line']} against checklist rule {hit['rule']}.",
                )
            )

    # Check hard document word limits on actual prose words (if set explicitly in brief).
    if parse_ok and (brief.requirements.max_words is not None or brief.requirements.min_words is not None):
        prose_words = len(mask(draft_text, detected_fmt == "latex").split())
        if brief.requirements.max_words is not None and prose_words > brief.requirements.max_words:
            findings.append(
                _finding(
                    "VERIFY.HARD_WORD_LIMIT_EXCEEDED",
                    ("A9",),
                    "error",
                    "draft_spans",
                    {"file": draft_name},
                    f"Draft prose word count ({prose_words}) exceeds explicit max_words ({brief.requirements.max_words}).",
                    (draft_name,),
                    "author_decision",
                    "Draft exceeds an explicit author/venue length limit.",
                    "Tighten prose or relocate secondary detail.",
                )
            )
        if brief.requirements.min_words is not None and prose_words < brief.requirements.min_words:
            findings.append(
                _finding(
                    "VERIFY.HARD_WORD_LIMIT_BELOW_MIN",
                    ("A9",),
                    "error",
                    "draft_spans",
                    {"file": draft_name},
                    f"Draft prose word count ({prose_words}) is below explicit min_words ({brief.requirements.min_words}).",
                    (draft_name,),
                    "author_decision",
                    "Draft falls below explicit minimum length.",
                    "Develop missing explanation or confirm the requirement.",
                )
            )

    draft_span_issues = prot_findings + scope_findings + num_findings
    layers["protected_spans"] = (
        "failed" if any(f.severity == "error" for f in draft_span_issues)
        else ("warning" if any(f.severity == "warning" for f in draft_span_issues) else "passed")
    )

    # Stage 4: Blind reading, then its alignment to the plan (Algorithm G).
    checks_run.extend(["independent_reading", "semantic_assessment", "alignment"])
    r_layers, r_findings, r_unavail = _check_reading_and_alignment(
        brief, plan, draft_bytes, draft_name, draft_sha, reading, alignment
    )
    layers.update(r_layers)
    findings.extend(r_findings)
    checks_unavailable.extend(r_unavail)

    # Apply explicit auditable author-approved exceptions (only when target_digest matches exact draft or brief digest!).
    active_exceptions: list[ApprovedException] = []
    waived_rule_ids: set[str] = set()
    valid_digests = {draft_sha, b_sha, p_sha}
    for exc in exceptions:
        if exc.target_digest in valid_digests:
            active_exceptions.append(exc)
            waived_rule_ids.add(exc.rule_id)

    effective_findings: list[Finding] = []
    for f in findings:
        if f.rule_id in waived_rule_ids and f.severity in ("error", "unverified"):
            effective_findings.append(
                _finding(
                    f.rule_id,
                    f.checklist_rules,
                    "advisory",
                    f.stage,
                    f.location,
                    f"[AUTHOR-APPROVED EXCEPTION] {f.failed_condition}",
                    f.evidence_path,
                    "author_decision",
                    f.reader_effect,
                    "Waived by recorded author exception for this exact digest.",
                )
            )
        else:
            effective_findings.append(f)

    has_error = any(f.severity == "error" for f in effective_findings)
    has_unverified = any(f.severity == "unverified" for f in effective_findings)
    if has_error:
        status, exit_code = "failed", 1
    elif has_unverified:
        status, exit_code = "incomplete", 2
    else:
        status, exit_code = "passed", 0

    return VerificationRecord(
        schema_version=SCHEMA_VERSION,
        record_kind="verification_certificate",
        stage="draft_verify",
        status=status,
        exit_code=exit_code,
        inputs={
            "draft_path": draft_name,
            "draft_sha256": draft_sha,
            "format": detected_fmt,
            "brief_id": brief.brief_id,
            "brief_revision": brief.revision,
            "brief_sha256": b_sha,
            "plan_id": plan.plan_id,
            "plan_sha256": p_sha,
            "reading_sha256": r_sha,
            "reading_origin": reading.origin.kind if reading is not None else None,
            "reading_digest": reading_digest(reading) if reading is not None else None,
            "alignment_sha256": a_sha,
            "alignment_origin": alignment.origin.kind if alignment is not None else None,
            "policy_version": brief.requirements.policy_version,
            "quill_version": __version__,
        },
        checks_run=tuple(checks_run),
        checks_unavailable=tuple(checks_unavailable),
        layers=layers,
        findings=tuple(effective_findings),
        summary={
            "style_candidates_count": len(style_hits),
            "resolved_spans": {
                sid: {"method": r["status"], "start_byte": r["range"][0], "end_byte": r["range"][1]}
                for sid, r in (resolve_spans(draft_bytes, reading).items() if reading is not None else ())
                if r["range"] is not None
            },
            "counts": {
                "error": sum(1 for f in effective_findings if f.severity == "error"),
                "unverified": sum(1 for f in effective_findings if f.severity == "unverified"),
                "warning": sum(1 for f in effective_findings if f.severity == "warning"),
                "advisory": sum(1 for f in effective_findings if f.severity == "advisory"),
            },
        },
        exceptions=tuple(active_exceptions),
    )


def build_blind_reader_prompt(
    draft_text: str,
    draft_path: str,
    draft_sha256: str,
    brief: Brief,
    *,
    reader_id: str | None = None,
    entry_point: str = "full",
) -> str:
    """Construct a blind reconstruction prompt withholding the plan, author reasoning, and transfer answers.

    Safe for any model or human reader: exposes only the target reader persona,
    task, and exact draft text (or opening-only excerpt if supplied). The reader
    describes what the text says in its own words; it never sees or uses brief or
    plan identifiers. A separate alignment step (`quill align prompt`) maps the
    observations to the plan.
    """
    reader = next((r for r in brief.readers if r.id == reader_id), brief.readers[0])
    skeleton = {
        "schema_version": SCHEMA_VERSION,
        "draft_path": draft_path,
        "draft_sha256": draft_sha256,
        "reader_id": reader.id,
        "entry_point": entry_point,
        "origin": {"kind": "independent_model", "blind": True, "withheld_plan": True,
                   "producer": "<model or person>", "recorded_at": "<ISO 8601 time>"},
        "reconstructed_stakes": "<why this reader should care, in your words>",
        "reconstructed_main_claims": ["<the main claim as you understood it>"],
        "reconstructed_objections": [],
        "unknowns": [],
        "spans": [{
            "span_id": "s1", "file": draft_path, "quote": "<the passage, copied verbatim>",
            "roles": ["evidence"], "summary": "<what this passage does>",
            "claims": [{"statement": "<claim in your words>", "supported_by_quote": True, "inference_matches_quote": True}],
            "evidence": [{"quantity": "<what is measured>", "baseline": 0.0, "value": 0.0, "units": "<units>",
                          "direction": "decrease", "setting": "<setting>", "population": "<population>"}],
            "qualifications": [{"text": "<limitation as stated>", "applies_to": "<which claim or result>"}],
            "semantic_assessment": {"status": "assessed", "substantive": True, "reason": "<why>"},
        }],
    }
    return (
        "You are an independent blind reader evaluating an academic draft.\n"
        "You are intentionally NOT shown the author's outline, reasoning, or expected answers.\n\n"
        f"Reader role: {reader.name} (reader_id: {reader.id})\n"
        f"Your task: {reader.task}\n"
        f"Entry point: {entry_point}\n"
        f"Draft file: {draft_path} (sha256: {draft_sha256})\n\n"
        "Return ONLY valid JSON for a Quill blind reading (schema v1.0; `quill plan schema --kind reading`).\n"
        "- Recover `reconstructed_stakes`, `reconstructed_main_claims`, `reconstructed_objections`, and `unknowns` from the text alone.\n"
        "- Split the draft into the passages that do distinct work. For each, copy the passage verbatim into `quote` "
        "(Quill locates it in the file; do not compute offsets), and give its `roles` and a plain-language `summary`. "
        "If the same text appears more than once, set `occurrence` (1 for the first).\n"
        f"- Roles come from: {', '.join(sorted(MOVE_ROLES))}. A passage may have several.\n"
        "- Record in your own words the `claims` a passage makes, every quantitative result in `evidence` "
        "(numbers exactly as written, with units, setting and population; "
        f"`direction` one of {', '.join(sorted(DIRECTIONS))}), and any limitation in `qualifications`.\n"
        "- Set `inference_matches_quote` to false when the passage draws a conclusion its own words do not support.\n"
        "- Give each passage a genuine `semantic_assessment`, judged against the passage's own role. "
        "A caption that says what its display shows, or a transition or signpost that tells the reader "
        "what comes next and why, is substantive when it does that job accurately, even without a claim of its own. "
        "Set `substantive` to false only when the words fail their role: generic praise, an empty wrap-up, "
        "filler, or a role the passage names but does not deliver.\n"
        "- You have no outline, so you have no identifiers for claims, sources or sections: describe, do not label.\n"
        "- Do not invent support, mechanisms, or context absent from the draft.\n\n"
        "Shape (illustrative values):\n"
        f"{json.dumps(skeleton, indent=2, ensure_ascii=False)}\n\n"
        "--- DRAFT BEGIN ---\n"
        f"{draft_text}\n"
        "--- DRAFT END ---\n"
    )


def build_alignment_prompt(
    draft_text: str,
    draft_sha256: str,
    brief: Brief,
    plan: Plan,
    reading: IndependentReading,
) -> str:
    """Construct the comparison-step prompt: map a finished blind reading onto the brief and plan.

    The comparer sees the plan, so it must run after the reading and must not change it.
    `quill verify` checks every mapping against the reading it pins: numbers, directions
    and quotes are always the blind reader's, never the comparer's.
    """
    moves, parents, _order = _index_plan(plan)
    plan_view = [
        {
            "move_id": mid,
            "section": parents[mid][0].id,
            "objective": m.objective,
            "roles": list(m.roles),
            "claims": list(m.claims),
            "qualifications": [{"claim_id": q.claim_id, "qualification": q.qualification} for q in m.qualifies],
        }
        for mid, m in moves.items()
    ]
    brief_view = {
        "claims": [{"claim_id": c.id, "priority": c.priority, "statement": c.statement,
                    "allowed_sources": list(c.allowed_sources)} for c in brief.claims],
        "sources": [{"source_id": s.id, "quantity": s.quantity, "units": s.units, "setting": s.setting,
                     "population": s.population} for s in brief.sources],
    }
    skeleton = {
        "schema_version": SCHEMA_VERSION,
        "draft_sha256": draft_sha256,
        "reading_digest": reading_digest(reading),
        "brief_id": brief.brief_id,
        "plan_id": plan.plan_id,
        "origin": {"kind": "comparison_model", "producer": "<model or person>", "recorded_at": "<ISO 8601 time>"},
        "moves": [{"move_id": "<move_id>", "span_ids": ["s1"], "confidence": "aligned", "reason": "<why>"}],
        "claims": [{"claim_id": "<claim_id>", "confidence": "aligned", "observed": [{"span_id": "s1", "index": 0}],
                    "main_claim_indices": [0], "reason": "<why>"}],
        "evidence": [{"span_id": "s1", "index": 0, "confidence": "exact", "claim_id": "<claim_id>",
                      "source_id": "<source_id>", "reason": "<why>"}],
        "qualifications": [{"claim_id": "<claim_id>", "qualification": "<verbatim from the plan>",
                            "confidence": "aligned", "observed": [{"span_id": "s1", "index": 0}]}],
    }
    return (
        "You are comparing an independent blind reading of an academic draft with the author's plan.\n"
        "The blind reader never saw the plan. Map what the reader observed onto planned items; do not edit the reading.\n\n"
        "Return ONLY valid JSON for a Quill plan alignment (schema v1.0; `quill plan schema --kind alignment`).\n"
        "- `moves`: for each planned move, the span_ids that realize it. Merges and splits are fine.\n"
        "- `claims`: for each brief claim, the observed claims (`spans[].claims[index]`) and the reader's "
        "`reconstructed_main_claims` indices that express it.\n"
        "- `evidence`: one entry for EVERY observed quantity (`spans[].evidence[index]`), naming the source it reports "
        "and the claim it supports. If no source supplies it, set confidence `unmapped` and omit source_id.\n"
        "- `qualifications`: for each planned qualification (copy claim_id and text verbatim from the plan), "
        "the observed qualifications (`spans[].qualifications[index]`) that state it.\n"
        "- Confidence: `exact` or `aligned` for a clear match, `alternative` for a different but valid realization, "
        "`uncertain` when you cannot tell, `unmapped` when nothing in the reading matches. Never stretch a mapping "
        "to make a check pass: an honest `uncertain` or `unmapped` is the useful answer.\n"
        "- Values and directions are checked against the sources from the reading itself, so do not restate them.\n\n"
        f"Brief:\n{json.dumps(brief_view, indent=2, ensure_ascii=False)}\n\n"
        f"Plan moves:\n{json.dumps(plan_view, indent=2, ensure_ascii=False)}\n\n"
        f"Blind reading (reading_digest {reading_digest(reading)}):\n"
        f"{json.dumps(reading.to_dict(), indent=2, ensure_ascii=False)}\n\n"
        "Shape (illustrative values):\n"
        f"{json.dumps(skeleton, indent=2, ensure_ascii=False)}\n\n"
        "--- DRAFT BEGIN ---\n"
        f"{draft_text}\n"
        "--- DRAFT END ---\n"
    )
