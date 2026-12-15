# Reader-centered planning

Correctness is the floor. Substantial academic writing should change how a
specific community of readers understands a problem, with particular attention
to the editors and reviewers of the target venue. Plan top-down before writing
prose so structural gaps fail cheaply in the outline rather than in rewrites.

## Scale by task

- **Copyedit or local polish:** No plan needed. Protect scope and meaning (U1–U3).
- **Paragraph edit:** Recover the surrounding section's goal and preserve the
  links into and out of the paragraph.
- **Substantial draft or structural revision:** Build the compact reader brief
  and executable argument plan below before drafting continuous sections.
- **Exploratory draft:** Permit unresolved questions and mark them explicitly
  rather than forcing premature closure.
- **Review only:** Leave every file unchanged (R2).

Neither a CLI nor a managed workspace is required. Use this framework in working
context without a CLI, or serialize `brief.json` and `plan.json` when the
`quill` CLI is available.

## 1. Compact reader brief

Before outlining sections, record only what the task actually requires (do not
ask for a venue or confirmation when supplied material is sufficient):

- **Readers:** For each relevant audience (such as an applied reviewer and a
  specialist), record their task, prior knowledge, current view or uncertainty,
  consequential problem, stakes (what they stand to lose or gain), desired
  change, strongest plausible objection, and a transfer question they should be
  able to answer after reading.
- **Main and supporting messages:** Rank the central claim and supporting
  claims, with conditions and authorized sources.
- **Evidence and provenance:** Bind quantitative claims to concrete source
  records (metric, baseline, value, units, setting, population, direction, and
  qualifications). Keep supplied facts, venue observations, author decisions,
  and working hypotheses distinct. Never invent consensus, disagreement, or
  unmeasured mechanisms (U1, A6).
- **Protected content and hard limits:** Record verbatim spans (theorems,
  templates, checklists) and any explicit user length or scope boundaries (U3).

## 2. Plan backward from the change

Ask what would cause a competent skeptical reader to update their view, and
which reasoning or evidence that requires. Only then choose a presentation
order:

1. **Hierarchy:** Plan sections, provisional paragraph counts, plain-language
   objectives, what belongs in an appendix, and where the central result earns
   attention. Treat provisional counts and default word targets as planning
   aids to reconsider—never as quotas that invite filler (A9).
2. **Three independent relations:** Physical order, intellectual justification,
   and rhetorical purpose can differ:
   - **Reading order:** Track what each move requires from prior knowledge or
     earlier moves (`requires`, `introduces`, `assumes`, `expires`, `previews`,
     `asks`, `resolves`). A preview opens an obligation due at a real
     destination; a preview cannot establish a proof or resolve another preview
     (A3, A6, A10).
   - **Support (order-independent):** Bind claims to authoritative sources or
     grounded derivations using AND (joint premises) and OR (alternative
     sufficient grounds). A summary or restatement adds no independent evidence
     (A2, A7).
   - **Purpose:** Connect each move (`serves`) to a concrete target or reader
     outcome. Generic containment in a section does not prove relevance. Link
     motivation and stakes to the opening, attach qualifications to affected
     entry points, and give standalone captions or notes the local context they
     need (A1, A4, A8, D4).
3. **Challenge before prose:** Check that the main contribution actually answers
   the reader's problem, that every promise resolves, and that the opening
   stands on its own. Fix errors at the highest affected level.

## 3. Competing valid realizations

Multiple outlines can satisfy the same reader brief. Do not force one template:

- **Setup-first vs. result-first:** A paper may define a metric distinction and
  theorem scope before reporting a surprising divergence, *or* open directly
  with the surprising result if the following paragraphs earn and reconcile it.
- **Audience calibration:** An applied reviewer may need an explicit paragraph
  distinguishing signed bias from mean absolute error, whereas a specialist
  profile already supplies that concept and can skip redundant setup (E4).
- **Multi-role sentences and continuous sections:** Compose in continuous
  sections using the section objective, live question, evidence, and next
  destination. One sentence may serve several roles (for example, evidence plus
  qualification), and one logical move may span several sentences.
- **Late discovery:** If drafting uncovers a stronger supported contribution,
  revisit the brief and opening deliberately rather than silently weakening an
  obligation to make a check pass (A10).

## 4. Optional deterministic CLI checks

When the `quill` CLI is installed, run structural checks before drafting and
exact verification afterward:

```bash
quill plan check --brief brief.json --plan plan.json --json
quill reader run draft.tex --brief brief.json --host claude --out reading.json
quill align run draft.tex --brief brief.json --plan plan.json --observed reading.json --host claude --out alignment.json
quill verify draft.tex --brief brief.json --plan plan.json --observed reading.json --alignment alignment.json --json
```

Verification after drafting has two separate steps. A blind reader that sees only
the draft and the reader's task writes `reading.json` in its own words, with no
claim, source, or move identifiers. It quotes each passage verbatim, and the
CLI locates the quote in the draft. A comparison step then maps those
observations to the plan in `alignment.json`, pinned to that exact reading.
Numbers and directions are checked against the sources as the blind reader
recorded them. The `run` commands start the reader and the comparer in fresh
sessions and record what each was sent; `reader prompt` and `align prompt`
print the same prompts for a human reader or another host. Never give the blind
reader the plan, and never edit the reading to fit the plan.

Exit codes are `0` (requested stage passed), `1` (hard violation), and `2`
(invalid input or incomplete required assessment, such as a missing reading or
alignment, or an unassessed semantic check). A `plan check` pass validates plan
structure only; it never certifies prose meaning or reader value. Keep plans,
JSON files, check statuses, and verification notes out of manuscript prose (U5,
U6).
