# The `quill` CLI

The CLI is optional. The skill writes and edits prose without it. The CLI adds
deterministic checks that support Quill's review and, for LaTeX projects, managed
manuscripts. The [installer](install.md) sets it up with uv.

## Planning, verification, and controlled handoff

For substantial drafts or structural revisions, Quill can check an executable
argument plan before drafting and verify the drafted text against exact byte
spans, authoritative sources, and a blind independent reading afterward:

```bash
quill plan check --brief brief.json --plan plan.json --json
quill plan schema --kind all
quill plan affected --plan plan.json --changed results.evidence --json
quill reader run draft.tex --brief brief.json --host claude --out reading.json
quill align run draft.tex --brief brief.json --plan plan.json --observed reading.json --host claude --out alignment.json
quill verify draft.tex --brief brief.json --plan plan.json --observed reading.json --alignment alignment.json --json
quill handoff check draft.tex --brief locked_brief.json --plan plan.json --observed reading.json --alignment alignment.json --json
```

- **Blind reading, then alignment:** `quill reader run` sends a reader only
  the draft and the reader's task, in a fresh host session with no tools or
  project files (`quill reader prompt` prints the same prompt for a human or
  another host). The reader records spans, claims, numbers,
  and qualifications in its own words in `reading.json`. That file has no field
  for a claim, source, or move identifier, and the loader rejects one. Each
  span is identified by its verbatim quote, and `verify` locates the quote in
  the draft, so readers need not compute byte offsets. A quote that matches
  only after line breaks are reflowed still resolves, with an advisory. So does
  a quote of the typeset text of LaTeX source, such as "Section 3" for
  `Section~\ref{sec:results}` or "[4]" for `\citep{key}`, provided it has at
  least six words, at least 80% of its words match the passage, and every
  number it quotes appears in the passage (a number standing for a reference
  needs a reference there). A quote that matches more than once needs an
  `occurrence` number. Offsets, when
  given, must match the quote exactly. The certificate lists each span's
  resolved byte range. Next,
  `quill align run` (or `quill align prompt`) gives a separate comparison step
  the brief, the plan, and the finished reading. That step writes `alignment.json`, which maps each
  observation to a planned move, claim, source, or qualification, with
  `exact`, `aligned`, `alternative`, `uncertain`, or `unmapped` confidence.
  The alignment pins the draft bytes and the reading's canonical digest, so an
  edited reading or draft makes it stale. `verify` checks the reader's own
  numbers and directions against the mapped sources. It requires every observed
  quantity to be mapped. It requires every main claim and planned qualification
  to survive, and reports planned moves that were not realized as well as
  observed claims the brief does not cover. A reading that uses brief or plan
  identifiers draws a warning from `verify` and is refused at handoff.
- **Run receipts:** `reader run` and `align run` fill in the record's origin
  themselves and add a receipt: the hash of the exact prompt they sent and of
  the host transcript, which is kept beside the JSON as
  `reading.json.transcript.json`. An invalid answer is retried with the same
  prompt. `verify` rebuilds the prompt from the current draft, brief, plan,
  and reading and reports an error when the receipt names a different prompt,
  for example one that included the plan. A reading or alignment that claims a
  model origin without a receipt draws an advisory from `verify` and is not
  accepted at handoff; a human reading (`human_reader`) needs none. A receipt
  raises the cost of misreporting where a reading came from. It is not a
  signature: anyone who can write the files can forge one.
- **Strict contracts:** `brief.json`, `plan.json`, `reading.json`, and
  `alignment.json` use versioned JSON (`schema_version: "1.0"`). Loaders reject
  duplicate keys before dictionary construction, nonfinite numbers
  (`NaN`/`Infinity`), implicit type coercions, unknown fields, and empty required
  strings. Pass `-` to read a
  contract from standard input. Each contract is one set of Python dataclasses
  whose fields carry their input rules; the parser and `quill plan schema`
  both use those rules, so the published JSON Schemas accept exactly the
  shapes the CLI accepts. Rules that relate fields (unique IDs, references,
  dependent ranges) are enforced only by the CLI.
- **Exit codes:** `0` when the requested stage passes, `1` for a demonstrated
  hard violation (blocking error), and `2` for invalid inputs or an incomplete
  required assessment (such as a missing reading or alignment, an inaccessible
  source, an unassessed semantic check, or an unparseable LaTeX/Markdown
  structure). `quill plan check` explicitly labels its output `stage: "plan_only"`
  and never certifies drafted prose.
- **Controlled handoff (`quill handoff check`):** Enforces a controller-owned
  brief and policy version outside the writer. It rejects drafts modified after
  verification, weakened briefs, writer self-checks, non-blind readings, model
  readings or alignments without a run receipt, and old
  manual `quill review record` attestations (which are labeled
  `record_kind: "attestation"`, never verification certificates). Simulated
  fixture readings and alignments are rejected by default unless `--allow-simulated` is passed
  for offline testing. Blocking acceptance never deletes or locks the author's
  draft.
- **Private cache:** `quill verify --cache` stores fingerprinted certificates
  under `.quill/verify/` (Git-ignored) keyed by exact input digests and
  versions. `quill plan affected` computes the minimal reverse-dependency scope
  for local edits versus global brief changes.

## Review utilities

```bash
quill check sections/intro.tex                     # candidates for the review to judge
quill check sections/intro.tex --baseline --lines 12-30  # also changed numbers, citations, math, out-of-span edits
quill review record sections/intro.tex             # this version passed the review
quill review status                                # which files changed since their last review
```

`quill check` reports style candidates, such as defensive contrasts, stock
scaffolding, commit hashes and workspace narration, code identifiers, and leftover
markers, with the [checklist](../skills/quill/references/checklist.md) rule each
relates to. With `--against FILE` or `--baseline`, it also reports fidelity guards:
changed numbers, citations, references, and mathematics, and edits outside the
`--lines` you authorized. Lint patterns in your profile's `checks` header are
reported too. Every hit is a candidate for judgment; the counts are not a quality
score. Review records live in the project's `.quill/reviews/`, which Git ignores;
any later edit makes a record stale, and `quill review status` exits nonzero until
the file is reviewed again.

### Claude Code hooks

In Claude Code you can make the review hard to skip with two opt-in hooks. Add them
to a project's `.claude/settings.json`:

```json
{
  "hooks": {
    "PostToolUse": [{"matcher": "Edit|Write",
                     "hooks": [{"type": "command", "command": "quill hook post-edit"}]}],
    "Stop": [{"hooks": [{"type": "command", "command": "quill hook stop"}]}]
  }
}
```

After each edit of a manuscript file, `post-edit` gives the agent the `quill check`
candidates and a reminder to review. `stop` asks the agent once to finish the
review before it ends its turn while an edited file has no current review record.
Neither hook edits your files or fails the session.

## Writing-profile utilities

`quill style changes` and `quill style baseline` help Quill see your edits to text
it wrote. See [Your writing profile](personalization.md#seeing-your-edits).

## Manuscript utilities

Writing needs no setup and no `paper/` directory. For a LaTeX project that benefits
from managed manuscript versions (targets), shared source context, validation, and
submission packages:

```bash
quill init
quill new-paper --title "Example paper"
```

`quill init` adds missing configuration and template assets only. Existing files
are preserved. It does not install skills or create manuscript state. The default
`generic` venue creates `paper/manuscript` with a standard article and `plainnat`
bibliography style. Topic, contributions, paper type, and venue are optional; add
`--topic`, repeated `--contribution`, `--paper-type`, or `--venue neurips` as needed.
The generic venue also works with existing configuration files.

Creation refuses an existing target before writing files. Use `--target NAME` to
create another target, or `quill set-target NAME` to select one. Shared context and
the master bibliography are preserved when adding targets. Edit existing metadata
in `paper/<target>/target.yaml`; rerunning creation is not a metadata update.

### Importing an existing manuscript

Import an existing LaTeX manuscript without splitting or rewriting its sources:

```bash
quill import-paper /path/to/main.tex --title "Existing paper"
quill import-paper /path/to/project --title "Another version" --target revision
```

Import preserves the entry-point filename, relative paths, source bytes, nested
inputs, local styles, graphics, and bibliographies reachable through supported
literal commands. A directory with several document entry points requires selecting
the exact `.tex` file. Use `--source-root` when the compilation root differs from
the entry point's parent. Paths escaping that root, unresolved dependencies, and
dynamic paths requiring TeX expansion are rejected before creating a workspace.
Import does not merge bibliographies or copy unrelated project files. The
`--import-mode` flag records review/revision intent; it never rewrites the sources.

### Workspaces and other commands

New workspaces use `.quill/`. Projects created under Quill's former name keep their
`.pepper/` configuration; see [Migrating from Pepper](migration.md).

Other utilities are `create-journal-version`, `sync-context`, `log-decision`,
`clear-session`, `assemble`, and `version`. Assembly regenerates a managed
`main.tex`; use it only when regeneration is intended. Imported targets retain
their original entry point during assembly. Compilation requires a LaTeX
installation. Template shells and venue metadata are starting points, not verified
current submission requirements. Obtain official style files separately.

Existing projects keep their `paper/state.yaml`, shared context, source map,
bibliography, session decisions, and target files. The skill reads relevant context
without requiring it for self-contained writing.

### Validation and submission packages

`quill validate` checks each target's reachable document separately for missing
inputs, graphics, bibliographies, undefined references/citations, and duplicate
labels. Use `--target NAME` to limit the check. Comments and verbatim examples are
excluded. These are static checks of common literal LaTeX commands, not execution
of TeX macros or verification of venue requirements. Warnings identify unsupported
constructs; use compilation to verify the actual document.

`quill camera-ready` builds a fresh package containing the manuscript and its
dependencies. It copies auxiliary template styles, never the template's example
manuscript, and rejects unresolved or unsupported dependencies. A failed check or
build leaves the previous package and target stage intact. `--compile` uses
`latexmk` when available, with a `pdflatex`/BibTeX fallback. The generated
`VERIFICATION.md` distinguishes static checks from successful compilation.
