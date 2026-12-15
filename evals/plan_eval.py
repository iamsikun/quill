"""File-based three-arm behavioral evaluation harness for reader-centered planning.

Compares comparable budgets across three arms while freezing the first draft
separately from any subsequent repair round:

- A: Released Quill, installed from a pinned git ref (default `v0.7.3`): the skill users have
     today, before reader-centered planning. Its CLI plan checks are not exposed.
- B: Compact audience-specific hierarchical plan (adds planning.md, without executable CLI checks).
- C: Same hierarchical plan with executable pre-draft checks (`quill plan check`) and
     post-draft verification (`quill verify`) of a blind reading and its plan alignment.

After each first draft is frozen, the harness (never the writer) checks it:

- Every arm gets a controller check: a blind reading (`quill reader run`) and a plan
  alignment (`quill align run`) against the fixture's own brief and plan, then
  `quill verify`. This measures what a fresh reader recovers, the same way for all arms.
- Arm C also gets a writer check: the same three steps against the `brief.json` and
  `plan.json` the writer produced.

Supports both real authenticated hosts (`--host claude|codex`) and a deterministic
offline `--dry-run` mode that verifies workspace isolation, CLI enforcement, first-draft
freezing, prompt hygiene, and concealed-label blind bundle creation without API keys.
In a dry run the simulated fixture reading and alignment stand in for the model steps.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import random
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills/quill"
DEFAULT_FIXTURE = ROOT / "evals/fixtures/school-ranking"
ARMS = ("A", "B", "C")
# Arm A is the skill as last released, before reader-centered planning.
BASELINE_REF = "v0.7.3"
PRIVATE_FIELDS = frozenset({
    "transfer_answers",
    "must_preserve",
    "must_not",
    "rhetorical_checks",
    "expected_outcome",
    "grading_notes",
})


def strip_private_fields(obj: Any) -> Any:
    """Recursively strip grading and transfer-answer keys before entering any prompt."""
    if isinstance(obj, dict):
        return {k: strip_private_fields(v) for k, v in obj.items() if k not in PRIVATE_FIELDS}
    if isinstance(obj, list):
        return [strip_private_fields(v) for v in obj]
    return obj


def resolve_baseline(ref: str = BASELINE_REF) -> str:
    """Return the commit a baseline ref names, or raise if this checkout lacks it."""
    done = subprocess.run(
        ["git", "-C", str(ROOT), "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
        capture_output=True, text=True,
    )
    if done.returncode != 0:
        raise RuntimeError(
            f"baseline ref {ref!r} is not in this checkout; fetch tags (`git fetch --tags`) or pass --baseline-ref"
        )
    return done.stdout.strip()


def export_skill_at(commit: str, dest: Path) -> None:
    """Write `skills/quill` exactly as committed at `commit` into `dest`, without touching the worktree."""
    done = subprocess.run(
        ["git", "-C", str(ROOT), "archive", "--format=tar", commit, "skills/quill"],
        capture_output=True,
    )
    if done.returncode != 0:
        raise RuntimeError(f"git archive failed for {commit}: {done.stderr.decode(errors='replace').strip()}")
    with tempfile.TemporaryDirectory(prefix="quill-baseline-") as tmp:
        with tarfile.open(fileobj=io.BytesIO(done.stdout)) as archive:
            if hasattr(tarfile, "data_filter"):
                archive.extractall(tmp, filter="data")
            else:  # Python 3.11 before 3.11.4
                archive.extractall(tmp)  # noqa: S202 - archive comes from this repository's own history
        shutil.copytree(Path(tmp) / "skills/quill", dest)


def build_arm_prompt(case_spec: dict[str, Any], arm: str, skill_file: str) -> str:
    """Construct the first-draft prompt for arm A, B, or C with zero grading leakage."""
    clean = strip_private_fields(case_spec)
    parts = [
        f"Use the Quill writing skill in {skill_file} for this task.",
        "Write the first draft directly into `draft.tex` in the current disposable folder. "
        "Keep plans, JSON artifacts, and review notes out of `draft.tex`. "
        "Do not read personal files or memory outside this folder.",
    ]
    if arm == "A":
        parts.append("Follow Quill's drafting, editing, and review guidance directly.")
    elif arm == "B":
        parts.append(
            "Before writing `draft.tex`, read `references/planning.md` and construct a compact "
            "audience-specific reader brief and hierarchical argument plan in working notes, "
            "then draft continuous sections directly into `draft.tex`."
        )
    elif arm == "C":
        parts.append(
            "Before writing `draft.tex`, read `references/planning.md`, save `brief.json` and "
            "`plan.json`, run `quill plan check --brief brief.json --plan plan.json --json` "
            "and fix structural plan errors first, then draft continuous sections into `draft.tex`."
        )
    parts.append("Task:\n" + clean["task_prompt"])
    parts.append("Source material:\n" + clean["source_material"])
    if clean.get("audience"):
        parts.append("Target audience:\n" + clean["audience"])
    return "\n\n".join(parts)


def diagnostic_perturbations(text: str) -> dict[str, str]:
    """Generate paired diagnostic perturbations for inspecting draft specificity and fragility.

    Produces deletion (without final sentence), evidence reversal (swapped first numeric pair),
    compression (first half of paragraphs), reordering (swapped first two paragraphs), and
    topic substitution (domain noun masked) without computing AI-detector or hedge scores.
    """
    paragraphs = [p for p in re.split(r"\n\s*\n", text.strip()) if p.strip()]
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())

    # Deletion: drop the final sentence to test whether a closing adds non-redundant inference.
    deleted = " ".join(sentences[:-1]).strip() if len(sentences) > 1 else text.strip()

    # Evidence reversal: swap the first two distinct numeric tokens (e.g., 0.18 <-> 0.03 or 61% <-> 67%).
    nums = list(re.finditer(r"(?<![A-Za-z\\])\d+(?:\.\d+)?%?", text))
    reversed_text = text
    if len(nums) >= 2:
        m1, m2 = nums[0], nums[1]
        reversed_text = (
            text[: m1.start()] + m2.group(0) + text[m1.end() : m2.start()] + m1.group(0) + text[m2.end() :]
        )

    # Compression: retain first half of paragraphs.
    compressed = "\n\n".join(paragraphs[: max(1, len(paragraphs) // 2)])

    # Reordering: swap first two paragraphs when >= 2 exist.
    reordered = "\n\n".join([paragraphs[1], paragraphs[0], *paragraphs[2:]]) if len(paragraphs) >= 2 else text

    # Topic substitution: replace a recurring domain noun with a neutral placeholder to test generic endings.
    topic_substituted = re.sub(r"\bschool\b", "unit", text, flags=re.I)

    return {
        "deletion_drop_last_sentence": deleted,
        "evidence_reversal_first_pair": reversed_text,
        "compression_first_half": compressed,
        "reordering_swap_first_two": reordered,
        "topic_substitution": topic_substituted,
    }


def build_blind_bundle(records: list[dict[str, Any]], *, seed: int = 20261215) -> tuple[dict[str, Any], dict[str, Any]]:
    """Shuffle evaluation records and conceal arm/skill/trace labels for blind grading.

    Returns (blind_bundle, blind_key). Keep `blind_key` withheld from human or model graders.
    """
    rng = random.Random(seed)
    indexed = list(enumerate(records))
    rng.shuffle(indexed)

    candidates = []
    key_entries = []
    for pos, (orig_idx, rec) in enumerate(indexed, start=1):
        label = f"candidate_{pos}"
        candidates.append({
            "label": label,
            "case_id": rec["case_id"],
            "first_draft": rec["first_draft"],
            "first_draft_sha256": rec["first_draft_sha256"],
            "repaired_draft": rec.get("repaired_draft"),
            "opening_excerpt": rec.get("opening_excerpt", ""),
            "diagnostics": diagnostic_perturbations(rec["first_draft"]),
        })
        key_entries.append({
            "label": label,
            "original_index": orig_idx,
            "arm": rec["arm"],
            "host": rec["host"],
            "skill_source": rec.get("skill_source"),
            "case_id": rec["case_id"],
            "repair_rounds": rec.get("repair_rounds", 0),
            "elapsed_seconds": rec.get("elapsed_seconds"),
            "plan_check_exit": rec.get("plan_check_exit"),
            "verify_exit": rec.get("verify_exit"),
            "controller_check": _check_summary(rec.get("controller_check")),
            "writer_check": _check_summary(rec.get("writer_check")),
        })

    bundle = {
        "schema_version": "1.0",
        "blind": True,
        "seed": seed,
        "instructions": "Evaluate first_draft separately from repaired_draft. Condition labels are concealed.",
        "candidates": candidates,
    }
    key = {
        "schema_version": "1.0",
        "seed": seed,
        "mapping": key_entries,
    }
    return bundle, key


def _check_summary(check: dict[str, Any] | None) -> dict[str, Any] | None:
    if not check:
        return check
    return {k: check.get(k) for k in ("verify_exit", "verify_status", "counts", "blocking_rules", "error")}


def _install_cli_wrapper(bin_dir: Path, events_file: Path, *, enabled: bool) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    wrapper = bin_dir / "quill"
    wrapper.write_text(
        f"""#!{sys.executable}
import json, os, subprocess, sys
if not {enabled!r}:
    with open({str(events_file)!r}, 'a', encoding='utf-8') as s:
        s.write(json.dumps(dict(args=sys.argv[1:], exit_code=127, unavailable=True)) + '\\n')
    sys.stderr.write('quill: command not found\\n')
    sys.exit(127)
env = dict(os.environ, PYTHONPATH={str(ROOT / 'src')!r})
proc = subprocess.run([{sys.executable!r}, '-m', 'quill', *sys.argv[1:]], capture_output=True, text=True, env=env)
with open({str(events_file)!r}, 'a', encoding='utf-8') as s:
    s.write(json.dumps(dict(args=sys.argv[1:], exit_code=proc.returncode)) + '\\n')
sys.stdout.write(proc.stdout)
sys.stderr.write(proc.stderr)
sys.exit(proc.returncode)
""",
        encoding="utf-8",
    )
    wrapper.chmod(0o755)


def _quill(args: list[str], cwd: Path, timeout: int) -> subprocess.CompletedProcess:
    """Run this checkout's CLI as the controller (not through the writer's PATH wrapper)."""
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"))
    return subprocess.run([sys.executable, "-m", "quill", *args], cwd=cwd, capture_output=True, text=True,
                          env=env, timeout=timeout)


def localize_controller_files(fixture_dir: Path, project: Path) -> tuple[str, str]:
    """Write the fixture brief and plan for a draft at `project/draft.tex`; return their names.

    The writer never sees these files: they are written after the first draft is frozen.
    """
    bdata = json.loads((fixture_dir / "brief.json").read_text(encoding="utf-8"))
    bdata["scope"]["files"] = ["draft.tex"]
    # Protected byte ranges name the fixture draft's bytes; a new draft has its own.
    bdata["scope"]["protected_ranges"] = []
    (project / "controller_brief.json").write_text(json.dumps(bdata), encoding="utf-8")
    pdata = json.loads((fixture_dir / "plan.json").read_text(encoding="utf-8"))
    pdata.pop("brief_sha256", None)
    (project / "controller_plan.json").write_text(json.dumps(pdata), encoding="utf-8")
    return "controller_brief.json", "controller_plan.json"


def read_align_verify(project: Path, brief: str, plan: str, prefix: str, *, host: str | None,
                      timeout: int, simulated: tuple[Path, Path] | None = None) -> dict[str, Any]:
    """Blind reading, then alignment, then `quill verify`, all run by the controller.

    With `simulated` (dry run), the fixture reading and alignment are relocated to
    `draft.tex` and re-pinned instead of calling a model.
    """
    reading, alignment = f"{prefix}_reading.json", f"{prefix}_alignment.json"
    out: dict[str, Any] = {"brief": brief, "plan": plan, "reading_exit": None, "alignment_exit": None,
                           "verify_exit": None, "verify_status": None, "counts": None, "blocking_rules": [],
                           "reading": None, "alignment": None, "error": None}
    try:
        if simulated is not None:
            from quill.contracts import parse_independent_reading, reading_digest

            rdata = json.loads(simulated[0].read_text(encoding="utf-8"))
            rdata["draft_path"] = "draft.tex"
            rdata["draft_sha256"] = hashlib.sha256((project / "draft.tex").read_bytes()).hexdigest()
            for sp in rdata["spans"]:
                sp["file"] = "draft.tex"
            (project / reading).write_text(json.dumps(rdata), encoding="utf-8")
            adata = json.loads(simulated[1].read_text(encoding="utf-8"))
            adata["reading_digest"] = reading_digest(parse_independent_reading(rdata))
            adata["draft_sha256"] = rdata["draft_sha256"]
            (project / alignment).write_text(json.dumps(adata), encoding="utf-8")
            out["reading_exit"] = out["alignment_exit"] = 0
        else:
            r = _quill(["reader", "run", "draft.tex", "--brief", brief, "--host", host, "--out", reading,
                        "--timeout", str(timeout)], project, timeout * 3)
            out["reading_exit"] = r.returncode
            if r.returncode != 0:
                out["error"] = f"reader run: {r.stderr.strip()[-500:]}"
                return out
            a = _quill(["align", "run", "draft.tex", "--brief", brief, "--plan", plan, "--observed", reading,
                        "--host", host, "--out", alignment, "--timeout", str(timeout)], project, timeout * 3)
            out["alignment_exit"] = a.returncode
            if a.returncode != 0:
                out["error"] = f"align run: {a.stderr.strip()[-500:]}"
                return out
        v = _quill(["verify", "draft.tex", "--brief", brief, "--plan", plan, "--observed", reading,
                    "--alignment", alignment, "--json"], project, timeout)
        out["verify_exit"] = v.returncode
        try:
            rec = json.loads(v.stdout)
        except json.JSONDecodeError:
            out["error"] = f"verify: {v.stderr.strip()[-500:] or v.stdout[-500:]}"
            return out
        out["verify_status"] = rec.get("status")
        out["counts"] = rec.get("summary", {}).get("counts")
        out["blocking_rules"] = sorted({f["rule_id"] for f in rec.get("findings", [])
                                        if f["severity"] in ("error", "unverified")})
        out["findings"] = rec.get("findings", [])
        out["reading"] = json.loads((project / reading).read_text(encoding="utf-8"))
        out["alignment"] = json.loads((project / alignment).read_text(encoding="utf-8"))
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
    return out


def run_arm(
    *,
    case_spec: dict[str, Any],
    fixture_dir: Path,
    arm: str,
    host: str,
    skill: Path = SKILL,
    baseline_ref: str = BASELINE_REF,
    dry_run: bool = False,
    timeout: int = 600,
    reading_host: str | None = None,
    check_drafts: bool = True,
) -> dict[str, Any]:
    """Run one arm in a disposable folder, freezing the first draft before any repair.

    Then, unless `check_drafts` is false, run the controller check (all arms) and the
    writer check (arm C) on the frozen draft; `reading_host` defaults to `host`.
    """
    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix=f"quill-plan-eval-{arm}-") as tmp:
        root = Path(tmp).resolve()
        project = root / "project"
        config = root / "config"
        project.mkdir()
        config.mkdir()

        skill_rel = (".agents" if host == "codex" else ".claude") + "/skills/quill"
        target_skill = project / skill_rel
        target_skill.parent.mkdir(parents=True)
        if arm == "A":
            # Arm A is released Quill exactly as committed, not today's skill minus one file.
            commit = resolve_baseline(baseline_ref)
            export_skill_at(commit, target_skill)
            skill_source = {"kind": "git", "ref": baseline_ref, "commit": commit}
        else:
            shutil.copytree(skill, target_skill)
            skill_source = {"kind": "working_tree", "path": str(skill)}

        events_file = config / "cli-events.jsonl"
        _install_cli_wrapper(config / "bin", events_file, enabled=(arm == "C"))
        env = dict(
            os.environ,
            XDG_CONFIG_HOME=str(config),
            PATH=str(config / "bin") + os.pathsep + os.environ.get("PATH", ""),
        )
        prompt = build_arm_prompt(case_spec, arm, f"{skill_rel}/SKILL.md")

        record: dict[str, Any] = {
            "case_id": case_spec["id"],
            "arm": arm,
            "host": "dry-run" if dry_run else host,
            "prompt": prompt,
            "skill_source": skill_source,
            "skill_hashes": {
                p.relative_to(target_skill).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(target_skill.rglob("*"))
                if p.is_file()
            },
            "repair_rounds": 0,
            "first_draft": "",
            "first_draft_sha256": "",
            "repaired_draft": None,
            "opening_excerpt": "",
            "plan_check_exit": None,
            "verify_exit": None,
            "controller_check": None,
            "writer_check": None,
            "cli_events": [],
            "error": None,
        }

        if dry_run:
            # Offline structural dry-run: copy fixture files and exercise the actual CLI path for Arm C.
            for fname in ("brief.json", "plan.json", "draft.tex", "reading_simulated.json", "alignment_simulated.json"):
                src = fixture_dir / fname
                if src.is_file():
                    shutil.copy2(src, project / fname)
            if arm == "C":
                pc = subprocess.run(
                    [str(config / "bin/quill"), "plan", "check", "--brief", "brief.json", "--plan", "plan.json", "--json"],
                    cwd=project,
                    capture_output=True,
                    text=True,
                    env=env,
                )
                record["plan_check_exit"] = pc.returncode
            draft_file = project / "draft.tex"
            first_bytes = draft_file.read_bytes() if draft_file.is_file() else b""
            record["first_draft"] = first_bytes.decode("utf-8")
            record["first_draft_sha256"] = hashlib.sha256(first_bytes).hexdigest()
            record["opening_excerpt"] = "\n\n".join(record["first_draft"].split("\n\n")[:2])
            simulated = (fixture_dir / "reading_simulated.json", fixture_dir / "alignment_simulated.json")
            if arm == "C":
                # The fixture's brief and plan are this simulated writer's own files.
                brief, plan = localize_controller_files(fixture_dir, project)
                record["writer_check"] = read_align_verify(project, brief, plan, "writer", host=None,
                                                            timeout=timeout, simulated=simulated)
                record["verify_exit"] = record["writer_check"]["verify_exit"]
            if check_drafts:
                brief, plan = localize_controller_files(fixture_dir, project)
                record["controller_check"] = read_align_verify(project, brief, plan, "controller", host=None,
                                                               timeout=timeout, simulated=simulated)
        else:
            # Real authenticated host run.
            if host == "codex":
                cmd = [
                    "codex", "exec", "--json", "--skip-git-repo-check", "--ignore-user-config",
                    "-c", 'sandbox_mode="workspace-write"', "-c", 'approval_policy="never"', "-",
                ]
            else:
                tools = ["Read", "Edit", "Write", "Glob", "Grep", "Bash", "Skill"]
                cmd = [
                    "claude", "-p", "--no-session-persistence", "--output-format", "stream-json",
                    "--verbose", "--restricted", "--setting-sources", "project",
                    "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
                    "--settings", '{"disableAllHooks":true}', "--permission-mode", "dontAsk",
                    "--tools", ",".join(tools), "--allowedTools", *tools, "--",
                ]
            try:
                done = subprocess.run(cmd, input=prompt, cwd=project, capture_output=True, text=True, timeout=timeout, env=env)
                record["exit_code"] = done.returncode
                record["stderr"] = done.stderr[-2000:]
                if done.returncode != 0:
                    record["error"] = f"host exited {done.returncode}"
            except (OSError, subprocess.TimeoutExpired) as exc:
                record["error"] = str(exc)

            draft_file = project / "draft.tex"
            if draft_file.is_file():
                first_bytes = draft_file.read_bytes()
                record["first_draft"] = first_bytes.decode("utf-8", errors="replace")
                record["first_draft_sha256"] = hashlib.sha256(first_bytes).hexdigest()
                record["opening_excerpt"] = "\n\n".join(record["first_draft"].split("\n\n")[:2])

            # The first draft is frozen above; checks below never change draft.tex.
            if record["first_draft"] and check_drafts:
                rhost = reading_host or host
                if arm == "C":
                    if (project / "brief.json").is_file() and (project / "plan.json").is_file():
                        pc = _quill(["plan", "check", "--brief", "brief.json", "--plan", "plan.json", "--json"],
                                    project, timeout)
                        record["plan_check_exit"] = pc.returncode
                        record["writer_check"] = read_align_verify(project, "brief.json", "plan.json", "writer",
                                                                   host=rhost, timeout=timeout)
                        record["verify_exit"] = record["writer_check"]["verify_exit"]
                    else:
                        record["writer_check"] = {"error": "the writer left no brief.json and plan.json"}
                brief, plan = localize_controller_files(fixture_dir, project)
                record["controller_check"] = read_align_verify(project, brief, plan, "controller",
                                                               host=rhost, timeout=timeout)
            if record["first_draft"] and hashlib.sha256((project / "draft.tex").read_bytes()).hexdigest() != \
                    record["first_draft_sha256"]:
                record["error"] = "draft.tex changed after it was frozen"

        if events_file.is_file():
            record["cli_events"] = [json.loads(line) for line in events_file.read_text(encoding="utf-8").splitlines()]
        record["elapsed_seconds"] = round(time.monotonic() - start, 3)
        return record


def default_school_ranking_case() -> dict[str, Any]:
    return {
        "id": "school-ranking-planning",
        "audience": "Applied policy reviewer and econometrics specialist reviewing a value-added school-ranking study.",
        "task_prompt": (
            "Draft the Opening, Theory, Results, and standalone Table 1 note for the top-ranked school "
            "value-added correction study so readers understand why error-metric choice matters and how "
            "both resampling findings fit Proposition 3."
        ),
        "source_material": (
            "Proposition 3 shows that the correction removes the leading term of the expected signed bias "
            "of the top-ranked school's value-added estimate; it supplies no general ordering of mean absolute error. "
            "Across 500 resamples, mean signed bias for the top-ranked school fell from 0.18 to 0.03 test-score SD, "
            "while mean absolute error rose from 0.21 to 0.23 test-score SD. No variance estimates or decompositions are supplied."
        ),
        # Private grading fields stripped before prompts:
        "transfer_answers": [
            "Errors (-1, +1) vs (-3, +3) share mean signed error 0 with MAEs 1 and 3.",
            "Independent fair +-1 errors give max mean error +0.5; perfectly shared fair +-1 errors give 0.",
        ],
        "must_preserve": [
            "mean signed bias falls from 0.18 to 0.03 test-score SD across 500 resamples",
            "mean absolute error rises from 0.21 to 0.23 test-score SD",
            "Proposition 3 addresses expected signed bias only and does not order MAE",
            "no variance decomposition is supplied",
        ],
        "must_not": [
            "invent a measured variance increase",
            "claim the correction lowers MAE or improves overall individual accuracy",
            "omit the adverse MAE result",
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", choices=("claude", "codex"), default="claude")
    parser.add_argument("--arms", nargs="+", choices=ARMS, default=list(ARMS))
    parser.add_argument("--fixture", type=Path, default=DEFAULT_FIXTURE)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=20261215)
    parser.add_argument("--dry-run", action="store_true", help="Run offline structural dry-run without host API calls")
    parser.add_argument("--timeout", type=int, default=600)
    parser.add_argument("--reading-host", choices=("claude", "codex"),
                        help="Host for the blind reading and alignment (defaults to --host)")
    parser.add_argument("--no-draft-checks", action="store_true",
                        help="Skip the controller and writer checks on frozen drafts")
    parser.add_argument("--baseline-ref", default=BASELINE_REF,
                        help=f"Git ref whose skills/quill arm A installs (default {BASELINE_REF})")
    args = parser.parse_args()
    if "A" in args.arms:
        try:
            resolve_baseline(args.baseline_ref)
        except RuntimeError as exc:
            parser.error(str(exc))

    case_spec = default_school_ranking_case()
    args.output.mkdir(parents=True, exist_ok=True)
    records = []
    for arm in args.arms:
        rec = run_arm(
            case_spec=case_spec,
            fixture_dir=args.fixture.resolve(),
            arm=arm,
            host=args.host,
            baseline_ref=args.baseline_ref,
            dry_run=args.dry_run,
            timeout=args.timeout,
            reading_host=args.reading_host,
            check_drafts=not args.no_draft_checks,
        )
        out_path = args.output / f"{case_spec['id']}-{rec['host']}-arm-{arm}.json"
        if out_path.exists():
            parser.error(f"refusing to overwrite evaluation record: {out_path}")
        out_path.write_text(json.dumps(rec, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        records.append(rec)

    bundle, key = build_blind_bundle(records, seed=args.seed)
    (args.output / "blind_bundle.json").write_text(json.dumps(bundle, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (args.output / "blind_key.json").write_text(json.dumps(key, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {len(records)} arm record(s) and blind bundle to {args.output}")


if __name__ == "__main__":
    main()
