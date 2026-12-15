"""Controlled handoff enforcement boundary and private verification cache.

A portable skill is advisory in an arbitrary chat. For enforcement, a controller
outside the writer owns the locked brief/policy, runs verification itself, checks
the origin and draft byte identity of the independent reading, rejects stale or
writer-only attestations (such as old `quill review record` files), and keeps
all author drafts accessible even when acceptance is blocked.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import __version__
from .contracts import (
    ApprovedException,
    Brief,
    Finding,
    IndependentReading,
    Plan,
    PlanAlignment,
    SCHEMA_VERSION,
    VerificationRecord,
    sha256_bytes,
    sha256_json,
)
from .plan_check import _finding
from .style import atomic_write, default_store
from .verify import verify_draft


class VerificationCache:
    """Private `.quill/verify/` cache fingerprinted by exact inputs and versions."""

    def __init__(self, path: Path):
        self.path = Path(path).expanduser().resolve()

    @classmethod
    def for_project(cls, start: Path | None = None) -> "VerificationCache":
        return cls(default_store(start).parent / "verify")

    def fingerprint(
        self,
        *,
        draft_sha256: str,
        brief_sha256: str,
        plan_sha256: str,
        reading_sha256: str | None,
        policy_version: str,
        alignment_sha256: str | None = None,
    ) -> str:
        return sha256_json(
            {
                "draft_sha256": draft_sha256,
                "brief_sha256": brief_sha256,
                "plan_sha256": plan_sha256,
                "reading_sha256": reading_sha256,
                "alignment_sha256": alignment_sha256,
                "policy_version": policy_version,
                "schema_version": SCHEMA_VERSION,
                "quill_version": __version__,
            }
        )

    def _entry_path(self, fp: str) -> Path:
        return self.path / f"{fp}.json"

    def get(self, fp: str) -> dict[str, Any] | None:
        target = self._entry_path(fp)
        if not target.is_file():
            return None
        return json.loads(target.read_text(encoding="utf-8"))

    def put(self, fp: str, record: VerificationRecord) -> Path:
        self.path.mkdir(parents=True, exist_ok=True)
        ignore = self.path / ".gitignore"
        if not ignore.exists():
            ignore.write_text("*\n", encoding="utf-8")
        target = self._entry_path(fp)
        payload = (json.dumps(record.to_dict(), indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        atomic_write(target, payload)
        return target


def controlled_handoff(
    *,
    draft_bytes: bytes,
    draft_name: str,
    locked_brief: Brief,
    locked_brief_sha256: str,
    plan: Plan,
    plan_sha256: str,
    reading: IndependentReading | None = None,
    reading_sha256: str | None = None,
    alignment: PlanAlignment | None = None,
    alignment_sha256: str | None = None,
    candidate_brief_sha256: str | None = None,
    supplied_record: dict[str, Any] | None = None,
    against_bytes: bytes | None = None,
    exceptions: tuple[ApprovedException, ...] = (),
    allow_simulated_reading: bool = False,
    expected_policy_version: str | None = None,
    fmt: str = "auto",
) -> VerificationRecord:
    """Enforce controlled handoff independently of writer claims.

    Refuses:
    - Old manual `quill review record` attestations (never treated as verification certificates).
    - Weakened or modified brief (candidate_brief_sha256 != locked_brief_sha256).
    - Stale policy version or stale draft bytes vs supplied certificate.
    - Missing, non-blind, self-checked, or (unless explicitly permitted) simulated readings.
    - Readings that use brief or plan identifiers a blind reader could not have seen.
    - A missing or (unless explicitly permitted) simulated plan alignment.
    - Any blocking verification error or incomplete/unverified stage.
    """
    draft_sha = sha256_bytes(draft_bytes)
    gate_findings: list[Finding] = []

    # 1. Explicitly reject legacy manual review attestations masquerading as handoff certificates.
    if supplied_record is not None:
        kind = supplied_record.get("record_kind")
        if kind == "attestation" or (kind is None and "sha256" in supplied_record and "layers" not in supplied_record):
            gate_findings.append(
                _finding(
                    "HANDOFF.ATTESTATION_NOT_CERTIFICATE",
                    ("R1", "U1"),
                    "error",
                    "handoff",
                    {"file": draft_name},
                    "Supplied record is a manual review attestation (`quill review record`), not a verification certificate.",
                    (draft_name,),
                    "author_decision",
                    "A manual hash attestation proves only byte identity, not that required checks or blind reading passed.",
                    "Run `quill verify` with an independent reading to generate a valid verification certificate.",
                )
            )
        elif kind != "verification_certificate":
            gate_findings.append(
                _finding(
                    "HANDOFF.INVALID_CERTIFICATE_KIND",
                    ("R1",),
                    "error",
                    "handoff",
                    {"file": draft_name},
                    f"Supplied certificate has unexpected record_kind {kind!r}.",
                    (draft_name,),
                    "author_decision",
                    "Unrecognized verification artifact cannot authorize handoff.",
                    "Regenerate the certificate using `quill verify`.",
                )
            )
        else:
            cert_inputs = supplied_record.get("inputs") or {}
            if cert_inputs.get("draft_sha256") != draft_sha:
                gate_findings.append(
                    _finding(
                        "HANDOFF.DRAFT_EDITED_AFTER_VERIFY",
                        ("U3", "R1"),
                        "error",
                        "handoff",
                        {"file": draft_name},
                        "Draft bytes changed after the supplied verification certificate was issued.",
                        (draft_name,),
                        "observed_text",
                        "Post-verification edits could introduce unverified claims or regressions.",
                        "Re-run blind reading and `quill verify` on the current draft bytes.",
                    )
                )
            if cert_inputs.get("brief_sha256") != locked_brief_sha256:
                gate_findings.append(
                    _finding(
                        "HANDOFF.BRIEF_DIGEST_MISMATCH",
                        ("A10", "U3"),
                        "error",
                        "handoff",
                        {"brief_id": locked_brief.brief_id},
                        "Certificate was issued against a different brief digest than the controller's locked brief.",
                        (locked_brief.brief_id,),
                        "author_decision",
                        "Writer-weakened or stale brief cannot satisfy a controlled handoff.",
                        "Re-verify against the controller's locked brief (or record an author-approved brief revision).",
                    )
                )

    # 2. Check candidate brief against controller's locked brief (prevents weakening requirements).
    if candidate_brief_sha256 is not None and candidate_brief_sha256 != locked_brief_sha256:
        gate_findings.append(
            _finding(
                "HANDOFF.WEAKENED_OR_MODIFIED_BRIEF",
                ("A10", "U3"),
                "error",
                "handoff",
                {"brief_id": locked_brief.brief_id},
                "Candidate brief digest differs from the controller's immutable brief.",
                (locked_brief.brief_id,),
                "author_decision",
                "Silently editing brief obligations cannot be used to make verification pass.",
                "Use the locked brief or update the controller's brief with an explicit author-approved revision.",
            )
        )

    # 3. Check policy version freshness.
    if expected_policy_version is not None and locked_brief.requirements.policy_version != expected_policy_version:
        gate_findings.append(
            _finding(
                "HANDOFF.STALE_POLICY_VERSION",
                ("U1",),
                "error",
                "handoff",
                {"brief_id": locked_brief.brief_id},
                f"Brief policy_version {locked_brief.requirements.policy_version!r} does not match required {expected_policy_version!r}.",
                (locked_brief.brief_id,),
                "author_decision",
                "Verification used an outdated policy.",
                f"Update brief.requirements.policy_version to {expected_policy_version!r} and revalidate.",
            )
        )

    # 4. Enforce genuine independent reading origin.
    if reading is None:
        gate_findings.append(
            _finding(
                "HANDOFF.MISSING_INDEPENDENT_READING",
                ("R1", "A1"),
                "unverified",
                "handoff",
                {"file": draft_name},
                "Controlled handoff requires an independent reading; none was supplied.",
                (draft_name,),
                "unknown",
                "Handoff refuses to certify prose without an independent reconstruction.",
                "Supply a blind reading via `--observed reading.json`.",
            )
        )
    else:
        if reading.origin.kind == "self_check":
            gate_findings.append(
                _finding(
                    "HANDOFF.SELF_CHECK_REJECTED",
                    ("R1",),
                    "error",
                    "handoff",
                    {"file": draft_name},
                    "A writer self-check cannot satisfy controlled handoff independence.",
                    (reading.origin.producer,),
                    "observed_text",
                    "Writer-controlled JSON cannot establish independent reader comprehension.",
                    "Obtain an independent model or human reading with the plan withheld.",
                )
            )
        if reading.origin.kind == "simulated_fixture" and not allow_simulated_reading:
            gate_findings.append(
                _finding(
                    "HANDOFF.SIMULATED_READING_REJECTED",
                    ("R1",),
                    "unverified",
                    "handoff",
                    {"file": draft_name},
                    "Simulated fixture reading cannot satisfy production handoff unless `--allow-simulated` is explicitly passed.",
                    (reading.origin.producer,),
                    "observed_text",
                    "Offline fixtures validate code paths, not real independent reading.",
                    "Supply a real independent reading or pass `--allow-simulated` for offline tests.",
                )
            )
        if not reading.origin.blind or not reading.origin.withheld_plan:
            gate_findings.append(
                _finding(
                    "HANDOFF.NON_BLIND_READING_REJECTED",
                    ("R1",),
                    "error",
                    "handoff",
                    {"file": draft_name},
                    f"Controlled handoff requires blind=true and withheld_plan=true (got blind={reading.origin.blind}, withheld_plan={reading.origin.withheld_plan}).",
                    (reading.origin.producer,),
                    "observed_text",
                    "A reader exposed to the writer's plan is not independent.",
                    "Re-run blind reconstruction without the plan or author reasoning.",
                )
            )

    # 5. The comparison step must exist and be real (the blind reading alone cannot reach the plan).
    if reading is not None and alignment is None:
        gate_findings.append(
            _finding(
                "HANDOFF.MISSING_ALIGNMENT",
                ("R1", "A10"),
                "unverified",
                "handoff",
                {"file": draft_name},
                "Controlled handoff requires a plan alignment for the blind reading; none was supplied.",
                (draft_name,),
                "unknown",
                "Without the comparison step, surviving claims, sources and qualifications are unchecked.",
                "Build it with `quill align prompt` and pass `--alignment alignment.json`.",
            )
        )
    if alignment is not None and alignment.origin.kind == "simulated_fixture" and not allow_simulated_reading:
        gate_findings.append(
            _finding(
                "HANDOFF.SIMULATED_ALIGNMENT_REJECTED",
                ("R1",),
                "unverified",
                "handoff",
                {"file": draft_name},
                "Simulated fixture alignment cannot satisfy production handoff unless `--allow-simulated` is explicitly passed.",
                (alignment.origin.producer,),
                "inferred_alignment",
                "Offline fixtures validate code paths, not a real comparison.",
                "Supply a real alignment or pass `--allow-simulated` for offline tests.",
            )
        )

    # 6. Controller runs full deterministic verification itself (never trusts a writer-supplied pass flag).
    base_record = verify_draft(
        draft_bytes=draft_bytes,
        draft_name=draft_name,
        brief=locked_brief,
        plan=plan,
        reading=reading,
        alignment=alignment,
        against_bytes=against_bytes,
        fmt=fmt,
        brief_sha256=locked_brief_sha256,
        plan_sha256=plan_sha256,
        reading_sha256=reading_sha256,
        alignment_sha256=alignment_sha256,
        exceptions=exceptions,
    )

    # Model readings and alignments must carry the receipt `quill reader run` / `quill align run`
    # writes; a hand-written file that only claims a model origin is not accepted.
    if reading is not None and reading.origin.kind == "independent_model" and reading.origin.run is None:
        gate_findings.append(
            _finding(
                "HANDOFF.READING_ORIGIN_UNPROVEN",
                ("R1",),
                "unverified",
                "handoff",
                {"file": draft_name},
                "The reading claims an independent model origin but has no run receipt.",
                (reading.origin.producer,),
                "unknown",
                "Nothing shows what the reader was given, so its blindness rests on the file's own claim.",
                "Produce the reading with `quill reader run`, or record a human reading as `human_reader`.",
            )
        )
    if alignment is not None and alignment.origin.kind == "comparison_model" and alignment.origin.run is None:
        gate_findings.append(
            _finding(
                "HANDOFF.ALIGNMENT_ORIGIN_UNPROVEN",
                ("R1",),
                "unverified",
                "handoff",
                {"file": draft_name},
                "The alignment claims a comparison model origin but has no run receipt.",
                (alignment.origin.producer,),
                "unknown",
                "Nothing shows what the comparer was given.",
                "Produce the alignment with `quill align run`.",
            )
        )

    # A blind reading that uses plan identifiers is a warning in `verify` and a refusal here.
    leaks = [f for f in base_record.findings if f.rule_id == "VERIFY.READING_CONTAINS_PLAN_IDS"]
    if leaks:
        gate_findings.append(
            _finding(
                "HANDOFF.READING_NOT_INDEPENDENT",
                ("R1",),
                "error",
                "handoff",
                leaks[0].location,
                "The blind reading uses brief or plan identifiers, so its reader was not blind to the plan.",
                leaks[0].evidence_path,
                "observed_text",
                "A reader exposed to the writer's plan is not independent.",
                "Re-run the reading from `quill reader prompt` without the plan.",
            )
        )

    combined_findings = tuple(gate_findings) + base_record.findings
    handoff_layer = (
        "failed" if any(f.severity == "error" for f in gate_findings)
        else ("unverified" if any(f.severity == "unverified" for f in gate_findings) else "passed")
    )
    layers = dict(base_record.layers)
    layers["controlled_handoff"] = handoff_layer

    has_error = any(f.severity == "error" for f in combined_findings)
    has_unverified = any(f.severity == "unverified" for f in combined_findings)
    if has_error:
        status, exit_code = "failed", 1
    elif has_unverified:
        status, exit_code = "incomplete", 2
    else:
        status, exit_code = "passed", 0

    return VerificationRecord(
        schema_version=SCHEMA_VERSION,
        record_kind="verification_certificate",
        stage="controlled_handoff",
        status=status,
        exit_code=exit_code,
        inputs={
            **base_record.inputs,
            "locked_brief_sha256": locked_brief_sha256,
            "allow_simulated_reading": allow_simulated_reading,
        },
        checks_run=base_record.checks_run + ("controlled_handoff",),
        checks_unavailable=base_record.checks_unavailable,
        layers=layers,
        findings=combined_findings,
        summary={
            **base_record.summary,
            "handoff_accepted": status == "passed",
            "user_draft_preserved": True,
            "counts": {
                "error": sum(1 for f in combined_findings if f.severity == "error"),
                "unverified": sum(1 for f in combined_findings if f.severity == "unverified"),
                "warning": sum(1 for f in combined_findings if f.severity == "warning"),
                "advisory": sum(1 for f in combined_findings if f.severity == "advisory"),
            },
        },
        exceptions=base_record.exceptions,
    )
