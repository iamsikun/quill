"""Deterministic argument-plan verifier (Algorithms A-F) and dependency analysis.

Pure functions over typed `Brief` and `Plan` contracts. Performs no network calls,
no model calls, and no file I/O. Separates reading order, order-independent support
grounding (least fixed point), rhetorical purpose, obligation tracking, role-specific
invariants, counterfactual sensitivity, and reverse-dependency invalidation.
"""
from __future__ import annotations

from collections import deque
from dataclasses import replace
from typing import Any

from . import __version__
from .contracts import (
    Brief,
    Finding,
    MoveNode,
    ObligationOpen,
    ParagraphNode,
    Plan,
    ReadingPath,
    SCHEMA_VERSION,
    SectionNode,
    SourceBinding,
    SourceSpec,
    STATUS_RANK,
    SupportRule,
    VerificationRecord,
    sha256_json,
)


def _index_plan(plan: Plan) -> tuple[
    dict[str, MoveNode],
    dict[str, tuple[SectionNode, ParagraphNode, int, int]],
    list[str],
]:
    moves: dict[str, MoveNode] = {}
    parents: dict[str, tuple[SectionNode, ParagraphNode, int, int]] = {}
    order: list[str] = []
    for s_idx, sec in enumerate(plan.sections):
        for p_idx, para in enumerate(sec.paragraphs):
            for move in para.moves:
                moves[move.id] = move
                parents[move.id] = (sec, para, s_idx, p_idx)
                order.append(move.id)
    return moves, parents, order


def _derive_reading_paths(brief: Brief, plan: Plan) -> list[ReadingPath]:
    if plan.reading_paths:
        return list(plan.reading_paths)
    derived: list[ReadingPath] = []
    for reader in brief.readers:
        body_moves: list[str] = []
        for sec in plan.sections:
            if sec.independent_entry:
                continue
            if sec.reader_ids and reader.id not in sec.reader_ids:
                continue
            for para in sec.paragraphs:
                for move in para.moves:
                    body_moves.append(move.id)
        if body_moves:
            derived.append(
                ReadingPath(
                    id=f"main:{reader.id}",
                    reader_id=reader.id,
                    entry_point="main",
                    move_ids=tuple(body_moves),
                    independent=False,
                )
            )
        for sec in plan.sections:
            if not sec.independent_entry:
                continue
            if sec.reader_ids and reader.id not in sec.reader_ids:
                continue
            sec_moves = tuple(m.id for p in sec.paragraphs for m in p.moves)
            if sec_moves:
                derived.append(
                    ReadingPath(
                        id=f"independent:{sec.id}:{reader.id}",
                        reader_id=reader.id,
                        entry_point=sec.id,
                        move_ids=sec_moves,
                        independent=True,
                    )
                )
    return derived


def _finding(
    rule_id: str,
    checklist_rules: tuple[str, ...],
    severity: str,
    stage: str,
    location: dict[str, Any],
    failed_condition: str,
    evidence_path: tuple[str, ...],
    assumption_provenance: str,
    reader_effect: str,
    possible_repair: str,
) -> Finding:
    return Finding(
        rule_id=rule_id,
        checklist_rules=checklist_rules,
        severity=severity,
        stage=stage,
        location=location,
        failed_condition=failed_condition,
        evidence_path=evidence_path,
        assumption_provenance=assumption_provenance,
        reader_effect=reader_effect,
        possible_repair=possible_repair,
    )


def _norm_val(v: Any) -> str:
    if isinstance(v, (int, float)):
        return f"{float(v):.10g}"
    return str(v).strip()


def check_source_binding(
    binding: SourceBinding,
    sources_by_id: dict[str, SourceSpec],
    claim_id: str | None,
    allowed_sources: tuple[str, ...] | None,
    location: dict[str, Any],
    stage: str = "plan",
) -> tuple[bool, list[Finding]]:
    """Validate one claim-to-source binding against authoritative structured SourceSpec."""
    findings: list[Finding] = []
    src = sources_by_id.get(binding.source_id)
    if src is None:
        findings.append(
            _finding(
                "PLAN.UNKNOWN_SOURCE",
                ("U1", "A2"),
                "error",
                stage,
                location,
                f"Binding references unknown source_id {binding.source_id!r}.",
                (binding.source_id,),
                "supplied_fact",
                "Claim cites an unverified or nonexistent source record.",
                f"Register {binding.source_id!r} in brief.sources or correct the source_id.",
            )
        )
        return False, findings

    if allowed_sources and binding.source_id not in allowed_sources:
        findings.append(
            _finding(
                "PLAN.UNAUTHORIZED_SOURCE",
                ("U1", "A2"),
                "error",
                stage,
                location,
                f"Source {binding.source_id!r} is not in allowed_sources for claim {claim_id!r}.",
                (claim_id or "", binding.source_id),
                "supplied_fact",
                "Evidence attached to a claim does not match its authorized source set.",
                f"Bind one of {list(allowed_sources)} or update brief.claims.",
            )
        )
        return False, findings

    if not src.accessible:
        findings.append(
            _finding(
                "VERIFY.SOURCE_INACCESSIBLE",
                ("U1", "D6"),
                "unverified",
                stage,
                location,
                f"Source {binding.source_id!r} is marked inaccessible; support cannot be verified.",
                (binding.source_id, src.locator),
                "unknown",
                "Support cannot be confirmed from available files (absence of access does not prove absence of analysis).",
                f"Provide access to {src.locator!r} or keep the claim explicitly marked unverified.",
            )
        )
        return False, findings

    mismatches: list[str] = []
    for attr in ("quantity", "units", "direction", "setting", "population", "aggregation"):
        b_val = getattr(binding, attr)
        s_val = getattr(src, attr)
        if b_val is not None and s_val is not None and str(b_val).strip().lower() != str(s_val).strip().lower():
            mismatches.append(f"{attr}: bound={b_val!r} vs source={s_val!r}")
    for attr in ("value", "baseline"):
        b_val = getattr(binding, attr)
        s_val = getattr(src, attr)
        if b_val is not None and s_val is not None and _norm_val(b_val) != _norm_val(s_val):
            mismatches.append(f"{attr}: bound={b_val!r} vs source={s_val!r}")

    if mismatches:
        findings.append(
            _finding(
                "PLAN.SOURCE_BINDING_MISMATCH",
                ("U1", "D3", "S3"),
                "error",
                stage,
                location,
                f"Binding to source {binding.source_id!r} mismatches authoritative data: {'; '.join(mismatches)}.",
                (claim_id or "", binding.source_id),
                src.provenance,
                "Reader would receive a swapped row, wrong value, wrong direction, or mismatched metric/units.",
                "Align the bound quantity, value, baseline, units, and direction with brief.sources.",
            )
        )
        return False, findings

    if src.permitted_contexts and binding.context is not None and binding.context not in src.permitted_contexts:
        findings.append(
            _finding(
                "PLAN.CONTEXT_MISMATCH",
                ("U1", "A7"),
                "error",
                stage,
                location,
                f"Context {binding.context!r} is outside permitted_contexts {list(src.permitted_contexts)} for {binding.source_id!r}.",
                (binding.source_id, binding.context),
                src.provenance,
                "Source evidence is applied outside the regime or setting where it is valid.",
                f"Restrict use to {list(src.permitted_contexts)} or qualify the claim.",
            )
        )
        return False, findings

    return True, findings


def _check_support_fixed_point(
    brief: Brief,
    plan: Plan,
    moves: dict[str, MoveNode],
    parents: dict[str, tuple[SectionNode, ParagraphNode, int, int]],
    paths: list[ReadingPath],
) -> tuple[set[str], set[str], set[str], list[Finding]]:
    """Algorithm D: Order-independent least fixed point for claim grounding."""
    findings: list[Finding] = []
    sources_by_id = {s.id: s for s in brief.sources}
    claims_by_id = {c.id: c for c in brief.claims}

    # Explicit cross-path links authorized in reading paths (from_move -> to_move).
    authorized_from_moves: set[str] = set()
    for rp in paths:
        for link in rp.authorized_links:
            authorized_from_moves.add(link.from_move)

    # Collect support rules per claim.
    rules_by_claim: dict[str, list[tuple[MoveNode, SectionNode, SupportRule]]] = {}
    body_asserted_claims: set[str] = set()
    all_asserted_claims: set[str] = set()

    for move in moves.values():
        sec, _para, _si, _pi = parents[move.id]
        for cid in move.claims:
            all_asserted_claims.add(cid)
            if not sec.independent_entry:
                body_asserted_claims.add(cid)
            if cid not in claims_by_id:
                findings.append(
                    _finding(
                        "PLAN.DANGLING_CLAIM",
                        ("U1", "A1"),
                        "error",
                        "plan",
                        {"move_id": move.id, "section_id": sec.id},
                        f"Move references undeclared claim_id {cid!r}.",
                        (move.id, cid),
                        "author_decision",
                        "Plan asserts a claim not tracked in the brief.",
                        f"Declare {cid!r} in brief.claims or fix the claim reference.",
                    )
                )
        for rule in move.supports:
            all_asserted_claims.add(rule.claim_id)
            if not sec.independent_entry:
                body_asserted_claims.add(rule.claim_id)
            if rule.claim_id not in claims_by_id:
                findings.append(
                    _finding(
                        "PLAN.DANGLING_CLAIM",
                        ("U1", "A2"),
                        "error",
                        "plan",
                        {"move_id": move.id, "section_id": sec.id},
                        f"Support rule references undeclared claim_id {rule.claim_id!r}.",
                        (move.id, rule.claim_id),
                        "author_decision",
                        "Support targets an unknown claim.",
                        f"Declare {rule.claim_id!r} in brief.claims.",
                    )
                )
            rules_by_claim.setdefault(rule.claim_id, []).append((move, sec, rule))

    # Validate each binding and record valid grounded sources & rules.
    grounded: set[str] = set()
    inaccessible_blocked_claims: set[str] = set()
    caption_only_blocked_claims: set[str] = set()
    summary_only_claims: set[str] = set()
    valid_rules: list[tuple[str, tuple[str, ...], str]] = []  # (claim_id, and_premises, move_id)

    # Also validate explicit qualifications attached across the plan for source qualification coverage.
    plan_quals_by_claim: dict[str, set[str]] = {}
    for move in moves.values():
        for q in move.qualifies:
            plan_quals_by_claim.setdefault(q.claim_id, set()).add(q.qualification.lower())

    for cid, entries in rules_by_claim.items():
        claim_spec = claims_by_id.get(cid)
        allowed_src = claim_spec.allowed_sources if claim_spec else None
        has_non_summary = False
        has_body_or_linked_support = False
        has_caption_support = False

        for move, sec, rule in entries:
            loc = {"move_id": move.id, "section_id": sec.id, "claim_id": cid}
            if rule.ground_type == "summary":
                continue
            has_non_summary = True

            # Check if citation sits only in an independent caption without explicit link to body.
            in_caption_only = sec.independent_entry and cid in body_asserted_claims
            explicitly_linked = (
                move.id in authorized_from_moves
                or any(b.explicit_link_from is not None for b in rule.source_bindings)
            )
            if in_caption_only and not explicitly_linked:
                has_caption_support = True
                continue
            has_body_or_linked_support = True

            rule_ok = True
            rule_inaccessible = False
            bound_sources: list[str] = []
            for binding in rule.source_bindings:
                ok, b_findings = check_source_binding(
                    binding, sources_by_id, cid, allowed_src, loc, stage="plan"
                )
                findings.extend(b_findings)
                if not ok:
                    rule_ok = False
                    if any(f.rule_id == "VERIFY.SOURCE_INACCESSIBLE" for f in b_findings):
                        rule_inaccessible = True
                else:
                    src = sources_by_id[binding.source_id]
                    # Check missing source qualifications if binding specifies qualifications or claim lacks them.
                    if src.qualifications:
                        covered = {q.lower() for q in binding.qualifications} | plan_quals_by_claim.get(cid, set())
                        if claim_spec:
                            covered |= {c.lower() for c in claim_spec.conditions}
                        missing_q = [q for q in src.qualifications if q.lower() not in covered]
                        if missing_q:
                            findings.append(
                                _finding(
                                    "PLAN.MISSING_SOURCE_QUALIFICATION",
                                    ("U1", "A8"),
                                    "error",
                                    "plan",
                                    loc,
                                    f"Binding to {binding.source_id!r} omits required source qualification(s): {missing_q}.",
                                    (cid, binding.source_id),
                                    src.provenance,
                                    "Reader would not see a qualification required to interpret the evidence.",
                                    "Attach the qualification to the binding, claim conditions, or a qualification move.",
                                )
                            )
                            rule_ok = False
                            continue
                    grounded.add(binding.source_id)
                    bound_sources.append(binding.source_id)

            # Check requires_all references (could be source IDs or premise claim IDs).
            premises: list[str] = []
            for prem in rule.requires_all:
                if prem in sources_by_id:
                    src = sources_by_id[prem]
                    if allowed_src and prem not in allowed_src:
                        findings.append(
                            _finding(
                                "PLAN.UNAUTHORIZED_SOURCE",
                                ("U1", "A2"),
                                "error",
                                "plan",
                                loc,
                                f"Premise source {prem!r} is not authorized for claim {cid!r}.",
                                (cid, prem),
                                "supplied_fact",
                                "Claim relies on an unauthorized source.",
                                f"Use one of {list(allowed_src)}.",
                            )
                        )
                        rule_ok = False
                    elif not src.accessible:
                        rule_inaccessible = True
                        rule_ok = False
                    else:
                        grounded.add(prem)
                        premises.append(prem)
                elif prem in claims_by_id:
                    premises.append(prem)
                else:
                    findings.append(
                        _finding(
                            "PLAN.UNKNOWN_SOURCE",
                            ("U1", "A2"),
                            "error",
                            "plan",
                            loc,
                            f"Support premise {prem!r} is neither a declared source nor a declared claim.",
                            (cid, prem),
                            "supplied_fact",
                            "Claim depends on an undeclared source or premise.",
                            f"Declare {prem!r} in brief.sources or brief.claims.",
                        )
                    )
                    rule_ok = False

            if rule_inaccessible:
                inaccessible_blocked_claims.add(cid)

            if rule_ok and (premises or bound_sources):
                valid_rules.append((cid, tuple(premises + bound_sources), move.id))

        if entries and not has_non_summary:
            summary_only_claims.add(cid)
        if has_caption_support and not has_body_or_linked_support:
            caption_only_blocked_claims.add(cid)
            findings.append(
                _finding(
                    "PLAN.CAPTION_ONLY_SUPPORT",
                    ("A2", "D4"),
                    "error",
                    "plan",
                    {"claim_id": cid},
                    f"Support for body claim {cid!r} appears only in an independent caption/display without an explicit link.",
                    (cid,),
                    "author_decision",
                    "Body text makes a claim whose citation was moved into a standalone caption without connecting it to the argument.",
                    "Move the support binding into the body argument or add an authorized explicit link.",
                )
            )

    # Least fixed point iteration.
    changed = True
    while changed:
        changed = False
        for cid, and_premises, _mid in valid_rules:
            if cid in grounded:
                continue
            if all(p in grounded for p in and_premises):
                grounded.add(cid)
                changed = True

    # Propagate inaccessible-source blockage transitively so derived claims are marked
    # `unverified` (exit 2) rather than falsely flagged as missing analysis (`error`).
    propagated = True
    while propagated:
        propagated = False
        for cid, and_premises, _mid in valid_rules:
            if cid in grounded or cid in inaccessible_blocked_claims:
                continue
            if any(p in inaccessible_blocked_claims for p in and_premises) and all(
                p in grounded or p in inaccessible_blocked_claims for p in and_premises
            ):
                inaccessible_blocked_claims.add(cid)
                propagated = True

    # Identify required claims that failed to ground.
    required_claims = set(all_asserted_claims)
    for outcome in brief.outcomes:
        if outcome.mandatory:
            required_claims.update(outcome.required_claims)
    for claim in brief.claims:
        if claim.priority == "main":
            required_claims.add(claim.id)

    ungrounded_claims = [cid for cid in sorted(required_claims) if cid in claims_by_id and cid not in grounded]

    # Build premise graph among ungrounded claims to distinguish circular justification from missing base.
    ungrounded_set = set(ungrounded_claims)
    dep_graph: dict[str, set[str]] = {cid: set() for cid in ungrounded_claims}
    for cid, and_premises, _mid in valid_rules:
        if cid in ungrounded_set:
            for p in and_premises:
                if p in ungrounded_set:
                    dep_graph[cid].add(p)

    def _in_cycle(start: str) -> list[str] | None:
        visited: set[str] = set()
        stack: list[tuple[str, list[str]]] = [(start, [start])]
        while stack:
            node, trace = stack.pop()
            for nxt in dep_graph.get(node, ()):
                if nxt == start:
                    return trace + [start]
                if nxt not in visited:
                    visited.add(nxt)
                    stack.append((nxt, trace + [nxt]))
        return None

    for cid in ungrounded_claims:
        if cid in caption_only_blocked_claims:
            continue
        if cid in inaccessible_blocked_claims:
            findings.append(
                _finding(
                    "PLAN.UNVERIFIED_SUPPORT",
                    ("U1", "A7"),
                    "unverified",
                    "plan",
                    {"claim_id": cid},
                    f"Claim {cid!r} relies on an inaccessible source and cannot be grounded.",
                    (cid,),
                    "unknown",
                    "Claim cannot be certified without access to its underlying source.",
                    "Supply accessible source data or mark the claim explicitly provisional.",
                )
            )
            continue
        cycle = _in_cycle(cid)
        if cycle:
            findings.append(
                _finding(
                    "PLAN.CIRCULAR_SUPPORT",
                    ("A2", "A7"),
                    "error",
                    "plan",
                    {"claim_id": cid},
                    f"Claim {cid!r} has only circular justification with no grounded base: {' -> '.join(cycle)}.",
                    tuple(cycle),
                    "author_decision",
                    "Argument justifies claims in a circle without independent evidence or premises.",
                    "Ground at least one premise in an authorized source or established theorem.",
                )
            )
        elif cid in summary_only_claims:
            findings.append(
                _finding(
                    "PLAN.UNSUPPORTED_RESTATEMENT",
                    ("A2", "A7"),
                    "error",
                    "plan",
                    {"claim_id": cid},
                    f"Claim {cid!r} is only restated/summarized without independent evidence.",
                    (cid,),
                    "author_decision",
                    "A summary or restatement cannot substitute for evidence establishing the result.",
                    "Bind an authoritative source or derivation rule to support this claim.",
                )
            )
        else:
            # Skip emitting a second error if an earlier binding mismatch already reported why this claim failed.
            already_reported = any(
                f.location.get("claim_id") == cid and f.severity == "error" for f in findings
            )
            if not already_reported:
                findings.append(
                    _finding(
                        "PLAN.UNSUPPORTED_CLAIM",
                        ("A2", "A7"),
                        "error",
                        "plan",
                        {"claim_id": cid},
                        f"Claim {cid!r} has no grounded support path from authorized sources.",
                        (cid,),
                        "author_decision",
                        "Reader is asked to accept a central or required claim without sufficient support.",
                        "Add a valid SupportRule binding authorized sources or grounded premises.",
                    )
                )

    return grounded, all_asserted_claims, inaccessible_blocked_claims, findings


def _simulate_reading_paths(
    brief: Brief,
    plan: Plan,
    moves: dict[str, MoveNode],
    parents: dict[str, tuple[SectionNode, ParagraphNode, int, int]],
    paths: list[ReadingPath],
) -> tuple[dict[str, dict[str, str]], list[Finding]]:
    """Algorithms B & C: Simulate reading order, assumption scopes, and obligations."""
    findings: list[Finding] = []
    readers_by_id = {r.id: r for r in brief.readers}

    # Concepts introduced or assumed in body (non-independent) sections, to detect leaked context in standalone displays.
    body_concepts: set[str] = set()
    all_introduced_concepts: dict[str, list[str]] = {}
    for mid, move in moves.items():
        sec, _p, _si, _pi = parents[mid]
        emitted = [e.id for e in move.introduces] + list(move.provides) + [a.id for a in move.assumes]
        for cid in emitted:
            all_introduced_concepts.setdefault(cid, []).append(mid)
            if not sec.independent_entry:
                body_concepts.add(cid)

    # Map outcomes served by each move for obligation consequence reporting.
    outcome_ids = {o.id for o in brief.outcomes}
    final_available_by_reader: dict[str, dict[str, str]] = {}

    for path in paths:
        reader = readers_by_id.get(path.reader_id)
        if reader is None:
            findings.append(
                _finding(
                    "PLAN.UNKNOWN_READER",
                    ("E4",),
                    "error",
                    "plan",
                    {"path_id": path.id, "reader_id": path.reader_id},
                    f"Reading path {path.id!r} references unknown reader_id {path.reader_id!r}.",
                    (path.id, path.reader_id),
                    "author_decision",
                    "Path cannot be simulated without a declared reader profile.",
                    "Declare the reader in brief.readers or fix reader_id.",
                )
            )
            continue

        available: dict[str, str] = {c: "established" for c in reader.prior_knowledge}
        expired: set[str] = set()
        failed_outputs: set[str] = set()  # prevents diagnostic cascades from a single upstream failure
        open_obligations: dict[str, tuple[ObligationOpen, str, str, int, int]] = {}
        links_to_move: dict[str, list[tuple[str, tuple[str, ...]]]] = {}
        for link in path.authorized_links:
            links_to_move.setdefault(link.to_move, []).append((link.from_move, link.concepts))

        for step_idx, mid in enumerate(path.move_ids):
            move = moves[mid]
            sec, para, s_idx, p_idx = parents[mid]
            loc = {"path_id": path.id, "reader_id": reader.id, "section_id": sec.id, "paragraph_id": para.id, "move_id": mid}

            # Apply authorized cross-path links arriving at this move.
            for from_mid, linked_concepts in links_to_move.get(mid, ()):
                src_move = moves[from_mid]
                src_emits = (
                    {e.id for e in src_move.introduces}
                    | set(src_move.provides)
                    | {a.id for a in src_move.assumes}
                )
                for lc in linked_concepts:
                    if lc in src_emits:
                        available[lc] = "established"
                        expired.discard(lc)

            # Local context stated directly inside this move (e.g., standalone caption/table note).
            for lc in move.local_context:
                if STATUS_RANK.get(available.get(lc, ""), 0) < STATUS_RANK["defined"]:
                    available[lc] = "defined"
                expired.discard(lc)

            # Check requirements (needs <= available).
            move_failed_prereq = False
            for req in move.requires:
                if req.id in expired:
                    move_failed_prereq = True
                    findings.append(
                        _finding(
                            "PLAN.ASSUMPTION_EXPIRED",
                            ("A3", "S2"),
                            "error",
                            "plan",
                            loc,
                            f"Move {mid!r} requires {req.id!r}, which expired earlier along path {path.id!r}.",
                            (path.id, mid, req.id),
                            reader.provenance,
                            "Reader is asked to rely on an assumption or setting whose scope has already ended.",
                            f"Re-establish {req.id!r} in scope, narrow the claim, or keep the assumption active.",
                        )
                    )
                    continue

                cur_status = available.get(req.id)
                if cur_status is None:
                    move_failed_prereq = True
                    if req.id in failed_outputs:
                        continue  # suppress downstream cascade; first unmet prerequisite already reported
                    if path.independent and req.id in body_concepts:
                        findings.append(
                            _finding(
                                "PLAN.STANDALONE_MISSING_CONTEXT",
                                ("D4", "A8", "A3"),
                                "error",
                                "plan",
                                loc,
                                f"Independent entry {path.entry_point!r} move {mid!r} borrows body-only concept/assumption {req.id!r} without local_context or an authorized link.",
                                (path.id, mid, req.id),
                                reader.provenance,
                                "A skimming reader inspecting this display/caption alone lacks context stated only in the body.",
                                f"Add {req.id!r} to local_context in the caption/note or add an authorized explicit link.",
                            )
                        )
                    else:
                        introduced_later = [
                            m2 for m2 in path.move_ids[step_idx + 1 :]
                            if req.id in ({e.id for e in moves[m2].introduces} | set(moves[m2].provides) | {a.id for a in moves[m2].assumes})
                        ]
                        detail = (
                            f"introduced too late at {introduced_later[0]!r}"
                            if introduced_later
                            else "not in reader prior_knowledge or introduced earlier"
                        )
                        findings.append(
                            _finding(
                                "PLAN.PREREQ_MISSING",
                                ("A3", "E4", "E5"),
                                "error",
                                "plan",
                                loc,
                                f"Move {mid!r} requires {req.id!r} ({detail}) for reader {reader.id!r}.",
                                (path.id, mid, req.id, *introduced_later[:1]),
                                reader.provenance,
                                f"Reader {reader.name!r} encounters {req.id!r} before it is introduced or explained.",
                                f"Introduce {req.id!r} earlier on path {path.id!r}, reorder moves, or verify reader prior_knowledge.",
                            )
                        )
                elif STATUS_RANK[cur_status] < STATUS_RANK[req.min_status]:
                    move_failed_prereq = True
                    rule_id = "PLAN.PREVIEW_CANNOT_SATISFY_PREREQ" if cur_status == "previewed" else "PLAN.INSUFFICIENT_STATUS"
                    findings.append(
                        _finding(
                            rule_id,
                            ("A3", "A7"),
                            "error",
                            "plan",
                            loc,
                            f"Move {mid!r} requires {req.id!r} at status {req.min_status!r}, but it is only {cur_status!r}.",
                            (path.id, mid, req.id),
                            reader.provenance,
                            "A preview or passing mention is treated as if it were already defined or proven.",
                            f"Establish or define {req.id!r} before {mid!r} instead of relying on a preview.",
                        )
                    )

            # Check obligation resolutions (Algorithm C).
            for res_id in move.resolves:
                if res_id not in open_obligations:
                    # Only flag if not opened on this path; check whether it exists at all in the plan.
                    all_ob_ids = {o.id for m in moves.values() for o in (*m.previews, *m.asks)}
                    if res_id not in all_ob_ids:
                        findings.append(
                            _finding(
                                "PLAN.DANGLING_OBLIGATION",
                                ("A10",),
                                "error",
                                "plan",
                                loc,
                                f"Move {mid!r} attempts to resolve unknown obligation {res_id!r}.",
                                (mid, res_id),
                                "author_decision",
                                "Resolution points to a promise or question that was never declared.",
                                f"Open {res_id!r} in a preview/ask or fix the resolves reference.",
                            )
                        )
                    continue

                ob, opened_mid, opened_sec, opened_s_idx, opened_p_idx = open_obligations[res_id]
                non_preview_roles = [r for r in move.roles if r != "preview"]
                if not non_preview_roles or ("preview" in move.roles and not (set(non_preview_roles) & set(ob.allowed_resolutions))):
                    findings.append(
                        _finding(
                            "PLAN.PREVIEW_CANNOT_RESOLVE_PREVIEW",
                            ("A6", "A10"),
                            "error",
                            "plan",
                            loc,
                            f"Move {mid!r} cannot discharge obligation {res_id!r} using only a preview role.",
                            (opened_mid, mid, res_id),
                            "author_decision",
                            "A second preview postpones the promised answer instead of delivering it.",
                            f"Discharge {res_id!r} with a substantive move in {list(ob.allowed_resolutions)}.",
                        )
                    )
                    continue
                if not (set(move.roles) & set(ob.allowed_resolutions)):
                    findings.append(
                        _finding(
                            "PLAN.INCOMPATIBLE_RESOLUTION",
                            ("A6", "A10"),
                            "error",
                            "plan",
                            loc,
                            f"Move {mid!r} roles {list(move.roles)} cannot resolve obligation {res_id!r} (allowed: {list(ob.allowed_resolutions)}).",
                            (opened_mid, mid, res_id),
                            "author_decision",
                            "Promised explanation or proof is discharged by an incompatible move type.",
                            f"Use a move with one of roles {list(ob.allowed_resolutions)}.",
                        )
                    )
                    continue

                # Check due constraint.
                due_violated = False
                if ob.due == "next_paragraph":
                    if sec.id != opened_sec or (p_idx - opened_p_idx) > 1:
                        due_violated = True
                elif ob.due.startswith("section:"):
                    due_sec = ob.due.split(":", 1)[1]
                    if sec.id != due_sec:
                        # Check if we already passed due_sec.
                        sec_ids = [s.id for s in plan.sections]
                        if due_sec in sec_ids and sec_ids.index(sec.id) > sec_ids.index(due_sec):
                            due_violated = True
                elif ob.due.startswith("move:"):
                    due_mid = ob.due.split(":", 1)[1]
                    if due_mid in path.move_ids and step_idx > path.move_ids.index(due_mid):
                        due_violated = True

                if due_violated:
                    findings.append(
                        _finding(
                            "PLAN.OBLIGATION_PAST_DUE",
                            ("A6", "A10"),
                            "error",
                            "plan",
                            loc,
                            f"Obligation {res_id!r} (due {ob.due!r}) resolved too late at move {mid!r}.",
                            (opened_mid, mid, res_id),
                            "author_decision",
                            "Reader is left waiting past the promised point before getting the resolution.",
                            f"Move the resolution earlier to satisfy {ob.due!r} or revise the promise.",
                        )
                    )
                del open_obligations[res_id]

            # Open new obligations.
            for ob in (*move.previews, *move.asks):
                open_obligations[ob.id] = (ob, mid, sec.id, s_idx, p_idx)
                if ob.target not in available:
                    available[ob.target] = "previewed"

            # Emit concepts and assumptions.
            if move_failed_prereq:
                for em in move.introduces:
                    failed_outputs.add(em.id)
                for p in move.provides:
                    failed_outputs.add(p)
            else:
                for em in move.introduces:
                    if STATUS_RANK.get(available.get(em.id, ""), 0) < STATUS_RANK[em.status]:
                        available[em.id] = em.status
                    expired.discard(em.id)
                for p in move.provides:
                    available[p] = "established"
                    expired.discard(p)
                for assump in move.assumes:
                    if STATUS_RANK.get(available.get(assump.id, ""), 0) < STATUS_RANK["scoped"]:
                        available[assump.id] = "scoped"
                    expired.discard(assump.id)

            # Expire concepts/assumptions leaving scope after this move.
            for exp_id in move.expires:
                available.pop(exp_id, None)
                expired.add(exp_id)

        # Unresolved obligations at end of path.
        for ob_id, (ob, opened_mid, opened_sec, _si, _pi) in open_obligations.items():
            if ob.allow_open_question or (
                brief.scope.mode == "exploratory" and brief.requirements.allow_open_questions
            ):
                findings.append(
                    _finding(
                        "PLAN.OPEN_QUESTION_PERMITTED",
                        ("A6",),
                        "advisory",
                        "plan",
                        {"path_id": path.id, "move_id": opened_mid, "obligation_id": ob_id},
                        f"Obligation {ob_id!r} remains open as a permitted open question.",
                        (opened_mid, ob_id),
                        "author_decision",
                        "Reader is intentionally left with an explicit open question.",
                        "No repair needed unless this question should be answered in the draft.",
                    )
                )
            else:
                affected_outcomes = sorted(
                    o.id for o in brief.outcomes
                    if o.reader_id == reader.id and (
                        ob.target in o.required_concepts
                        or ob.target in o.required_claims
                        or o.id in moves[opened_mid].serves
                    )
                )
                findings.append(
                    _finding(
                        "PLAN.OBLIGATION_UNMET",
                        ("A6", "A10"),
                        "error",
                        "plan",
                        {"path_id": path.id, "move_id": opened_mid, "section_id": opened_sec, "obligation_id": ob_id},
                        f"Promised obligation {ob_id!r} (target {ob.target!r}) is never resolved on path {path.id!r}.",
                        (opened_mid, ob_id, *affected_outcomes),
                        "author_decision",
                        f"Reader is promised {ob.target!r} but never receives it"
                        + (f", undermining outcome(s) {affected_outcomes}." if affected_outcomes else "."),
                        f"Add a move resolving {ob_id!r} with an allowed role {list(ob.allowed_resolutions)} or remove the promise.",
                    )
                )

        if not path.independent:
            final_available_by_reader[reader.id] = dict(available)

    return final_available_by_reader, findings


def _check_relevance_roles_and_attention(
    brief: Brief,
    plan: Plan,
    moves: dict[str, MoveNode],
    parents: dict[str, tuple[SectionNode, ParagraphNode, int, int]],
    paths: list[ReadingPath],
    grounded: set[str],
    inaccessible_blocked: set[str],
    final_available_by_reader: dict[str, dict[str, str]],
) -> tuple[dict[str, set[str]], list[Finding]]:
    """Algorithm E: Relevance to outcomes, audience stakes, role invariants, and attention."""
    findings: list[Finding] = []
    outcomes_by_id = {o.id: o for o in brief.outcomes}
    claims_by_id = {c.id: c for c in brief.claims}
    valid_targets = set(moves) | set(claims_by_id) | set(outcomes_by_id)

    # Build serves graph: move -> served targets, plus claim -> outcomes requiring that claim.
    serves_adj: dict[str, set[str]] = {}
    for mid, move in moves.items():
        targets = set()
        for t in move.serves:
            if t not in valid_targets:
                findings.append(
                    _finding(
                        "PLAN.DANGLING_SERVES",
                        ("A9",),
                        "error",
                        "plan",
                        {"move_id": mid},
                        f"Move {mid!r} serves unknown target {t!r}.",
                        (mid, t),
                        "author_decision",
                        "Purpose link points to a nonexistent move, claim, or outcome.",
                        "Point `serves` to a valid move ID, claim ID, or brief outcome ID.",
                    )
                )
            else:
                targets.add(t)
        # Claims stated/supported by a move also connect it to outcomes requiring those claims.
        for cid in move.claims:
            if cid in claims_by_id:
                targets.add(cid)
        for sup in move.supports:
            if sup.claim_id in claims_by_id:
                targets.add(sup.claim_id)
        serves_adj[mid] = targets

    for o in brief.outcomes:
        for cid in o.required_claims:
            serves_adj.setdefault(cid, set()).add(o.id)

    # Compute reachable outcomes for every move.
    move_outcomes: dict[str, set[str]] = {}
    for mid in moves:
        seen: set[str] = set()
        q = deque(serves_adj.get(mid, ()))
        reached_o: set[str] = set()
        while q:
            node = q.popleft()
            if node in seen:
                continue
            seen.add(node)
            if node in outcomes_by_id:
                reached_o.add(node)
            for nxt in serves_adj.get(node, ()):
                if nxt not in seen:
                    q.append(nxt)
        move_outcomes[mid] = reached_o

    # Audience stakes check (catches connected graphs that lack reader stakes).
    if brief.scope.mode not in ("copyedit", "exploratory"):
        for reader in brief.readers:
            if not reader.stakes.strip():
                findings.append(
                    _finding(
                        "PLAN.MISSING_AUDIENCE_STAKES",
                        ("A1", "A4", "S1"),
                        "error",
                        "plan",
                        {"reader_id": reader.id},
                        f"Reader {reader.id!r} has empty stakes; graph connectivity alone does not establish why readers should care.",
                        (reader.id,),
                        reader.provenance,
                        f"Intended reader {reader.name!r} has no stated decision, loss, or gain at stake.",
                        "State concrete reader stakes in brief.readers[].stakes and link them to the opening motivation.",
                    )
                )
        motivation_moves = [m for m in moves.values() if "motivation" in m.roles or "problem" in m.roles]
        if brief.scope.mode in ("draft", "restructure", "section_revision") and not any(
            move_outcomes.get(m.id) for m in motivation_moves
        ):
            findings.append(
                _finding(
                    "PLAN.MISSING_AUDIENCE_STAKES",
                    ("A1", "A4", "S1"),
                    "error",
                    "plan",
                    {"plan_id": plan.plan_id},
                    "No motivation/problem move links reader stakes to a declared reader outcome.",
                    (plan.plan_id,),
                    "author_decision",
                    "Even a coherent outline fails if no move connects reader stakes to the paper's objective.",
                    "Add a motivation/problem move serving a declared reader outcome.",
                )
            )

    # Mandatory outcomes check.
    for o in brief.outcomes:
        if not o.mandatory:
            continue
        serving_moves = [mid for mid, outs in move_outcomes.items() if o.id in outs]
        reader_avail = final_available_by_reader.get(o.reader_id, {})
        missing_concepts = [
            c for c in o.required_concepts
            if STATUS_RANK.get(reader_avail.get(c, ""), 0) < STATUS_RANK["defined"]
        ]
        missing_claims = [c for c in o.required_claims if c not in grounded]
        if not serving_moves or missing_concepts or missing_claims:
            only_inaccessible = (
                bool(serving_moves)
                and not missing_concepts
                and bool(missing_claims)
                and all(c in inaccessible_blocked for c in missing_claims)
            )
            reasons = []
            if not serving_moves:
                reasons.append("no move serves this outcome")
            if missing_concepts:
                reasons.append(f"required concept(s) not established: {missing_concepts}")
            if missing_claims:
                reasons.append(
                    f"required claim(s) blocked by inaccessible source: {missing_claims}"
                    if only_inaccessible
                    else f"required claim(s) not grounded: {missing_claims}"
                )
            findings.append(
                _finding(
                    "PLAN.MANDATORY_OUTCOME_UNVERIFIED" if only_inaccessible else "PLAN.MANDATORY_OUTCOME_UNMET",
                    ("A1", "A6", "A9"),
                    "unverified" if only_inaccessible else "error",
                    "plan",
                    {"outcome_id": o.id, "reader_id": o.reader_id},
                    f"Mandatory reader outcome {o.id!r} is {'unverified' if only_inaccessible else 'unmet'}: {'; '.join(reasons)}.",
                    (o.id, *missing_concepts, *missing_claims),
                    "unknown" if only_inaccessible else "author_decision",
                    f"Reader {o.reader_id!r} outcome cannot be verified without source access: {o.description}"
                    if only_inaccessible
                    else f"Reader {o.reader_id!r} cannot achieve required outcome: {o.description}",
                    "Provide access to the underlying source files and re-run verification."
                    if only_inaccessible
                    else "Ensure moves establish required concepts, ground required claims, and serve this outcome.",
                )
            )

    # Consumers of concepts (for setup/definition role checks).
    consumed_concepts: set[str] = set()
    for m in moves.values():
        consumed_concepts.update(r.id for r in m.requires)
    for o in brief.outcomes:
        consumed_concepts.update(o.required_concepts)

    # Known concepts across plan + brief prior knowledge.
    known_symbols = (
        set(moves)
        | set(claims_by_id)
        | set(outcomes_by_id)
        | {c for r in brief.readers for c in r.prior_knowledge}
        | {e.id for m in moves.values() for e in m.introduces}
        | {p for m in moves.values() for p in m.provides}
        | {a.id for m in moves.values() for a in m.assumes}
        | {lc for m in moves.values() for lc in m.local_context}
    )

    # Role-specific invariants (Brief §4 table).
    independent_sec_ids = {s.id for s in plan.sections if s.independent_entry}
    quals_present_in_entry: dict[str, set[tuple[str, str]]] = {}

    for mid, move in moves.items():
        sec, _para, _si, _pi = parents[mid]
        loc = {"move_id": mid, "section_id": sec.id}

        for q in move.qualifies:
            if q.claim_id not in claims_by_id:
                findings.append(
                    _finding(
                        "PLAN.UNBOUND_QUALIFICATION",
                        ("A8",),
                        "error",
                        "plan",
                        loc,
                        f"Qualification attaches to unknown claim_id {q.claim_id!r}.",
                        (mid, q.claim_id),
                        "author_decision",
                        "Caveat is detached from any declared claim.",
                        "Attach qualification to an existing claim in brief.claims.",
                    )
                )
            quals_present_in_entry.setdefault(sec.id, set()).add((q.claim_id, q.qualification.lower()))

        # Orphan move check (generic containment alone cannot prove relevance).
        if not move_outcomes.get(mid):
            sev = "advisory" if brief.scope.mode == "exploratory" else "warning"
            findings.append(
                _finding(
                    "PLAN.ORPHAN_MOVE",
                    ("A9",),
                    sev,
                    "plan",
                    loc,
                    f"Move {mid!r} has no purpose path (`serves`) reaching any declared reader outcome.",
                    (mid,),
                    "author_decision",
                    "Reader cannot see what would be lost if this unit disappeared.",
                    "Link `serves` to a target move, claim, or outcome, or remove the move.",
                )
            )

        # Definition / setup must have a consumer.
        if ("definition" in move.roles or "setup" in move.roles) and not (
            {"motivation", "problem", "central_argument", "evidence", "interpretation", "caption", "note"} & set(move.roles)
        ):
            emitted = {e.id for e in move.introduces} | set(move.provides) | {a.id for a in move.assumes}
            if emitted and not (emitted & consumed_concepts):
                findings.append(
                    _finding(
                        "PLAN.UNUSED_SETUP",
                        ("A9", "E4"),
                        "warning",
                        "plan",
                        loc,
                        f"Setup/definition move {mid!r} introduces {sorted(emitted)} with no downstream consumer.",
                        (mid, *sorted(emitted)),
                        "author_decision",
                        "Reader spends effort learning setup material that is never used.",
                        "Remove the unused setup or connect it to the downstream step that needs it.",
                    )
                )

        # Transition / contrast anchors.
        if "transition" in move.roles or "contrast" in move.roles:
            if not move.anchors:
                findings.append(
                    _finding(
                        "PLAN.INVALID_ANCHOR",
                        ("A5",),
                        "error",
                        "plan",
                        loc,
                        f"Transition/contrast move {mid!r} declares no anchor endpoints.",
                        (mid,),
                        "author_decision",
                        "Connective or contrast has no explicit propositions being related.",
                        "Specify `anchors` naming the two related moves, claims, or concepts.",
                    )
                )
            else:
                bad = [a for a in move.anchors if a not in known_symbols]
                if bad:
                    findings.append(
                        _finding(
                            "PLAN.INVALID_ANCHOR",
                            ("A5",),
                            "error",
                            "plan",
                            loc,
                            f"Transition/contrast move {mid!r} references unknown anchor(s) {bad}.",
                            (mid, *bad),
                            "author_decision",
                            "Contrast points to an undefined anchor.",
                            "Reference valid move, claim, or concept IDs in `anchors`.",
                        )
                    )

        # Intuition / interpretation must identify a concept or reasoning step.
        if ("intuition" in move.roles or "interpretation" in move.roles) and not (
            move.explains or move.requires or move.resolves
        ):
            findings.append(
                _finding(
                    "PLAN.UNBOUND_INTUITION",
                    ("A6", "E4"),
                    "warning",
                    "plan",
                    loc,
                    f"Intuition/interpretation move {mid!r} does not identify what concept or step it explains.",
                    (mid,),
                    "author_decision",
                    "Explanatory move lacks an explicit target concept or tension.",
                    "Populate `explains`, `requires`, or `resolves`.",
                )
            )

        # Evidence role must bind evidence or premises.
        if "evidence" in move.roles and not move.supports:
            findings.append(
                _finding(
                    "PLAN.EVIDENCE_WITHOUT_SUPPORT",
                    ("A2", "S3"),
                    "error",
                    "plan",
                    loc,
                    f"Move {mid!r} has role 'evidence' but declares no support rules.",
                    (mid,),
                    "author_decision",
                    "Evidence move does not bind any source or claim.",
                    "Add a `supports` entry with `source_bindings`.",
                )
            )

        # Central argument role must target a claim.
        if "central_argument" in move.roles and not (move.claims or move.supports):
            findings.append(
                _finding(
                    "PLAN.CENTRAL_ARG_NO_CLAIM",
                    ("A1", "A7"),
                    "error",
                    "plan",
                    loc,
                    f"Move {mid!r} has role 'central_argument' but declares no claims or support.",
                    (mid,),
                    "author_decision",
                    "Central argument move is detached from the paper's claims.",
                    "List the target claim(s) in `claims` or `supports`.",
                )
            )

        # Caption / note in independent entry needs local_context if it introduces/uses domain quantities.
        if sec.independent_entry and ("caption" in move.roles or "note" in move.roles) and not move.local_context:
            findings.append(
                _finding(
                    "PLAN.CAPTION_MISSING_LOCAL_CONTEXT",
                    ("D2", "D4"),
                    "warning",
                    "plan",
                    loc,
                    f"Standalone caption/note move {mid!r} declares no `local_context` (setting, units, exclusions, or sources).",
                    (mid,),
                    "author_decision",
                    "Skimming readers may lack the setting, scale, or exclusions needed to read the display alone.",
                    "Add required local context items to `local_context`.",
                )
            )

    # Check qualification propagation to required independent entry points (e.g. standalone figure caption).
    for mid, move in moves.items():
        for q in move.qualifies:
            for ep in q.entry_points:
                if ep in independent_sec_ids:
                    if (q.claim_id, q.qualification.lower()) not in quals_present_in_entry.get(ep, set()):
                        findings.append(
                            _finding(
                                "PLAN.QUALIFICATION_MISSING_AT_ENTRY_POINT",
                                ("A8", "D4"),
                                "error",
                                "plan",
                                {"move_id": mid, "entry_point": ep, "claim_id": q.claim_id},
                                f"Qualification {q.qualification!r} for claim {q.claim_id!r} is missing in independent entry {ep!r}.",
                                (mid, ep, q.claim_id),
                                "author_decision",
                                f"A reader viewing standalone entry {ep!r} would miss a material qualification.",
                                f"Attach qualification {q.qualification!r} to a move in section {ep!r}.",
                            )
                        )

    # Check main-message coverage in required sections (e.g., abstract, introduction, conclusion).
    sections_by_kind: dict[str, list[SectionNode]] = {}
    for sec in plan.sections:
        sections_by_kind.setdefault(sec.kind, []).append(sec)

    for claim in brief.claims:
        for req_kind in claim.required_in_sections:
            matching_secs = sections_by_kind.get(req_kind, [])
            if not matching_secs:
                continue
            covered = any(
                claim.id in m.claims or any(s.claim_id == claim.id for s in m.supports)
                for sec in matching_secs
                for p in sec.paragraphs
                for m in p.moves
            )
            if not covered:
                findings.append(
                    _finding(
                        "PLAN.MAIN_CLAIM_MISSING_IN_SECTION",
                        ("A1", "S1", "S4"),
                        "error",
                        "plan",
                        {"claim_id": claim.id, "section_kind": req_kind},
                        f"Claim {claim.id!r} is required in section kind {req_kind!r} but absent there.",
                        (claim.id, req_kind),
                        claim.provenance,
                        f"Readers scanning the {req_kind} miss a primary claim.",
                        f"Include claim {claim.id!r} in the {req_kind} section.",
                    )
                )

    # Check explicit section/document word budgets (hard -> error, soft -> advisory).
    total_target = sum(s.word_budget.target for s in plan.sections if s.word_budget and s.word_budget.target)
    if total_target:
        if brief.requirements.max_words is not None and total_target > brief.requirements.max_words:
            findings.append(
                _finding(
                    "PLAN.HARD_WORD_LIMIT_EXCEEDED",
                    ("A9",),
                    "error",
                    "plan",
                    {"plan_id": plan.plan_id},
                    f"Planned word target sum ({total_target}) exceeds hard max_words ({brief.requirements.max_words}).",
                    (plan.plan_id,),
                    "author_decision",
                    "Plan violates an explicit author/venue word limit before drafting begins.",
                    "Trim section word targets or move secondary detail to the appendix.",
                )
            )
        if brief.requirements.min_words is not None and total_target < brief.requirements.min_words:
            findings.append(
                _finding(
                    "PLAN.HARD_WORD_LIMIT_BELOW_MIN",
                    ("A9",),
                    "error",
                    "plan",
                    {"plan_id": plan.plan_id},
                    f"Planned word target sum ({total_target}) is below hard min_words ({brief.requirements.min_words}).",
                    (plan.plan_id,),
                    "author_decision",
                    "Plan falls below an explicit minimum word requirement.",
                    "Adjust section word targets or confirm the requirement.",
                )
            )

    for sec in plan.sections:
        if sec.provisional_paragraphs is not None and len(sec.paragraphs) != sec.provisional_paragraphs:
            findings.append(
                _finding(
                    "PLAN.PROVISIONAL_PARAGRAPH_COUNT_DRIFT",
                    ("A9",),
                    "advisory",
                    "plan",
                    {"section_id": sec.id},
                    f"Section {sec.id!r} has {len(sec.paragraphs)} paragraphs vs provisional estimate {sec.provisional_paragraphs}.",
                    (sec.id,),
                    "author_decision",
                    "Provisional count is an estimate, not a quota; reconsider only if structure drifted unintentionally.",
                    "Update provisional_paragraphs if the adjusted paragraph count serves the argument better.",
                )
            )
        if sec.word_budget and sec.word_budget.target is not None:
            lim = brief.requirements.section_word_limits.get(sec.id) or brief.requirements.section_word_limits.get(sec.kind)
            if lim and "max" in lim and sec.word_budget.target > lim["max"]:
                findings.append(
                    _finding(
                        "PLAN.SECTION_WORD_LIMIT_EXCEEDED",
                        ("A9",),
                        "error",
                        "plan",
                        {"section_id": sec.id},
                        f"Section {sec.id!r} target ({sec.word_budget.target}) exceeds explicit limit ({lim['max']}).",
                        (sec.id,),
                        "author_decision",
                        "Section exceeds explicit length budget.",
                        "Tighten the section plan or relocate supporting detail.",
                    )
                )

    return move_outcomes, findings


def _run_counterfactuals(
    brief: Brief,
    plan: Plan,
    moves: dict[str, MoveNode],
    parents: dict[str, tuple[SectionNode, ParagraphNode, int, int]],
    paths: list[ReadingPath],
) -> tuple[dict[str, Any], list[Finding]]:
    """Algorithm F: Unique dependencies, redundancy, and uncertain-edge sensitivity."""
    findings: list[Finding] = []
    mandatory_outcomes = {o.id for o in brief.outcomes if o.mandatory}
    unique_dependencies: dict[str, list[str]] = {}
    redundant_candidates: list[str] = []

    def _mandatory_reachable_without(excluded_move_id: str) -> set[str]:
        reduced_sections = []
        for sec in plan.sections:
            new_paras = []
            for para in sec.paragraphs:
                kept = tuple(m for m in para.moves if m.id != excluded_move_id)
                if kept:
                    new_paras.append(replace(para, moves=kept))
            if new_paras:
                reduced_sections.append(replace(sec, paragraphs=tuple(new_paras)))
        if not reduced_sections:
            return set()
        reduced_paths = tuple(
            replace(rp, move_ids=tuple(mid for mid in rp.move_ids if mid != excluded_move_id))
            for rp in paths
            if any(mid != excluded_move_id for mid in rp.move_ids)
        )
        reduced_plan = replace(plan, sections=tuple(reduced_sections), reading_paths=reduced_paths)
        r_moves, r_parents, _ = _index_plan(reduced_plan)
        r_paths = _derive_reading_paths(brief, reduced_plan)
        r_grounded, _, r_inacc, _ = _check_support_fixed_point(brief, reduced_plan, r_moves, r_parents, r_paths)
        r_avail, _ = _simulate_reading_paths(brief, reduced_plan, r_moves, r_parents, r_paths)
        r_move_outs, _ = _check_relevance_roles_and_attention(
            brief, reduced_plan, r_moves, r_parents, r_paths, r_grounded, r_inacc, r_avail
        )
        reachable = set()
        for o in brief.outcomes:
            if o.id not in mandatory_outcomes:
                continue
            served = any(o.id in outs for outs in r_move_outs.values())
            avail = r_avail.get(o.reader_id, {})
            concepts_ok = all(STATUS_RANK.get(avail.get(c, ""), 0) >= STATUS_RANK["defined"] for c in o.required_concepts)
            claims_ok = all(c in r_grounded for c in o.required_claims)
            if served and concepts_ok and claims_ok:
                reachable.add(o.id)
        return reachable

    baseline_reachable = set(mandatory_outcomes)
    for mid, move in moves.items():
        sec, _p, _si, _pi = parents[mid]
        after = _mandatory_reachable_without(mid)
        lost = sorted(baseline_reachable - after)
        if lost:
            unique_dependencies[mid] = lost
        elif not sec.independent_entry and "motivation" not in move.roles and "problem" not in move.roles:
            redundant_candidates.append(mid)

    # Uncertain-edge sensitivity: check with vs without each declared uncertain edge.
    uncertain_moves = [m for m in moves.values() if m.uncertain_edges]
    for move in uncertain_moves:
        lost_without = sorted(baseline_reachable - _mandatory_reachable_without(move.id))
        if lost_without:
            findings.append(
                _finding(
                    "PLAN.UNCERTAIN_EDGE_DECISION_SENSITIVE",
                    ("A3", "A7"),
                    "unverified",
                    "plan",
                    {"move_id": move.id},
                    f"Uncertain edge(s) {list(move.uncertain_edges)} on move {move.id!r} change reachability of mandatory outcome(s) {lost_without}.",
                    (move.id, *lost_without),
                    "contested",
                    "Decision whether mandatory reader outcomes hold depends on an uncertain link.",
                    "Resolve or verify the uncertain annotation before certifying the argument.",
                )
            )

    summary = {
        "unique_dependencies": unique_dependencies,
        "alternative_or_redundant_moves": redundant_candidates,
    }
    return summary, findings


def affected_moves(plan: Plan, changed_move_ids: list[str], *, brief_changed: bool = False) -> dict[str, Any]:
    """Compute minimal reverse-dependency invalidation set for local edits vs global brief changes."""
    moves, parents, order = _index_plan(plan)
    if brief_changed:
        return {
            "global_invalidation": True,
            "reason": "reader brief or main message changed",
            "affected_moves": list(order),
            "affected_sections": [s.id for s in plan.sections],
        }

    unknown = [m for m in changed_move_ids if m not in moves]
    if unknown:
        raise ValueError(f"unknown move id(s): {unknown}")

    affected: set[str] = set(changed_move_ids)
    # Include immediate neighbors in the same section.
    for mid in list(changed_move_ids):
        sec, _p, _si, _pi = parents[mid]
        sec_moves = [m.id for p in sec.paragraphs for m in p.moves]
        idx = sec_moves.index(mid)
        if idx > 0:
            affected.add(sec_moves[idx - 1])
        if idx + 1 < len(sec_moves):
            affected.add(sec_moves[idx + 1])

    # Reverse-dependency closure over concepts, obligations, claims, and serves/anchors.
    changed = True
    while changed:
        changed = False
        emitted_concepts = set()
        opened_obligations = set()
        touched_claims = set()
        for mid in affected:
            m = moves[mid]
            emitted_concepts.update(e.id for e in m.introduces)
            emitted_concepts.update(m.provides)
            emitted_concepts.update(a.id for a in m.assumes)
            opened_obligations.update(o.id for o in (*m.previews, *m.asks))
            touched_claims.update(m.claims)
            touched_claims.update(s.claim_id for s in m.supports)

        for cand_id, cand in moves.items():
            if cand_id in affected:
                continue
            depends = (
                any(r.id in emitted_concepts for r in cand.requires)
                or any(r in opened_obligations for r in cand.resolves)
                or any(a in affected or a in emitted_concepts or a in touched_claims for a in cand.anchors)
                or any(s in affected or s in touched_claims for s in cand.serves)
                or any(
                    any(p in touched_claims for p in sup.requires_all)
                    for sup in cand.supports
                )
            )
            if depends:
                affected.add(cand_id)
                changed = True

    affected_ordered = [m for m in order if m in affected]
    affected_sections = sorted({parents[m][0].id for m in affected_ordered})
    return {
        "global_invalidation": False,
        "affected_moves": affected_ordered,
        "affected_sections": affected_sections,
    }


def check_plan(
    brief: Brief,
    plan: Plan,
    *,
    brief_sha256: str | None = None,
    plan_sha256: str | None = None,
) -> VerificationRecord:
    """Run deterministic pre-draft verification on a Brief + Plan pair.

    Returns a `VerificationRecord` explicitly labeled `stage='plan_only'`.
    Exit code semantics:
      0 = plan-only checks passed (no errors, no unverified blockers)
      1 = demonstrated hard violation (blocking error)
      2 = invalid input mismatch or incomplete/unverified requirement
    """
    b_sha = brief_sha256 or sha256_json(brief.to_dict())
    p_sha = plan_sha256 or sha256_json(plan.to_dict())
    findings: list[Finding] = []

    if plan.brief_id != brief.brief_id:
        findings.append(
            _finding(
                "PLAN.BRIEF_ID_MISMATCH",
                ("U3", "A10"),
                "error",
                "input",
                {"plan_id": plan.plan_id, "brief_id": brief.brief_id},
                f"Plan brief_id {plan.brief_id!r} does not match brief.brief_id {brief.brief_id!r}.",
                (plan.plan_id, brief.brief_id),
                "author_decision",
                "Plan was written for a different brief.",
                "Align plan.brief_id with the target brief or regenerate the plan.",
            )
        )
    if plan.brief_sha256 is not None and plan.brief_sha256 != b_sha:
        findings.append(
            _finding(
                "PLAN.STALE_BRIEF_DIGEST",
                ("A10",),
                "error",
                "input",
                {"plan_id": plan.plan_id},
                f"Plan pins brief_sha256 {plan.brief_sha256[:12]}... which does not match current brief {b_sha[:12]}....",
                (plan.plan_id, brief.brief_id),
                "author_decision",
                "Brief changed (e.g., late discovery or weakened requirements) without revalidating the plan.",
                "Update and revalidate the plan (including opening/introduction if central claims changed) for the new brief.",
            )
        )

    moves, parents, _order = _index_plan(plan)
    paths = _derive_reading_paths(brief, plan)

    grounded, _asserted, inaccessible_blocked, support_findings = _check_support_fixed_point(
        brief, plan, moves, parents, paths
    )
    findings.extend(support_findings)

    final_avail, path_findings = _simulate_reading_paths(brief, plan, moves, parents, paths)
    findings.extend(path_findings)

    _move_outs, rel_findings = _check_relevance_roles_and_attention(
        brief, plan, moves, parents, paths, grounded, inaccessible_blocked, final_avail
    )
    findings.extend(rel_findings)

    cf_summary, cf_findings = _run_counterfactuals(brief, plan, moves, parents, paths)
    findings.extend(cf_findings)

    # Layer status summary.
    def _layer_status(layer_findings: list[Finding]) -> str:
        if any(f.severity == "error" for f in layer_findings):
            return "failed"
        if any(f.severity == "unverified" for f in layer_findings):
            return "unverified"
        if any(f.severity == "warning" for f in layer_findings):
            return "warning"
        return "passed"

    layers = {
        "input_validation": _layer_status([f for f in findings if f.stage == "input"]),
        "reading_paths": _layer_status(
            [f for f in path_findings if not f.rule_id.startswith("PLAN.OBLIGATION") and "PREVIEW_CANNOT_RESOLVE" not in f.rule_id and "INCOMPATIBLE_RESOLUTION" not in f.rule_id]
        ),
        "obligations": _layer_status(
            [f for f in path_findings if "OBLIGATION" in f.rule_id or "RESOLUTION" in f.rule_id or "PREVIEW_CANNOT_RESOLVE" in f.rule_id]
        ),
        "support_grounding": _layer_status(support_findings),
        "relevance_attention": _layer_status(rel_findings),
        "counterfactuals": _layer_status(cf_findings),
        "draft_verification": "not_run",
        "independent_reading": "not_run",
    }

    has_error = any(f.severity == "error" for f in findings)
    has_unverified = any(f.severity == "unverified" for f in findings)
    if has_error:
        status, exit_code = "failed", 1
    elif has_unverified:
        status, exit_code = "incomplete", 2
    else:
        status, exit_code = "passed", 0

    return VerificationRecord(
        schema_version=SCHEMA_VERSION,
        record_kind="verification_certificate",
        stage="plan_only",
        status=status,
        exit_code=exit_code,
        inputs={
            "brief_id": brief.brief_id,
            "brief_revision": brief.revision,
            "brief_sha256": b_sha,
            "plan_id": plan.plan_id,
            "plan_sha256": p_sha,
            "policy_version": brief.requirements.policy_version,
            "quill_version": __version__,
        },
        checks_run=(
            "input_validation",
            "reading_paths",
            "obligations",
            "support_grounding",
            "relevance_attention",
            "counterfactuals",
        ),
        checks_unavailable=(
            {"check": "draft_verification", "reason": "plan-only stage; no draft supplied"},
            {"check": "independent_reading", "reason": "plan-only stage; prose meaning not assessed"},
        ),
        layers=layers,
        findings=tuple(findings),
        summary={
            "plan_only_notice": "Plan-only structural check; does not verify drafted prose or semantic meaning.",
            "paths_checked": [p.id for p in paths],
            "grounded_symbols": sorted(grounded),
            "counterfactuals": cf_summary,
            "counts": {
                "error": sum(1 for f in findings if f.severity == "error"),
                "unverified": sum(1 for f in findings if f.severity == "unverified"),
                "warning": sum(1 for f in findings if f.severity == "warning"),
                "advisory": sum(1 for f in findings if f.severity == "advisory"),
            },
        },
    )
