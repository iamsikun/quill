"""Executable inventory mapping every Quill checklist rule to its verification layer.

Every rule in `skills/quill/references/checklist.md` must appear in `RULE_COVERAGE`.
Mixed rules are split into distinct facets so deterministic predicates, graph checks
over annotated facts, semantic observations, and human judgments are never conflated.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class VerificationLayer(str, Enum):
    DETERMINISTIC_PREDICATE = "deterministic_predicate"
    ANNOTATED_PREDICATE = "annotated_predicate"
    SEMANTIC_OBSERVATION = "semantic_observation"
    HUMAN_EVALUATION = "human_evaluation"


@dataclass(frozen=True)
class RuleFacet:
    facet_id: str
    layer: VerificationLayer
    stage: str
    description: str
    exceptions: tuple[str, ...] = ()


@dataclass(frozen=True)
class RuleMapping:
    rule_id: str
    title: str
    facets: tuple[RuleFacet, ...]


RULE_COVERAGE: dict[str, RuleMapping] = {
    "U1": RuleMapping(
        "U1",
        "Meaning",
        (
            RuleFacet(
                "U1.tokens_and_order",
                VerificationLayer.DETERMINISTIC_PREDICATE,
                "draft_spans",
                "Exact numbers, ordered numerical pairs, citations, reference labels, and math spans.",
                ("Authorized corrections explicitly recorded in the brief or approved exception.",),
            ),
            RuleFacet(
                "U1.source_bindings",
                VerificationLayer.ANNOTATED_PREDICATE,
                "evidence",
                "Claim-to-source binding of quantity, value, baseline, units, direction, setting, and qualifications.",
                ("Inaccessible sources are marked unverified rather than treated as missing analysis.",),
            ),
            RuleFacet(
                "U1.claim_fidelity",
                VerificationLayer.SEMANTIC_OBSERVATION,
                "reading",
                "Whether unconstrained prose preserves quantifiers, assumptions, and evaluation status.",
            ),
        ),
    ),
    "U2": RuleMapping(
        "U2",
        "Distinctions",
        (
            RuleFacet(
                "U2.declared_concepts",
                VerificationLayer.ANNOTATED_PREDICATE,
                "plan",
                "Distinct concept IDs and source metrics (e.g., signed bias vs MAE, selected vs optimal) are not swapped.",
            ),
            RuleFacet(
                "U2.prose_distinctions",
                VerificationLayer.SEMANTIC_OBSERVATION,
                "reading",
                "Whether prose keeps estimate/estimand, association/causation, heuristic/guarantee distinct.",
            ),
        ),
    ),
    "U3": RuleMapping(
        "U3",
        "Scope",
        (
            RuleFacet(
                "U3.protected_and_authorized_bytes",
                VerificationLayer.DETERMINISTIC_PREDICATE,
                "draft_spans",
                "Immutable protected ranges stay byte-identical and edits remain inside authorized line/byte spans.",
            ),
            RuleFacet(
                "U3.editing_depth",
                VerificationLayer.SEMANTIC_OBSERVATION,
                "reading",
                "Whether changes respect requested editing depth (copyedit vs line edit vs structural revision).",
            ),
        ),
    ),
    "U4": RuleMapping(
        "U4",
        "Effective prose",
        (
            RuleFacet(
                "U4.unnecessary_churn",
                VerificationLayer.DETERMINISTIC_PREDICATE,
                "draft_spans",
                "Detect unchanged vs modified spans so effective no-change passages can be verified intact.",
            ),
            RuleFacet(
                "U4.reader_improvement",
                VerificationLayer.HUMAN_EVALUATION,
                "human",
                "Whether a rewritten sentence is actually better for the reader and preserves author voice.",
            ),
        ),
    ),
    "U5": RuleMapping(
        "U5",
        "Research, not workflow",
        (
            RuleFacet(
                "U5.markers_hashes_paths",
                VerificationLayer.DETERMINISTIC_PREDICATE,
                "draft_spans",
                "Regex candidates for commit hashes, code filenames, library calls, TODO/REVISED markers, and workflow phrases.",
                ("Pinned external dataset revisions (D6) and venue-required code-availability statements.",),
            ),
            RuleFacet(
                "U5.workflow_narration",
                VerificationLayer.SEMANTIC_OBSERVATION,
                "reading",
                "Implicit narration of workspace limits, verification runs, or repair history not caught by literals.",
            ),
        ),
    ),
    "U6": RuleMapping(
        "U6",
        "Delivery",
        (
            RuleFacet(
                "U6.no_plan_leak_in_prose",
                VerificationLayer.DETERMINISTIC_PREDICATE,
                "draft_spans",
                "Planning JSON, check statuses, and verification artifacts stay outside manuscript files.",
            ),
            RuleFacet(
                "U6.reply_discipline",
                VerificationLayer.SEMANTIC_OBSERVATION,
                "reading",
                "Whether the host reply delivers only the requested output plus consequential unresolved notes.",
            ),
        ),
    ),
    "U7": RuleMapping(
        "U7",
        "Profile",
        (
            RuleFacet(
                "U7.profile_regex_checks",
                VerificationLayer.DETERMINISTIC_PREDICATE,
                "draft_spans",
                "Author-authored lint patterns from profile frontmatter.",
                ("Current task instructions and scientific accuracy override profile preferences.",),
            ),
            RuleFacet(
                "U7.profile_voice_fit",
                VerificationLayer.HUMAN_EVALUATION,
                "human",
                "Whether the prose matches the author's voice and qualitative profile lessons.",
            ),
        ),
    ),
    "A1": RuleMapping(
        "A1",
        "Main message",
        (
            RuleFacet(
                "A1.coverage_and_attention",
                VerificationLayer.ANNOTATED_PREDICATE,
                "plan",
                "Main claims are linked to mandatory reader outcomes and appear in required summary/opening sections.",
            ),
            RuleFacet(
                "A1.reader_recovery",
                VerificationLayer.SEMANTIC_OBSERVATION,
                "reading",
                "Whether a blind reader recovers the main message and stakes from the draft alone.",
            ),
            RuleFacet(
                "A1.community_salience",
                VerificationLayer.HUMAN_EVALUATION,
                "human",
                "Whether the intended community finds the central contribution genuinely consequential.",
            ),
        ),
    ),
    "A2": RuleMapping(
        "A2",
        "Evidence and its role",
        (
            RuleFacet(
                "A2.evidence_support_binding",
                VerificationLayer.ANNOTATED_PREDICATE,
                "plan",
                "Evidence moves bind authoritative sources to claims through grounded AND/OR support rules.",
            ),
            RuleFacet(
                "A2.finding_over_activity",
                VerificationLayer.SEMANTIC_OBSERVATION,
                "reading",
                "Whether prose states what evidence establishes rather than merely narrating activities.",
            ),
        ),
    ),
    "A3": RuleMapping(
        "A3",
        "Reader path",
        (
            RuleFacet(
                "A3.reading_path_prerequisites",
                VerificationLayer.ANNOTATED_PREDICATE,
                "plan",
                "Every move's prerequisites are satisfied along each declared reading path from prior knowledge or earlier moves.",
                ("Self-evident sequences or specialist prior knowledge supplied by the reader profile.",),
            ),
            RuleFacet(
                "A3.prose_continuity",
                VerificationLayer.SEMANTIC_OBSERVATION,
                "reading",
                "Whether the drafted transitions actually establish the reader path in prose.",
            ),
        ),
    ),
    "A4": RuleMapping(
        "A4",
        "Problem before procedure",
        (
            RuleFacet(
                "A4.motivation_stakes_order",
                VerificationLayer.ANNOTATED_PREDICATE,
                "plan",
                "Reader problem and stakes are introduced and linked before unfamiliar procedure moves require them.",
                ("Familiar standard operations in the reader's prior knowledge.",),
            ),
            RuleFacet(
                "A4.motivation_clarity",
                VerificationLayer.HUMAN_EVALUATION,
                "human",
                "Whether the problem framing motivates the procedure for target readers.",
            ),
        ),
    ),
    "A5": RuleMapping(
        "A5",
        "Connectives",
        (
            RuleFacet(
                "A5.transition_anchors",
                VerificationLayer.ANNOTATED_PREDICATE,
                "plan",
                "Transition and contrast moves declare valid, available anchor endpoints.",
            ),
            RuleFacet(
                "A5.connective_relation",
                VerificationLayer.SEMANTIC_OBSERVATION,
                "reading",
                "Whether prose connectives match the true logical relation (purpose, cause, contrast, concession).",
            ),
        ),
    ),
    "A6": RuleMapping(
        "A6",
        "Apparent contradictions",
        (
            RuleFacet(
                "A6.obligation_and_resolution",
                VerificationLayer.ANNOTATED_PREDICATE,
                "plan",
                "Opened tensions/comparisons resolve at a compatible interpretation/evidence move serving the outcome.",
            ),
            RuleFacet(
                "A6.non_invented_resolution",
                VerificationLayer.SEMANTIC_OBSERVATION,
                "reading",
                "Whether the explanation resolves the tension using only supported distinctions without inventing mechanisms.",
            ),
        ),
    ),
    "A7": RuleMapping(
        "A7",
        "Earned confidence",
        (
            RuleFacet(
                "A7.grounded_support_fixed_point",
                VerificationLayer.ANNOTATED_PREDICATE,
                "plan",
                "Target claims are reachable in the least fixed point from authorized grounded sources without cycles.",
            ),
            RuleFacet(
                "A7.scope_and_ambition",
                VerificationLayer.HUMAN_EVALUATION,
                "human",
                "Whether claims strike the right balance between directness, scope, and supported ambition.",
            ),
        ),
    ),
    "A8": RuleMapping(
        "A8",
        "Limitations",
        (
            RuleFacet(
                "A8.qualification_attachment",
                VerificationLayer.ANNOTATED_PREDICATE,
                "plan",
                "Material qualifications attach to the right claim, setting, and independent entry points (e.g., standalone figures).",
                ("Independent entry points may restate material qualifications needed for standalone reading.",),
            ),
            RuleFacet(
                "A8.materiality_and_deduplication",
                VerificationLayer.SEMANTIC_OBSERVATION,
                "reading",
                "Whether repeated disclaimers are trimmed while material caveats remain visible where needed.",
            ),
        ),
    ),
    "A9": RuleMapping(
        "A9",
        "Detail for the reader",
        (
            RuleFacet(
                "A9.setup_consumers_and_relevance",
                VerificationLayer.ANNOTATED_PREDICATE,
                "plan",
                "Every setup/definition has a downstream consumer and every move traces to a legitimate reader outcome.",
            ),
            RuleFacet(
                "A9.effort_and_level",
                VerificationLayer.HUMAN_EVALUATION,
                "human",
                "Whether the chosen level of detail minimizes avoidable reader effort without dropping needed explanation.",
            ),
        ),
    ),
    "A10": RuleMapping(
        "A10",
        "Cross-section coherence",
        (
            RuleFacet(
                "A10.cross_section_obligations",
                VerificationLayer.ANNOTATED_PREDICATE,
                "plan",
                "Cross-section promises resolve at real destinations and claims/numbers remain consistent across sections.",
            ),
            RuleFacet(
                "A10.late_discovery_sync",
                VerificationLayer.ANNOTATED_PREDICATE,
                "handoff",
                "Brief changes from late discovery require revalidation of affected opening and downstream sections.",
            ),
        ),
    ),
    "E1": RuleMapping(
        "E1",
        "Positive statement",
        (
            RuleFacet(
                "E1.defensive_contrast_candidates",
                VerificationLayer.DETERMINISTIC_PREDICATE,
                "draft_spans",
                "Regex candidates for defensive contrasts and denials of unconsidered alternatives.",
                ("Contrasts preventing a likely false inference or marking a real scientific distinction.",),
            ),
            RuleFacet(
                "E1.contrast_necessity",
                VerificationLayer.SEMANTIC_OBSERVATION,
                "reading",
                "Whether a flagged negation/contrast is scientifically necessary in context.",
            ),
        ),
    ),
    "E2": RuleMapping(
        "E2",
        "Empty emphasis and wrap-ups",
        (
            RuleFacet(
                "E2.stock_wrapup_candidates",
                VerificationLayer.DETERMINISTIC_PREDICATE,
                "draft_spans",
                "Regex candidates for generic wrap-up and importance phrases.",
            ),
            RuleFacet(
                "E2.substantive_inference",
                VerificationLayer.SEMANTIC_OBSERVATION,
                "reading",
                "Whether a closing or synthesis span carries a substantive, supported inference rather than empty praise.",
            ),
        ),
    ),
    "E3": RuleMapping(
        "E3",
        "Scaffolding",
        (
            RuleFacet(
                "E3.scaffolding_candidates",
                VerificationLayer.DETERMINISTIC_PREDICATE,
                "draft_spans",
                "Regex candidates for stock editorial adverbs and filler lead-ins.",
                ("Useful signposting and genuine parallel structure.",),
            ),
            RuleFacet(
                "E3.scaffolding_function",
                VerificationLayer.HUMAN_EVALUATION,
                "human",
                "Whether signposting aids navigation or adds avoidable ceremony.",
            ),
        ),
    ),
    "E4": RuleMapping(
        "E4",
        "Audience fit",
        (
            RuleFacet(
                "E4.prior_knowledge_match",
                VerificationLayer.ANNOTATED_PREDICATE,
                "plan",
                "Reader profile prior knowledge determines which definitions are required vs redundant.",
            ),
            RuleFacet(
                "E4.explanation_calibration",
                VerificationLayer.HUMAN_EVALUATION,
                "human",
                "Whether explanations match the audience's actual background and enable transfer to new cases.",
            ),
        ),
    ),
    "E5": RuleMapping(
        "E5",
        "Names",
        (
            RuleFacet(
                "E5.concept_definition_order",
                VerificationLayer.ANNOTATED_PREDICATE,
                "plan",
                "New named constructions are defined before dependent uses along each reading path.",
            ),
            RuleFacet(
                "E5.readable_naming",
                VerificationLayer.HUMAN_EVALUATION,
                "human",
                "Whether chosen names follow community conventions and avoid unreadable noun stacks.",
            ),
        ),
    ),
    "E6": RuleMapping(
        "E6",
        "Reader-facing labels",
        (
            RuleFacet(
                "E6.code_identifier_candidates",
                VerificationLayer.DETERMINISTIC_PREDICATE,
                "draft_spans",
                "Regex candidates for snake_case or code-like identifiers in reader-facing prose.",
                ("Math mode, citation keys, and explicit code-listing environments.",),
            ),
            RuleFacet(
                "E6.label_mapping_verified",
                VerificationLayer.SEMANTIC_OBSERVATION,
                "reading",
                "Whether display labels correspond accurately to the underlying methods.",
            ),
        ),
    ),
    "E7": RuleMapping(
        "E7",
        "Exposition, not instructions",
        (
            RuleFacet(
                "E7.instructional_tone",
                VerificationLayer.SEMANTIC_OBSERVATION,
                "reading",
                "Whether prose explains the scientific object rather than instructing an editor how to repair it.",
            ),
        ),
    ),
    "E8": RuleMapping(
        "E8",
        "Hedges",
        (
            RuleFacet(
                "E8.hedge_specificity",
                VerificationLayer.SEMANTIC_OBSERVATION,
                "reading",
                "Whether hedges mark specific genuine uncertainty rather than habitual stacking (never thresholded by raw count).",
            ),
        ),
    ),
    "E9": RuleMapping(
        "E9",
        "Consistency",
        (
            RuleFacet(
                "E9.units_and_bindings_consistency",
                VerificationLayer.ANNOTATED_PREDICATE,
                "evidence",
                "Units, quantities, and comparison baselines agree across bound sources and moves.",
            ),
            RuleFacet(
                "E9.terminology_consistency",
                VerificationLayer.SEMANTIC_OBSERVATION,
                "reading",
                "Whether the same concept uses consistent terminology across the manuscript.",
            ),
        ),
    ),
    "S1": RuleMapping(
        "S1",
        "Abstract and introduction",
        (
            RuleFacet(
                "S1.opening_stakes_and_coverage",
                VerificationLayer.ANNOTATED_PREDICATE,
                "plan",
                "Abstract/introduction covers main claims, links audience stakes, and tracks promised obligations.",
            ),
            RuleFacet(
                "S1.opening_only_reader_test",
                VerificationLayer.SEMANTIC_OBSERVATION,
                "reading",
                "Blind opening-only reconstruction confirms readers recover the question, stakes, and reason to continue.",
            ),
            RuleFacet(
                "S1.opening_compellingness",
                VerificationLayer.HUMAN_EVALUATION,
                "human",
                "Whether intended venue editors/reviewers would choose to keep reading after the opening.",
            ),
        ),
    ),
    "S2": RuleMapping(
        "S2",
        "Methods and mathematics",
        (
            RuleFacet(
                "S2.assumption_scope_and_math_protection",
                VerificationLayer.ANNOTATED_PREDICATE,
                "plan",
                "Assumptions are active (not expired) where theorems/methods use them; math spans stay protected in prose edits.",
            ),
            RuleFacet(
                "S2.mathematical_exposition",
                VerificationLayer.HUMAN_EVALUATION,
                "human",
                "Whether the intuition and precision of theorems, bounds, and equations serve the target reader.",
            ),
        ),
    ),
    "S3": RuleMapping(
        "S3",
        "Results and discussion",
        (
            RuleFacet(
                "S3.comparison_structure_binding",
                VerificationLayer.ANNOTATED_PREDICATE,
                "evidence",
                "Results specify bound quantity, baseline, population, setting, units, direction, and qualifications.",
            ),
            RuleFacet(
                "S3.observation_vs_explanation",
                VerificationLayer.SEMANTIC_OBSERVATION,
                "reading",
                "Whether observed findings and proposed explanations are kept at distinct evidentiary levels.",
            ),
        ),
    ),
    "S4": RuleMapping(
        "S4",
        "Conclusion and appendix",
        (
            RuleFacet(
                "S4.conclusion_and_appendix_destinations",
                VerificationLayer.ANNOTATED_PREDICATE,
                "plan",
                "Deferred proofs/details resolve at real appendix destinations and conclusions cover main claims.",
            ),
            RuleFacet(
                "S4.implications_and_organization",
                VerificationLayer.HUMAN_EVALUATION,
                "human",
                "Whether conclusions synthesize implications without reopening minor extensions.",
            ),
        ),
    ),
    "D1": RuleMapping(
        "D1",
        "Distinct jobs",
        (
            RuleFacet(
                "D1.display_role_assignment",
                VerificationLayer.ANNOTATED_PREDICATE,
                "plan",
                "Headings, display captions/notes, and body moves have explicit distinct roles and targets.",
            ),
            RuleFacet(
                "D1.heading_orientation",
                VerificationLayer.HUMAN_EVALUATION,
                "human",
                "Whether headings and display leads orient skimming readers effectively.",
            ),
        ),
    ),
    "D2": RuleMapping(
        "D2",
        "Table structure",
        (
            RuleFacet(
                "D2.display_local_context",
                VerificationLayer.ANNOTATED_PREDICATE,
                "plan",
                "Tables/displays declare required local context (units, metrics, aggregation, reference quantities).",
            ),
            RuleFacet(
                "D2.visual_table_layout",
                VerificationLayer.HUMAN_EVALUATION,
                "human",
                "Whether grouped headers and column structure communicate comparisons clearly.",
            ),
        ),
    ),
    "D3": RuleMapping(
        "D3",
        "Values under the right headings",
        (
            RuleFacet(
                "D3.row_column_source_binding",
                VerificationLayer.ANNOTATED_PREDICATE,
                "evidence",
                "Each reported metric/value binds to the exact matching source row/column (catching swapped rows).",
            ),
        ),
    ),
    "D4": RuleMapping(
        "D4",
        "Captions describe the display",
        (
            RuleFacet(
                "D4.repair_caption_candidates",
                VerificationLayer.DETERMINISTIC_PREDICATE,
                "draft_spans",
                "Regex candidates for repair announcements and consistency assurances in captions.",
                ("Actual exclusions, censoring, clipping, or material application caveats.",),
            ),
            RuleFacet(
                "D4.standalone_caption_context",
                VerificationLayer.ANNOTATED_PREDICATE,
                "plan",
                "Independent caption paths carry local context and required qualifications without borrowing body-only assumptions.",
            ),
        ),
    ),
    "D5": RuleMapping(
        "D5",
        "Rendered artifact",
        (
            RuleFacet(
                "D5.delivered_artifact_digest",
                VerificationLayer.DETERMINISTIC_PREDICATE,
                "handoff",
                "Verify delivered copy byte identity/freshness against rebuilt output when configured.",
            ),
            RuleFacet(
                "D5.visual_rendered_inspection",
                VerificationLayer.HUMAN_EVALUATION,
                "human",
                "Visual layout, alignment, and readability of the rendered PDF/HTML/slides.",
            ),
        ),
    ),
    "D6": RuleMapping(
        "D6",
        "Snapshot provenance",
        (
            RuleFacet(
                "D6.source_version_and_locator",
                VerificationLayer.ANNOTATED_PREDICATE,
                "evidence",
                "Changing/external sources declare explicit version, digest, and locator metadata.",
            ),
            RuleFacet(
                "D6.release_vs_retrieval_date",
                VerificationLayer.SEMANTIC_OBSERVATION,
                "reading",
                "Whether prose distinguishes verified release dates from retrieval dates without guessing from filenames.",
            ),
        ),
    ),
    "R1": RuleMapping(
        "R1",
        "Actionable findings",
        (
            RuleFacet(
                "R1.structured_finding_fields",
                VerificationLayer.DETERMINISTIC_PREDICATE,
                "reading",
                "Structured findings include location, failed condition, reader effect, and possible repair; empty findings allowed.",
            ),
            RuleFacet(
                "R1.editorial_usefulness",
                VerificationLayer.HUMAN_EVALUATION,
                "human",
                "Whether review feedback is genuinely actionable and respects effective passages.",
            ),
        ),
    ),
    "R2": RuleMapping(
        "R2",
        "Files unchanged",
        (
            RuleFacet(
                "R2.readonly_digest_check",
                VerificationLayer.DETERMINISTIC_PREDICATE,
                "draft_spans",
                "For review-only scope, every tracked file's SHA-256 digest stays byte-identical.",
            ),
        ),
    ),
}


def all_rule_ids() -> list[str]:
    return list(RULE_COVERAGE.keys())


def facets_by_layer() -> dict[VerificationLayer, list[tuple[str, RuleFacet]]]:
    grouped: dict[VerificationLayer, list[tuple[str, RuleFacet]]] = {layer: [] for layer in VerificationLayer}
    for rule_id, mapping in RULE_COVERAGE.items():
        for facet in mapping.facets:
            grouped[facet.layer].append((rule_id, facet))
    return grouped
