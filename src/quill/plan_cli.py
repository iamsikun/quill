"""CLI subcommands for executable argument planning, draft verification, and controlled handoff.

Commands:
- `quill plan check --brief brief.json --plan plan.json [--json] [--output cert.json]`
- `quill plan schema [--kind brief|plan|reading|alignment|verification|all]`
- `quill plan affected --plan plan.json --changed MOVE_ID [...] [--brief-changed] [--json]`
- `quill verify DRAFT --brief brief.json --plan plan.json [--observed reading.json --alignment alignment.json] [--against OLD] [--json]`
- `quill handoff check DRAFT --brief locked_brief.json --plan plan.json [--observed reading.json --alignment alignment.json] [--certificate cert.json] [--allow-simulated] [--json]`
- `quill reader prompt DRAFT --brief brief.json [--reader-id ID] [--entry-point full|opening_only]`
- `quill reader run DRAFT --brief brief.json --host claude|codex --out reading.json`
- `quill align prompt DRAFT --brief brief.json --plan plan.json --observed reading.json`
- `quill align run DRAFT --brief brief.json --plan plan.json --observed reading.json --host claude|codex --out alignment.json`
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from typing import Any

from .contracts import (
    ContractError,
    VerificationRecord,
    export_json_schemas,
    parse_brief,
    parse_exceptions,
    parse_independent_reading,
    parse_plan,
    parse_plan_alignment,
    reading_digest,
    parse_strict_json,
    sha256_bytes,
)
from . import __version__
from .handoff import VerificationCache, controlled_handoff
from .hosts import HOSTS, extract_json_object, run_host
from .plan_check import affected_moves, check_plan
from .verify import build_alignment_prompt, build_blind_reader_prompt, verify_draft


def _read_reading_and_alignment(args: argparse.Namespace):
    reading = reading_sha = alignment = alignment_sha = None
    if args.observed is not None:
        raw_reading, reading_sha = _read_json_arg(args.observed)
        reading = parse_independent_reading(raw_reading)
    if args.alignment is not None:
        raw_alignment, alignment_sha = _read_json_arg(args.alignment)
        alignment = parse_plan_alignment(raw_alignment)
    return reading, reading_sha, alignment, alignment_sha


def _read_json_arg(arg: str) -> tuple[Any, str]:
    if arg == "-":
        raw = sys.stdin.buffer.read()
    else:
        raw = Path(arg).read_bytes()
    return parse_strict_json(raw), sha256_bytes(raw)


def _format_record(record: VerificationRecord) -> str:
    lines = [
        f"stage: {record.stage} | status: {record.status} (exit {record.exit_code})",
    ]
    if record.summary.get("plan_only_notice"):
        lines.append(f"note: {record.summary['plan_only_notice']}")
    counts = record.summary.get("counts") or {}
    lines.append(
        "counts: "
        + ", ".join(f"{k}={counts.get(k, 0)}" for k in ("error", "unverified", "warning", "advisory"))
    )
    lines.append("layers: " + ", ".join(f"{k}={v}" for k, v in record.layers.items()))
    if record.checks_unavailable:
        lines.append("unavailable checks:")
        for item in record.checks_unavailable:
            lines.append(f"  - {item['check']}: {item['reason']}")
    if record.findings:
        lines.append("findings:")
        for f in record.findings:
            loc = ", ".join(f"{k}={v}" for k, v in f.location.items())
            rules = ",".join(f.checklist_rules)
            lines.append(f"  [{f.severity.upper()}] {f.rule_id} ({rules}) @ {loc}")
            lines.append(f"    condition: {f.failed_condition}")
            lines.append(f"    reader effect: {f.reader_effect}")
            lines.append(f"    repair: {f.possible_repair}")
    return "\n".join(lines) + "\n"


def _emit_record(record: VerificationRecord, *, as_json: bool, output: Path | None) -> int:
    payload = json.dumps(record.to_dict(), indent=2, ensure_ascii=False) + "\n"
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(payload, encoding="utf-8")
    if as_json:
        print(payload, end="")
    else:
        print(_format_record(record), end="")
    return record.exit_code


def _emit_contract_error(exc: ContractError, *, as_json: bool) -> int:
    if as_json:
        print(
            json.dumps(
                {
                    "status": "invalid_input",
                    "exit_code": 2,
                    "rule_id": exc.rule_id,
                    "path": exc.path,
                    "error": exc.message,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
    else:
        print(f"invalid input [{exc.rule_id}] at {exc.path}: {exc.message}", file=sys.stderr)
    return 2


def _cmd_plan_check(args: argparse.Namespace) -> int:
    try:
        raw_brief, brief_sha = _read_json_arg(args.brief)
        brief = parse_brief(raw_brief)
        raw_plan, plan_sha = _read_json_arg(args.plan)
        plan = parse_plan(raw_plan)
    except ContractError as exc:
        return _emit_contract_error(exc, as_json=args.json)
    record = check_plan(brief, plan, brief_sha256=brief_sha, plan_sha256=plan_sha)
    return _emit_record(record, as_json=args.json, output=args.output)


def _cmd_plan_schema(args: argparse.Namespace) -> int:
    schemas = export_json_schemas()
    selected = schemas if args.kind == "all" else schemas[args.kind]
    print(json.dumps(selected, indent=2, ensure_ascii=False))
    return 0


def _cmd_plan_affected(args: argparse.Namespace) -> int:
    try:
        raw_plan, _ = _read_json_arg(args.plan)
        plan = parse_plan(raw_plan)
    except ContractError as exc:
        return _emit_contract_error(exc, as_json=args.json)
    result = affected_moves(plan, args.changed, brief_changed=args.brief_changed)
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        scope = "GLOBAL" if result["global_invalidation"] else "LOCAL"
        print(f"invalidation: {scope}")
        print("affected sections: " + ", ".join(result["affected_sections"]))
        print("affected moves: " + ", ".join(result["affected_moves"]))
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    try:
        raw_brief, brief_sha = _read_json_arg(args.brief)
        brief = parse_brief(raw_brief)
        raw_plan, plan_sha = _read_json_arg(args.plan)
        plan = parse_plan(raw_plan)
        reading, reading_sha, alignment, alignment_sha = _read_reading_and_alignment(args)
        exceptions = ()
        if args.exceptions is not None:
            raw_exc, _ = _read_json_arg(args.exceptions)
            exceptions = parse_exceptions(raw_exc)
    except ContractError as exc:
        return _emit_contract_error(exc, as_json=args.json)

    draft_path = Path(args.draft)
    draft_bytes = draft_path.read_bytes()
    against_bytes = Path(args.against).read_bytes() if args.against is not None else None

    cache = None
    fp = None
    if args.cache:
        cache = VerificationCache.for_project(draft_path.resolve().parent)
        fp = cache.fingerprint(
            draft_sha256=sha256_bytes(draft_bytes),
            brief_sha256=brief_sha,
            plan_sha256=plan_sha,
            reading_sha256=reading_sha,
            policy_version=brief.requirements.policy_version,
            alignment_sha256=alignment_sha,
        )
        cached = cache.get(fp)
        if cached is not None and not args.no_cache:
            if args.output is not None:
                args.output.parent.mkdir(parents=True, exist_ok=True)
                args.output.write_text(json.dumps(cached, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            if args.json:
                print(json.dumps(cached, indent=2, ensure_ascii=False))
            else:
                print(f"cached result: stage={cached['stage']} status={cached['status']} (exit {cached['exit_code']})")
            return int(cached["exit_code"])

    record = verify_draft(
        draft_bytes=draft_bytes,
        draft_name=str(args.draft),
        brief=brief,
        plan=plan,
        reading=reading,
        alignment=alignment,
        against_bytes=against_bytes,
        fmt=args.format,
        brief_sha256=brief_sha,
        plan_sha256=plan_sha,
        reading_sha256=reading_sha,
        alignment_sha256=alignment_sha,
        exceptions=exceptions,
    )
    if cache is not None and fp is not None:
        cache.put(fp, record)
    return _emit_record(record, as_json=args.json, output=args.output)


def _cmd_handoff_check(args: argparse.Namespace) -> int:
    try:
        raw_brief, locked_sha = _read_json_arg(args.brief)
        locked_brief = parse_brief(raw_brief)
        raw_plan, plan_sha = _read_json_arg(args.plan)
        plan = parse_plan(raw_plan)
        reading, reading_sha, alignment, alignment_sha = _read_reading_and_alignment(args)
        candidate_brief_sha = None
        if args.candidate_brief is not None:
            raw_cand, candidate_brief_sha = _read_json_arg(args.candidate_brief)
            parse_brief(raw_cand)
        supplied_record = None
        if args.certificate is not None:
            supplied_record, _ = _read_json_arg(args.certificate)
        exceptions = ()
        if args.exceptions is not None:
            raw_exc, _ = _read_json_arg(args.exceptions)
            exceptions = parse_exceptions(raw_exc)
    except ContractError as exc:
        return _emit_contract_error(exc, as_json=args.json)

    draft_bytes = Path(args.draft).read_bytes()
    against_bytes = Path(args.against).read_bytes() if args.against is not None else None

    record = controlled_handoff(
        draft_bytes=draft_bytes,
        draft_name=str(args.draft),
        locked_brief=locked_brief,
        locked_brief_sha256=locked_sha,
        plan=plan,
        plan_sha256=plan_sha,
        reading=reading,
        reading_sha256=reading_sha,
        alignment=alignment,
        alignment_sha256=alignment_sha,
        candidate_brief_sha256=candidate_brief_sha,
        supplied_record=supplied_record,
        against_bytes=against_bytes,
        exceptions=exceptions,
        allow_simulated_reading=args.allow_simulated,
        expected_policy_version=args.policy_version,
        fmt=args.format,
    )
    return _emit_record(record, as_json=args.json, output=args.output)


def _cmd_reader_prompt(args: argparse.Namespace) -> int:
    try:
        raw_brief, _ = _read_json_arg(args.brief)
        brief = parse_brief(raw_brief)
    except ContractError as exc:
        return _emit_contract_error(exc, as_json=False)
    draft_path = Path(args.draft)
    raw = draft_path.read_bytes()
    text = raw.decode("utf-8", errors="strict")
    prompt = build_blind_reader_prompt(
        text,
        str(args.draft),
        sha256_bytes(raw),
        brief,
        reader_id=args.reader_id,
        entry_point=args.entry_point,
    )
    print(prompt, end="")
    return 0


def _cmd_align_prompt(args: argparse.Namespace) -> int:
    try:
        raw_brief, _ = _read_json_arg(args.brief)
        brief = parse_brief(raw_brief)
        raw_plan, _ = _read_json_arg(args.plan)
        plan = parse_plan(raw_plan)
        raw_reading, _ = _read_json_arg(args.observed)
        reading = parse_independent_reading(raw_reading)
    except ContractError as exc:
        return _emit_contract_error(exc, as_json=False)
    raw = Path(args.draft).read_bytes()
    prompt = build_alignment_prompt(raw.decode("utf-8", errors="strict"), sha256_bytes(raw), brief, plan, reading)
    print(prompt, end="")
    return 0


def _run_model_json(args: argparse.Namespace, prompt: str, tool: str, build, parse):
    """Send one fixed prompt to a fresh host session, fill the fields Quill owns, and validate.

    Each attempt resends the identical prompt, so the receipt's prompt hash stays the one
    `quill verify` can rebuild. Every attempt's transcript is kept beside the output.
    """
    out = Path(args.out)
    transcripts = []
    prompt_sha = sha256_bytes(prompt.encode("utf-8"))
    last_error = "no attempt made"
    for attempt in range(1, args.attempts + 1):
        try:
            run = run_host(args.host, prompt, timeout=args.timeout)
        except (RuntimeError, OSError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        except Exception as exc:  # subprocess.TimeoutExpired and similar
            last_error = f"attempt {attempt}: {type(exc).__name__}: {exc}"
            transcripts.append({"attempt": attempt, "error": last_error})
            continue
        transcripts.append({"attempt": attempt, "command": list(run.command), "host_version": run.host_version,
                            "exit_code": run.exit_code, "stdout": run.stdout, "stderr": run.stderr})
        if run.exit_code != 0 or not run.text:
            last_error = f"attempt {attempt}: host exited {run.exit_code} with no answer"
            continue
        try:
            raw = extract_json_object(run.text)
            receipt = {"tool": tool, "quill_version": __version__, "host": run.host,
                       "host_version": run.host_version, "prompt_sha256": prompt_sha,
                       "response_sha256": sha256_bytes(run.stdout.encode("utf-8"))}
            parsed = parse(build(raw, run, receipt))
        except (ValueError, ContractError) as exc:
            last_error = f"attempt {attempt}: {exc}"
            transcripts[-1]["rejected"] = str(exc)
            continue
        transcript_path = out.with_name(out.name + ".transcript.json")
        transcript_path.write_text(json.dumps({"prompt": prompt, "prompt_sha256": prompt_sha,
                                               "attempts": transcripts}, indent=2, ensure_ascii=False) + "\n")
        out.write_text(json.dumps(parsed.to_dict(), indent=2, ensure_ascii=False) + "\n")
        print(f"wrote {out} (attempt {attempt}; transcript {transcript_path})")
        return 0
    failed = out.with_name(out.name + ".failed.json")
    failed.write_text(json.dumps({"prompt": prompt, "prompt_sha256": prompt_sha, "attempts": transcripts},
                                 indent=2, ensure_ascii=False) + "\n")
    print(f"error: no valid answer after {args.attempts} attempt(s); last: {last_error}. Transcripts: {failed}",
          file=sys.stderr)
    return 2


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _cmd_reader_run(args: argparse.Namespace) -> int:
    try:
        raw_brief, _ = _read_json_arg(args.brief)
        brief = parse_brief(raw_brief)
    except ContractError as exc:
        return _emit_contract_error(exc, as_json=False)
    raw = Path(args.draft).read_bytes()
    draft_sha = sha256_bytes(raw)
    reader_id = args.reader_id or brief.readers[0].id
    prompt = build_blind_reader_prompt(raw.decode("utf-8", errors="strict"), str(args.draft), draft_sha, brief,
                                       reader_id=reader_id, entry_point=args.entry_point)

    def build(obj, run, receipt):
        # Quill, not the model, states what was read and how; the model supplies the observations.
        obj.update({"draft_path": str(args.draft), "draft_sha256": draft_sha, "reader_id": reader_id,
                    "entry_point": args.entry_point, "schema_version": obj.get("schema_version", "1.0")})
        obj["origin"] = {"kind": "independent_model", "blind": True, "withheld_plan": True,
                         "producer": f"{run.host} ({run.host_version})", "recorded_at": _now(), "run": receipt}
        return obj

    return _run_model_json(args, prompt, "quill reader run", build, parse_independent_reading)


def _cmd_align_run(args: argparse.Namespace) -> int:
    try:
        brief = parse_brief(_read_json_arg(args.brief)[0])
        plan = parse_plan(_read_json_arg(args.plan)[0])
        reading = parse_independent_reading(_read_json_arg(args.observed)[0])
    except ContractError as exc:
        return _emit_contract_error(exc, as_json=False)
    raw = Path(args.draft).read_bytes()
    draft_sha = sha256_bytes(raw)
    prompt = build_alignment_prompt(raw.decode("utf-8", errors="strict"), draft_sha, brief, plan, reading)

    def build(obj, run, receipt):
        obj.update({"draft_sha256": draft_sha, "reading_digest": reading_digest(reading), "brief_id": brief.brief_id,
                    "plan_id": plan.plan_id, "schema_version": obj.get("schema_version", "1.0")})
        obj["origin"] = {"kind": "comparison_model", "producer": f"{run.host} ({run.host_version})",
                         "recorded_at": _now(), "run": receipt}
        return obj

    return _run_model_json(args, prompt, "quill align run", build, parse_plan_alignment)


def _add_run_options(parser) -> None:
    parser.add_argument("--host", choices=HOSTS, required=True, help="Host CLI to run the model in (already signed in)")
    parser.add_argument("--out", required=True, help="Where to write the JSON; the transcript goes beside it")
    parser.add_argument("--timeout", type=int, default=900, help="Seconds per attempt")
    parser.add_argument("--attempts", type=int, default=2, help="Fresh attempts with the same prompt if an answer is invalid")


def add_parsers(subparsers) -> None:
    plan_parser = subparsers.add_parser("plan", help="Validate executable argument plans and export schemas")
    plan_actions = plan_parser.add_subparsers(dest="plan_action", required=True)

    pcheck = plan_actions.add_parser("check", help="Run deterministic pre-draft checks on brief.json + plan.json")
    pcheck.add_argument("--brief", required=True, help="Path to brief.json (or '-' for stdin)")
    pcheck.add_argument("--plan", required=True, help="Path to plan.json (or '-' for stdin)")
    pcheck.add_argument("--json", action="store_true", help="Emit machine-readable verification JSON")
    pcheck.add_argument("--output", type=Path, help="Optional path to write verification record JSON")
    pcheck.set_defaults(func=_cmd_plan_check)

    pschema = plan_actions.add_parser("schema", help="Print generated JSON Schema for Quill contracts")
    pschema.add_argument("--kind", choices=("brief", "plan", "reading", "alignment", "verification", "all"), default="all")
    pschema.set_defaults(func=_cmd_plan_schema)

    paffected = plan_actions.add_parser("affected", help="Compute reverse-dependency invalidation set")
    paffected.add_argument("--plan", required=True, help="Path to plan.json")
    paffected.add_argument("--changed", nargs="*", default=[], help="Changed move IDs")
    paffected.add_argument("--brief-changed", action="store_true", help="Flag global brief/main-message change")
    paffected.add_argument("--json", action="store_true", help="Machine-readable JSON output")
    paffected.set_defaults(func=_cmd_plan_affected)

    verify_parser = subparsers.add_parser(
        "verify", help="Verify a draft against brief, plan, exact spans, and independent reading"
    )
    verify_parser.add_argument("draft", help="Draft file path (.tex, .md, etc.)")
    verify_parser.add_argument("--brief", required=True, help="Path to brief.json")
    verify_parser.add_argument("--plan", required=True, help="Path to plan.json")
    verify_parser.add_argument("--observed", help="Path to the blind reading JSON (required for complete pass)")
    verify_parser.add_argument("--alignment", help="Path to the plan alignment JSON for that reading (required for complete pass)")
    verify_parser.add_argument("--against", help="Optional earlier draft for exact scope and numeric-order diff")
    verify_parser.add_argument("--exceptions", help="Optional JSON file of author-approved exceptions")
    verify_parser.add_argument("--format", choices=("auto", "latex", "markdown"), default="auto")
    verify_parser.add_argument("--cache", action="store_true", help="Store/reuse fingerprinted result in .quill/verify")
    verify_parser.add_argument("--no-cache", action="store_true", help="Bypass cached result when --cache is set")
    verify_parser.add_argument("--json", action="store_true", help="Machine-readable JSON output")
    verify_parser.add_argument("--output", type=Path, help="Write verification certificate JSON")
    verify_parser.set_defaults(func=_cmd_verify)

    handoff_parser = subparsers.add_parser("handoff", help="Controlled handoff enforcement gate")
    handoff_actions = handoff_parser.add_subparsers(dest="handoff_action", required=True)
    hcheck = handoff_actions.add_parser(
        "check", help="Enforce controller-owned brief, verified draft bytes, and blind independent reading"
    )
    hcheck.add_argument("draft", help="Draft file path")
    hcheck.add_argument("--brief", required=True, help="Controller's locked brief.json")
    hcheck.add_argument("--plan", required=True, help="Path to plan.json")
    hcheck.add_argument("--observed", help="Path to blind independent reading JSON")
    hcheck.add_argument("--alignment", help="Path to the plan alignment JSON for that reading")
    hcheck.add_argument("--candidate-brief", help="Optional writer-submitted brief to verify against locked brief")
    hcheck.add_argument("--certificate", help="Optional verification certificate (rejects legacy attestations)")
    hcheck.add_argument("--against", help="Optional earlier draft for scope diff")
    hcheck.add_argument("--exceptions", help="Optional author-approved exceptions JSON")
    hcheck.add_argument("--policy-version", help="Required policy_version string")
    hcheck.add_argument("--allow-simulated", action="store_true",
                        help="Allow simulated_fixture readings and alignments (offline testing)")
    hcheck.add_argument("--format", choices=("auto", "latex", "markdown"), default="auto")
    hcheck.add_argument("--json", action="store_true", help="Machine-readable JSON output")
    hcheck.add_argument("--output", type=Path, help="Write handoff certificate JSON")
    hcheck.set_defaults(func=_cmd_handoff_check)

    reader_parser = subparsers.add_parser("reader", help="Blind independent-reader prompt utilities")
    reader_actions = reader_parser.add_subparsers(dest="reader_action", required=True)
    rprompt = reader_actions.add_parser("prompt", help="Build a blind reader prompt withholding plan and grading fields")
    rprompt.add_argument("draft", help="Draft file path")
    rprompt.add_argument("--brief", required=True, help="Path to brief.json")
    rprompt.add_argument("--reader-id", help="Reader profile ID (defaults to first reader)")
    rprompt.add_argument("--entry-point", default="full", help="Entry point (e.g. full, opening_only, table_note)")
    rprompt.set_defaults(func=_cmd_reader_prompt)
    rrun = reader_actions.add_parser(
        "run", help="Run the blind prompt in a fresh tool-less host session and record a receipt")
    rrun.add_argument("draft", help="Draft file path")
    rrun.add_argument("--brief", required=True, help="Path to brief.json")
    rrun.add_argument("--reader-id", help="Reader profile ID (defaults to first reader)")
    rrun.add_argument("--entry-point", default="full", help="Entry point (e.g. full, opening_only, table_note)")
    _add_run_options(rrun)
    rrun.set_defaults(func=_cmd_reader_run)

    align_parser = subparsers.add_parser("align", help="Compare a blind reading with the plan")
    align_actions = align_parser.add_subparsers(dest="align_action", required=True)
    aprompt = align_actions.add_parser(
        "prompt", help="Build the comparison prompt that maps a finished blind reading onto the brief and plan"
    )
    aprompt.add_argument("draft", help="Draft file path")
    aprompt.add_argument("--brief", required=True, help="Path to brief.json")
    aprompt.add_argument("--plan", required=True, help="Path to plan.json")
    aprompt.add_argument("--observed", required=True, help="Path to the blind reading JSON")
    aprompt.set_defaults(func=_cmd_align_prompt)
    arun = align_actions.add_parser(
        "run", help="Run the comparison prompt in a fresh tool-less host session and record a receipt")
    arun.add_argument("draft", help="Draft file path")
    arun.add_argument("--brief", required=True, help="Path to brief.json")
    arun.add_argument("--plan", required=True, help="Path to plan.json")
    arun.add_argument("--observed", required=True, help="Path to the blind reading JSON")
    _add_run_options(arun)
    arun.set_defaults(func=_cmd_align_run)
