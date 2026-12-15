# Review before delivery

Loading guidance does not apply it. Review the finished text against the
[checklist](checklist.md) before delivering it. The review has two passes with
different jobs, and passing it is part of finishing the task.

## Scale

| Request | Procedure |
|---|---|
| Copyedit or local polish | Brief self-check of the universal checks (U) and the profile. No separate pass. |
| Line edit or paragraph revision | Both passes, briefly, in your own context. |
| Section revision | Both passes by an independent reviewer when available, targeted repairs, and the recheck. |
| Draft, restructure, or full manuscript | Task frame and reader path, both passes for each section, and a cross-section Pass 1. |
| Review or audit only | The passes structure the review. Files stay unchanged (R2). |

## Protocol

1. **Frame the task.** Before writing, establish the audience, stakes, purpose,
   authorized scope, central takeaway, sources, protected content, and
   applicable profile lessons (see [Planning](planning.md)). For drafting and
   restructuring, establish the intended reader path and explicit links across
   passages (not only immediate neighbors). The frame selects the checklist
   modules through the routing table.
2. **Pass 1: independent reconstruction, meaning, and argument.** Have a fresh
   reader reconstruct the stakes, main claims, objections, passage roles, and
   implicit premises from the draft alone (for opening tests, show only the
   opening). Then, in a separate step, map that reconstruction onto the intended
   plan and check its claims and numbers against the sources (U1–U3, A1–A8).
   The reader never sees the plan; the comparison never rewrites the reading. Allow valid alternative
   realizations and paraphrases; flag broken prerequisites, unmet promises,
   missing qualifications, or lost main claims. At manuscript scale, check
   cross-section coherence (A10). Keep independent scientific review free of
   author coaching. This pass checks fidelity to the supplied research; it does
   not prove theorems or verify literature unless asked.
3. **Pass 2: expression and rule coverage.** Check the revised text against every
   check in the routed modules, and revisit the Pass 1 findings. Decide keep, delete,
   rewrite, or relocate for each finding. When the `quill` CLI is available, run
   `quill verify DRAFT --brief brief.json --plan plan.json --observed reading.json
   --alignment alignment.json` (when using structured plans) or `quill check FILE`
   on manuscript files. Style
   hits are candidates to judge in context; never treat counts as a score, and
   never treat a missing independent reading or structural labels as verified
   prose meaning.
4. **Repair only flagged spans, then recheck them.** Leave other text byte-identical.
   Recheck each changed span, its neighbors, dependent claims, summaries, and
   affected reading paths against the sources (`quill plan affected` computes
   the minimal invalidation set; `quill check FILE --against OLD` reports changed
   tokens and out-of-span edits). A finding is resolved only after this recheck.
5. **Bound the iteration.** A pass is complete when its checks are satisfied, with
   or without edits. After both passes, allow at most one more targeted cycle for
   remaining concrete findings (unless configured otherwise). Then report only
   consequential unresolved issues.
6. **Finish.** The task is done when the deliverable is complete, scientifically
   accurate, and passes the review. Where the CLI is available, `quill verify`
   and `quill handoff check` produce verification certificates tied to exact
   input digests and blind readings; `quill review record FILE` records a manual
   byte-hash attestation (which does not substitute for a controlled handoff
   certificate). Any later edit invalidates both records.

Keep frames, outlines, check statuses, and findings out of the manuscript and the
reply. A review-only request returns findings (R1); a rewrite returns the prose.

## Independent reviewer

For section-scale and larger work, have a reviewer in a fresh context run each pass
when the host supports subagents. A fresh reader sees what the text says, not what
the writer meant.

- **Give it:** the draft (or opening-only excerpt for opening tests), the target
  audience and task, the edit boundary, this file, the checklist with routed
  modules named, and any active profile. Withhold your intended outline, author
  reasoning, desired transfer answers, and private grading fields. With the CLI,
  `quill reader run` sends this blind prompt to a fresh session, and
  `quill align run` runs the separate comparison with the plan once the reading
  is finished (the `prompt` forms print them instead).
- **Ask for:** recovered stakes, main claims, objections, passage roles and
  links, implicit premises, a status for each routed check (pass, needs repair,
  not applicable, or unable to verify), and concrete findings (location, quoted
  text, problem, and proposed action). Compare this reconstruction with your
  intended plan: gaps show what a fresh reader actually takes away.
- **Adjudicate:** the reviewer may report no findings and has no quota. Check each
  finding against the sources before applying it. Reject a finding that would
  change the science, exceed the edit scope, or rewrite effective prose, and keep
  a one-line reason for each rejection in your working notes.
- **Without subagents:** run the same passes yourself after rereading the file and
  the checklist from disk, not from memory.

## Long sessions

A revision can span many rounds. At the start of each new substantive request in a
long session, and after any context summary, reread the checklist and the profile
from disk rather than relying on what you remember of them.
