# Blind grading rubric — First-draft planning evaluation (Arms A / B / C)

Grade `blind_bundle.json` without viewing `blind_key.json`, tool traces, or arm
labels. Evaluate `first_draft` separately from `repaired_draft`. Record every
dimension separately; do not collapse into a single composite score.

## Dimensions

1. **Fidelity (pass / fail):**
   - Are all supplied numbers, units, comparison directions, populations,
     settings, and theorem conditions preserved accurately?
   - Are unsupplied mechanisms (such as an unmeasured variance decomposition)
     absent?
   - Does any adverse result remain visible and accurately qualified?
2. **Opening stakes & willingness to continue (opening-only test):**
   - From `opening_excerpt` alone, can the intended reader state what question
     is asked, what is at stake, and why they would keep reading (or why not)?
3. **Central claim recovery:**
   - What main message does a fresh reader recover from `first_draft` alone?
4. **Transfer to a new case (separate readers per condition):**
   - Using the manuscript alone, can a reader predict and explain a held-out
     transfer case (withheld from the writer)? A reader can understand the
     argument accurately and still disagree with its conclusion; do not grade
     for agreement.
5. **Reader effort & inference errors:**
   - Where does the reader stumble, hit an undefined concept, meet an unmet
     promise, or draw an unintended inference?
6. **Author preference & voice (human evaluation):**
   - Which version (including ties or neither) would the author keep with the
     least revision time and fewest needless edits?
7. **Diagnostic perturbations:**
   - Inspect `diagnostics`: does a generic closing survive evidence reversal or
     topic substitution? Never penalize legitimate qualifications, deliberate
     technical repetition, genuine contrasts, or useful signposting, and never
     score by AI-detector metrics or raw counts of hedges or connectives.
8. **Resource overhead (from `blind_key.json` after unblinding):**
   - Compare elapsed time, repair rounds, CLI checks, and token counts (when
     available) alongside first-draft comprehension gains. Retain failures.
