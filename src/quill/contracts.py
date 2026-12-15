"""Strict typed contracts, duplicate-rejecting loaders, and generated JSON Schemas.

All machine-exchanged planning, reading, finding, and verification records share
these single-source typed models. Strict loaders reject duplicate keys before
dictionary construction, nonfinite numbers, implicit type coercions (such as
bool-as-int or YAML 1.1 `on`/`off`/date coercions), unknown fields, invalid
schema versions, and empty required strings.
"""
from __future__ import annotations

import copy
from dataclasses import MISSING, asdict, dataclass, field, fields, is_dataclass
import hashlib
import json
import math
from pathlib import Path
import re
import types
import typing
from typing import Any

import yaml

SCHEMA_VERSION = "1.0"

SCOPE_MODES = frozenset({
    "copyedit",
    "line_edit",
    "section_revision",
    "restructure",
    "draft",
    "review_only",
    "exploratory",
})

PROVENANCE_KINDS = frozenset({
    "supplied_fact",
    "venue_observation",
    "author_decision",
    "working_hypothesis",
    "observed_text",
    "inferred_alignment",
    "contested",
    "unknown",
})

SECTION_KINDS = frozenset({
    "abstract",
    "introduction",
    "theory",
    "methods",
    "results",
    "discussion",
    "conclusion",
    "appendix",
    "display",
    "other",
})

MOVE_ROLES = frozenset({
    "motivation",
    "problem",
    "definition",
    "setup",
    "central_argument",
    "evidence",
    "intuition",
    "interpretation",
    "qualification",
    "transition",
    "contrast",
    "objection",
    "navigation",
    "synthesis",
    "caption",
    "note",
    "recap",
    "open_question",
    "preview",
    "proof",
})

CONCEPT_STATUSES = frozenset({
    "mentioned",
    "previewed",
    "provisional",
    "defined",
    "established",
    "scoped",
})

# Ordering for reading-order satisfaction (previewed/mentioned cannot satisfy defined/established).
STATUS_RANK: dict[str, int] = {
    "mentioned": 1,
    "previewed": 1,
    "provisional": 2,
    "scoped": 3,
    "defined": 3,
    "established": 4,
}

DIRECTIONS = frozenset({"increase", "decrease", "unchanged", "mixed", "none"})
GROUND_TYPES = frozenset({"source", "derivation", "premise", "summary"})
RELATION_TYPES = frozenset({"reading_order", "support", "purpose"})
READING_ORIGINS = frozenset({"simulated_fixture", "independent_model", "human_reader", "self_check"})
ALIGNMENT_ORIGINS = frozenset({"simulated_fixture", "comparison_model", "human_reviewer", "writer"})
ALIGNMENT_CONFIDENCES = frozenset({"exact", "aligned", "alternative", "uncertain", "unmapped"})
# Confidences that count as a realized mapping; "uncertain" and "unmapped" do not.
CONFIDENT_ALIGNMENTS = frozenset({"exact", "aligned", "alternative"})
SEMANTIC_STATUSES = frozenset({"assessed", "unassessed", "uncertain"})
SEVERITIES = frozenset({"error", "warning", "unverified", "advisory"})


class ContractError(ValueError):
    """Raised when a contract input fails strict parsing or schema validation."""

    def __init__(self, message: str, path: str = "$", rule_id: str = "INPUT.INVALID"):
        super().__init__(f"{path}: {message}")
        self.message = message
        self.path = path
        self.rule_id = rule_id


def _to_plain(obj: Any) -> Any:
    if isinstance(obj, tuple):
        return [_to_plain(x) for x in obj]
    if isinstance(obj, list):
        return [_to_plain(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _to_plain(v) for k, v in obj.items()}
    return obj


def _drop_absent_run(d: dict[str, Any]) -> dict[str, Any]:
    if d.get("origin", {}).get("run", "present") is None:
        del d["origin"]["run"]
    return d


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_json(obj: Any) -> str:
    canonical = json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return sha256_bytes(canonical)


def _reject_duplicate_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ContractError(f"duplicate key {key!r}", path=f"$.{key}", rule_id="INPUT.DUPLICATE_KEY")
        out[key] = value
    return out


def _reject_nonfinite(token: str) -> Any:
    raise ContractError(f"nonfinite numeric constant {token!r} is disallowed", rule_id="INPUT.NONFINITE")


def parse_strict_json(raw: bytes | str) -> Any:
    """Parse JSON strictly: UTF-8, no duplicate keys, no NaN/Infinity."""
    if isinstance(raw, bytes):
        try:
            text = raw.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise ContractError(f"invalid UTF-8: {exc}", rule_id="INPUT.ENCODING") from None
    else:
        text = raw
    try:
        return json.loads(
            text,
            object_pairs_hook=_reject_duplicate_pairs,
            parse_constant=_reject_nonfinite,
        )
    except ContractError:
        raise
    except json.JSONDecodeError as exc:
        raise ContractError(
            f"malformed JSON at line {exc.lineno} col {exc.colno}: {exc.msg}",
            rule_id="INPUT.MALFORMED_JSON",
        ) from None


def load_strict_json_file(path: Path) -> tuple[Any, str]:
    raw = Path(path).read_bytes()
    return parse_strict_json(raw), sha256_bytes(raw)


class _StrictYAMLLoader(yaml.BaseLoader):
    """YAML loader that treats scalars as strings (no 1.1 bool/date coercion) and rejects duplicate keys."""


def _construct_strict_mapping(loader: _StrictYAMLLoader, node: yaml.MappingNode) -> dict[str, Any]:
    mapping: dict[str, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node)
        if not isinstance(key, str):
            raise ContractError(f"non-string YAML key {key!r}", rule_id="INPUT.INVALID_YAML")
        if key in mapping:
            raise ContractError(f"duplicate YAML key {key!r}", path=f"$.{key}", rule_id="INPUT.DUPLICATE_KEY")
        mapping[key] = loader.construct_object(value_node)
    return mapping


_StrictYAMLLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_strict_mapping)


def parse_strict_yaml(raw: bytes | str) -> Any:
    """Parse restricted human-edited YAML without implicit bool/date coercions or duplicate keys."""
    if isinstance(raw, bytes):
        try:
            text = raw.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise ContractError(f"invalid UTF-8: {exc}", rule_id="INPUT.ENCODING") from None
    else:
        text = raw
    try:
        return yaml.load(text, Loader=_StrictYAMLLoader)
    except ContractError:
        raise
    except yaml.YAMLError as exc:
        raise ContractError(f"malformed YAML: {exc}", rule_id="INPUT.MALFORMED_YAML") from None


# --- Strict primitive validators ---


def _req_dict(val: Any, path: str, allowed: frozenset[str], required: frozenset[str] = frozenset()) -> dict[str, Any]:
    if not isinstance(val, dict):
        raise ContractError(f"expected object, got {type(val).__name__}", path)
    extra = set(val) - allowed
    if extra:
        raise ContractError(f"unknown field(s): {sorted(extra)}", path, rule_id="INPUT.UNKNOWN_FIELD")
    missing = set(required) - set(val)
    if missing:
        raise ContractError(f"missing required field(s): {sorted(missing)}", path, rule_id="INPUT.MISSING_FIELD")
    return val


def _req_str(val: Any, path: str, *, allow_empty: bool = False) -> str:
    if not isinstance(val, str):
        raise ContractError(f"expected string, got {type(val).__name__}", path)
    if not allow_empty and not val.strip():
        raise ContractError("must be a non-empty string", path, rule_id="INPUT.EMPTY_STRING")
    return val


def _opt_str(val: Any, path: str, *, allow_empty: bool = False) -> str | None:
    if val is None:
        return None
    return _req_str(val, path, allow_empty=allow_empty)


def _req_enum(val: Any, path: str, choices: frozenset[str]) -> str:
    s = _req_str(val, path)
    if s not in choices:
        raise ContractError(f"invalid value {s!r}; expected one of {sorted(choices)}", path, rule_id="INPUT.INVALID_ENUM")
    return s


def _req_bool(val: Any, path: str) -> bool:
    if not isinstance(val, bool):
        raise ContractError(f"expected boolean, got {type(val).__name__}", path)
    return val


def _req_int(val: Any, path: str, *, minimum: int | None = None) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise ContractError(f"expected integer, got {type(val).__name__}", path)
    if minimum is not None and val < minimum:
        raise ContractError(f"must be >= {minimum}, got {val}", path)
    return val


def _opt_int(val: Any, path: str, *, minimum: int | None = None) -> int | None:
    if val is None:
        return None
    return _req_int(val, path, minimum=minimum)


def _opt_number_or_str(val: Any, path: str) -> str | float | int | None:
    if val is None:
        return None
    if isinstance(val, bool):
        raise ContractError("boolean is not valid for numeric/string field", path)
    if isinstance(val, (int, float)):
        if isinstance(val, float) and not math.isfinite(val):
            raise ContractError("nonfinite number is disallowed", path, rule_id="INPUT.NONFINITE")
        return val
    if isinstance(val, str):
        if not val.strip():
            raise ContractError("must be a non-empty string", path, rule_id="INPUT.EMPTY_STRING")
        return val
    raise ContractError(f"expected string or number, got {type(val).__name__}", path)


def _req_list(val: Any, path: str) -> list[Any]:
    if not isinstance(val, list):
        raise ContractError(f"expected list, got {type(val).__name__}", path)
    return val


def _str_list(val: Any, path: str, *, non_empty: bool = False) -> tuple[str, ...]:
    items = _req_list(val, path)
    if non_empty and not items:
        raise ContractError("list must not be empty", path)
    return tuple(_req_str(item, f"{path}[{i}]") for i, item in enumerate(items))


def _check_version(data: dict[str, Any], path: str = "$") -> str:
    ver = _req_str(data.get("schema_version"), f"{path}.schema_version")
    if ver != SCHEMA_VERSION:
        raise ContractError(
            f"unsupported schema_version {ver!r}; expected {SCHEMA_VERSION!r}",
            f"{path}.schema_version",
            rule_id="INPUT.UNSUPPORTED_VERSION",
        )
    return ver


# --- Field rules ---
#
# Each contract dataclass is the single description of its JSON shape. A field's
# `spec(...)` metadata states the input rules the type alone cannot: enumerations,
# minimums, whether an empty string or empty list is allowed, input-only defaults,
# string shorthands, and patterns. `decode` enforces them and `export_json_schemas`
# publishes them, so the parser and the schema cannot drift apart. Rules that relate
# several fields (unique IDs, references, ranges) live in the `_check_*` functions.

SHA256_PATTERN = r"[0-9a-f]{64}"
CLAIM_PRIORITIES = frozenset({"main", "supporting"})


def spec(
    default: Any = MISSING,
    *,
    default_factory: Any = MISSING,
    input_default: Any = MISSING,
    enum: frozenset[str] | None = None,
    minimum: int | None = None,
    empty: bool = False,
    nonempty: bool | str = False,
    shorthand: bool = False,
    pattern: str | None = None,
    pattern_message: str | None = None,
    const: str | None = None,
    null_is_absent: bool = False,
    decoder: Any = None,
    schema: dict[str, Any] | None = None,
) -> Any:
    """A dataclass field with Quill input rules.

    - `default` / `default_factory`: the dataclass default, also used when the key is absent.
    - `input_default`: a default for absent keys when the dataclass field itself has none.
    - `enum`: allowed strings (for a tuple, allowed items). `minimum`: for ints and int items.
    - `empty`: allow an empty or blank string. `nonempty`: reject an empty list (a string
      gives the error message).
    - `shorthand`: list items may be a bare string naming the item's first field.
    - `pattern`: a full-match regex for strings. `const`: the only allowed value (schema_version).
    - `null_is_absent`: an explicit null means "use the default".
    - `decoder` / `schema`: custom decoding and schema for shapes the generic rules do not cover.
    """
    rules = {
        "input_default": input_default, "enum": enum, "minimum": minimum, "empty": empty,
        "nonempty": nonempty, "shorthand": shorthand, "pattern": pattern, "pattern_message": pattern_message,
        "const": const, "null_is_absent": null_is_absent, "decoder": decoder, "schema": schema,
    }
    kwargs: dict[str, Any] = {"metadata": {"quill": rules}}
    if default is not MISSING:
        kwargs["default"] = default
    if default_factory is not MISSING:
        kwargs["default_factory"] = default_factory
    return field(**kwargs)


def _decode_section_limits(val: Any, path: str) -> dict[str, dict[str, int]]:
    if not isinstance(val, dict):
        raise ContractError("expected object", path)
    out: dict[str, dict[str, int]] = {}
    for sk, lim in val.items():
        lp = f"{path}.{sk}"
        ld = _req_dict(lim, lp, allowed=frozenset({"min", "max"}))
        entry: dict[str, int] = {}
        if "min" in ld:
            entry["min"] = _req_int(ld["min"], f"{lp}.min", minimum=0)
        if "max" in ld:
            entry["max"] = _req_int(ld["max"], f"{lp}.max", minimum=1)
        if "min" in entry and "max" in entry and entry["max"] < entry["min"]:
            raise ContractError("max < min", lp, rule_id="INPUT.INVALID_RANGE")
        out[sk] = entry
    return out


_SECTION_LIMITS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": {
        "type": "object", "additionalProperties": False,
        "properties": {"min": {"type": "integer", "minimum": 0}, "max": {"type": "integer", "minimum": 1}},
    },
}


# --- Typed Contract Records ---


@dataclass(frozen=True)
class ProtectedRange:
    file: str
    start_byte: int = spec(minimum=0)
    end_byte: int = spec(minimum=0)
    quote: str | None = None
    sha256: str | None = None
    reason: str = spec("", empty=True)


@dataclass(frozen=True)
class AuthorizedSpan:
    file: str
    start_byte: int | None = spec(None, minimum=0)
    end_byte: int | None = spec(None, minimum=0)
    start_line: int | None = spec(None, minimum=1)
    end_line: int | None = spec(None, minimum=1)


@dataclass(frozen=True)
class ScopeSpec:
    mode: str = spec(enum=SCOPE_MODES)
    files: tuple[str, ...] = ()
    authorized_spans: tuple[AuthorizedSpan, ...] = ()
    protected_ranges: tuple[ProtectedRange, ...] = ()
    profile_ref: str | None = None


@dataclass(frozen=True)
class ReaderProfile:
    id: str
    name: str
    task: str
    prior_knowledge: tuple[str, ...] = spec(input_default=())
    current_view: str = spec(empty=True, input_default="")
    problem: str
    stakes: str = spec(empty=True)
    desired_change: str
    plausible_objection: str = spec(empty=True, input_default="")
    transfer_question: str = spec(empty=True, input_default="")
    provenance: str = spec("working_hypothesis", enum=PROVENANCE_KINDS)


@dataclass(frozen=True)
class OutcomeSpec:
    id: str
    reader_id: str
    description: str
    mandatory: bool = True
    required_concepts: tuple[str, ...] = ()
    required_claims: tuple[str, ...] = ()


@dataclass(frozen=True)
class ClaimSpec:
    id: str
    priority: str = spec(enum=CLAIM_PRIORITIES)  # "main" | "supporting"
    statement: str
    conditions: tuple[str, ...] = ()
    allowed_sources: tuple[str, ...] = ()
    required_in_sections: tuple[str, ...] = spec((), enum=SECTION_KINDS)
    provenance: str = spec("supplied_fact", enum=PROVENANCE_KINDS)


@dataclass(frozen=True)
class SourceSpec:
    id: str
    locator: str
    digest: str | None = None
    version: str | None = None
    accessible: bool = True
    quantity: str | None = None
    value: str | float | int | None = None
    baseline: str | float | int | None = None
    units: str | None = None
    comparison: str | None = None
    setting: str | None = None
    population: str | None = None
    aggregation: str | None = None
    direction: str | None = spec(None, enum=DIRECTIONS)
    qualifications: tuple[str, ...] = ()
    permitted_contexts: tuple[str, ...] = ()
    provenance: str = spec("supplied_fact", enum=PROVENANCE_KINDS)


@dataclass(frozen=True)
class HardRequirements:
    policy_version: str = "1.0"
    max_words: int | None = spec(None, minimum=1)
    min_words: int | None = spec(None, minimum=0)
    section_word_limits: dict[str, dict[str, int]] = spec(default_factory=dict, decoder=_decode_section_limits, schema=_SECTION_LIMITS_SCHEMA)
    allow_open_questions: bool = False
    require_independent_reading: bool = True


@dataclass(frozen=True)
class ProvenanceNote:
    statement: str
    provenance: str = spec(enum=PROVENANCE_KINDS)


@dataclass(frozen=True)
class Brief:
    schema_version: str = spec(const=SCHEMA_VERSION)
    brief_id: str
    scope: ScopeSpec
    readers: tuple[ReaderProfile, ...] = spec(nonempty="brief must declare at least one reader")
    outcomes: tuple[OutcomeSpec, ...]
    claims: tuple[ClaimSpec, ...]
    sources: tuple[SourceSpec, ...]
    requirements: HardRequirements = field(default_factory=HardRequirements)
    assumptions_provenance: tuple[ProvenanceNote, ...] = ()
    revision: int = spec(1, minimum=1)

    def to_dict(self) -> dict[str, Any]:
        return _to_plain(asdict(self))


@dataclass(frozen=True)
class WordBudget:
    target: int | None = spec(None, minimum=1)
    min: int | None = spec(None, minimum=0)
    max: int | None = spec(None, minimum=1)
    hard: bool = False


@dataclass(frozen=True)
class RequirementRef:
    id: str
    min_status: str = spec("defined", enum=CONCEPT_STATUSES)


@dataclass(frozen=True)
class ConceptEmission:
    id: str
    status: str = spec("defined", enum=CONCEPT_STATUSES)


@dataclass(frozen=True)
class AssumptionScope:
    id: str
    setting: str | None = None


@dataclass(frozen=True)
class ObligationOpen:
    id: str
    target: str
    allowed_resolutions: tuple[str, ...] = spec(("evidence", "central_argument", "interpretation", "proof"), enum=MOVE_ROLES, nonempty="allowed_resolutions must not be empty")
    due: str = "before_end"
    allow_open_question: bool = False


@dataclass(frozen=True)
class SourceBinding:
    source_id: str
    claim_id: str | None = None
    quantity: str | None = None
    value: str | float | int | None = None
    baseline: str | float | int | None = None
    units: str | None = None
    direction: str | None = spec(None, enum=DIRECTIONS)
    setting: str | None = None
    population: str | None = None
    aggregation: str | None = None
    qualifications: tuple[str, ...] = ()
    context: str | None = None
    explicit_link_from: str | None = None


@dataclass(frozen=True)
class SupportRule:
    claim_id: str
    ground_type: str = spec("source", enum=GROUND_TYPES)
    requires_all: tuple[str, ...] = ()
    source_bindings: tuple[SourceBinding, ...] = ()


@dataclass(frozen=True)
class QualificationAttachment:
    claim_id: str
    qualification: str
    setting: str | None = None
    entry_points: tuple[str, ...] = ()


@dataclass(frozen=True)
class MoveNode:
    id: str
    objective: str
    roles: tuple[str, ...] = spec(enum=MOVE_ROLES, nonempty="move must declare at least one role")
    requires: tuple[RequirementRef, ...] = spec((), shorthand=True)
    introduces: tuple[ConceptEmission, ...] = spec((), shorthand=True)
    provides: tuple[str, ...] = ()
    assumes: tuple[AssumptionScope, ...] = spec((), shorthand=True)
    expires: tuple[str, ...] = ()
    previews: tuple[ObligationOpen, ...] = ()
    asks: tuple[ObligationOpen, ...] = ()
    resolves: tuple[str, ...] = ()
    claims: tuple[str, ...] = ()
    supports: tuple[SupportRule, ...] = ()
    serves: tuple[str, ...] = ()
    anchors: tuple[str, ...] = ()
    explains: tuple[str, ...] = ()
    qualifies: tuple[QualificationAttachment, ...] = ()
    local_context: tuple[str, ...] = ()
    uncertain_edges: tuple[str, ...] = ()
    word_budget: WordBudget | None = None


@dataclass(frozen=True)
class ParagraphNode:
    id: str
    objective: str
    moves: tuple[MoveNode, ...] = spec(nonempty="paragraph must contain at least one move")
    word_budget: WordBudget | None = None


@dataclass(frozen=True)
class SectionNode:
    id: str
    title: str
    kind: str = spec(enum=SECTION_KINDS)
    objective: str
    paragraphs: tuple[ParagraphNode, ...] = spec(nonempty="section must contain at least one paragraph")
    provisional_paragraphs: int | None = spec(None, minimum=1)
    word_budget: WordBudget | None = None
    independent_entry: bool = False
    reader_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class AuthorizedLink:
    from_move: str
    to_move: str
    concepts: tuple[str, ...] = spec(nonempty=True)


@dataclass(frozen=True)
class ReadingPath:
    id: str
    reader_id: str
    entry_point: str
    move_ids: tuple[str, ...] = spec(nonempty=True)
    independent: bool = False
    authorized_links: tuple[AuthorizedLink, ...] = ()


@dataclass(frozen=True)
class ExplicitRelation:
    type: str = spec(enum=RELATION_TYPES)  # reading_order | support | purpose
    kind: str
    origins: tuple[str, ...] = spec(nonempty=True)
    targets: tuple[str, ...] = spec(nonempty=True)
    reading_path: str | None = None
    conditions: tuple[str, ...] = ()
    provenance: str = spec("author_decision", enum=PROVENANCE_KINDS)
    due: str | None = None


@dataclass(frozen=True)
class Plan:
    schema_version: str = spec(const=SCHEMA_VERSION)
    plan_id: str
    brief_id: str
    sections: tuple[SectionNode, ...] = spec(nonempty="plan must contain at least one section")
    brief_sha256: str | None = None
    reading_paths: tuple[ReadingPath, ...] = ()
    relations: tuple[ExplicitRelation, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return _to_plain(asdict(self))


@dataclass(frozen=True)
class RunReceipt:
    """What `quill reader run` or `quill align run` recorded when it ran the model itself.

    `prompt_sha256` is the hash of the exact prompt the CLI sent; `quill verify` rebuilds
    that prompt from the current inputs and compares. `response_sha256` is the hash of the
    host transcript kept beside the JSON. A receipt raises the cost of misreporting a
    reading's origin; it is not a signature, and anyone who can write the file can forge it.
    """
    tool: str
    quill_version: str
    host: str
    host_version: str
    prompt_sha256: str = spec(pattern=SHA256_PATTERN, pattern_message="prompt_sha256 must be a lowercase sha256 hex digest")
    response_sha256: str = spec(pattern=SHA256_PATTERN, pattern_message="response_sha256 must be a lowercase sha256 hex digest")


@dataclass(frozen=True)
class ReadingOrigin:
    kind: str = spec(enum=READING_ORIGINS)
    blind: bool
    withheld_plan: bool
    producer: str
    recorded_at: str
    run: RunReceipt | None = None


@dataclass(frozen=True)
class SemanticAssessment:
    status: str = spec(enum=SEMANTIC_STATUSES)  # assessed | unassessed | uncertain
    substantive: bool | None = None
    reason: str = spec("", empty=True)
    provenance: str = spec("observed_text", enum=PROVENANCE_KINDS)


@dataclass(frozen=True)
class ObservedClaim:
    """A claim the blind reader found in a span, in the reader's own words (no plan IDs)."""
    statement: str
    supported_by_quote: bool = True
    inference_matches_quote: bool = True


@dataclass(frozen=True)
class ObservedEvidence:
    """A quantitative statement the blind reader found in a span, as the text states it."""
    quantity: str
    value: str | float | int | None = None
    baseline: str | float | int | None = None
    units: str | None = None
    direction: str | None = spec(None, enum=DIRECTIONS)
    setting: str | None = None
    population: str | None = None


@dataclass(frozen=True)
class ObservedQualification:
    """A limitation, condition or scope restriction the blind reader found in a span."""
    text: str
    applies_to: str = spec("", empty=True)


@dataclass(frozen=True)
class ObservedSpan:
    """One passage of the draft as the blind reader saw it.

    The `quote` identifies the passage; `quill verify` locates it in the draft bytes.
    Offsets are optional (a reader rarely computes UTF-8 byte offsets reliably); when
    given, they must match the quote exactly. `occurrence` (1-based) picks one of
    several identical passages.
    """
    span_id: str
    file: str
    start_byte: int | None = spec(minimum=0, input_default=None)
    end_byte: int | None = spec(minimum=0, input_default=None)
    quote: str
    roles: tuple[str, ...] = spec(enum=MOVE_ROLES, nonempty="span must have at least one role")
    summary: str
    concepts_introduced: tuple[str, ...] = ()
    concepts_assumed: tuple[str, ...] = ()
    claims: tuple[ObservedClaim, ...] = ()
    evidence: tuple[ObservedEvidence, ...] = ()
    qualifications: tuple[ObservedQualification, ...] = ()
    promises_opened: tuple[str, ...] = ()
    promises_resolved: tuple[str, ...] = ()
    semantic_assessment: SemanticAssessment = spec(default_factory=lambda: SemanticAssessment(status="unassessed"), null_is_absent=True)
    occurrence: int | None = spec(None, minimum=1)


@dataclass(frozen=True)
class ObservedRelation:
    """A relationship the blind reader saw between spans of the draft (span IDs only)."""
    type: str = spec(enum=RELATION_TYPES)
    kind: str
    origins: tuple[str, ...] = spec(nonempty=True)
    targets: tuple[str, ...] = spec(nonempty=True)


@dataclass(frozen=True)
class IndependentReading:
    """What a blind reader recovers from the draft alone.

    It holds no brief or plan identifiers: a reader who never saw the plan cannot
    produce them. A separate `PlanAlignment` maps these observations to the plan.
    """
    schema_version: str = spec(const=SCHEMA_VERSION)
    draft_path: str
    draft_sha256: str
    reader_id: str
    entry_point: str
    origin: ReadingOrigin
    spans: tuple[ObservedSpan, ...]
    reconstructed_stakes: str = spec(empty=True)
    reconstructed_main_claims: tuple[str, ...]
    reconstructed_objections: tuple[str, ...] = ()
    relations: tuple[ObservedRelation, ...] = ()
    unknowns: tuple[str, ...] = ()
    transfer_response: str | None = spec(None, empty=True)

    def to_dict(self) -> dict[str, Any]:
        return _drop_absent_run(_to_plain(asdict(self)))


def reading_digest(reading: IndependentReading) -> str:
    """Canonical digest of a parsed reading; an alignment pins the exact reading it maps."""
    return sha256_json(reading.to_dict())


@dataclass(frozen=True)
class ObservationRef:
    """Points at one observation in a reading: `spans[span_id].<field>[index]`."""
    span_id: str
    index: int = spec(minimum=0)


@dataclass(frozen=True)
class AlignmentOrigin:
    kind: str = spec(enum=ALIGNMENT_ORIGINS)
    producer: str
    recorded_at: str
    run: RunReceipt | None = None


@dataclass(frozen=True)
class MoveAlignment:
    move_id: str
    span_ids: tuple[str, ...]
    confidence: str = spec(enum=ALIGNMENT_CONFIDENCES)
    reason: str = spec("", empty=True)


@dataclass(frozen=True)
class ClaimAlignment:
    claim_id: str
    confidence: str = spec(enum=ALIGNMENT_CONFIDENCES)
    observed: tuple[ObservationRef, ...] = ()  # into spans[].claims
    main_claim_indices: tuple[int, ...] = spec((), minimum=0)  # into reconstructed_main_claims
    reason: str = spec("", empty=True)


@dataclass(frozen=True)
class EvidenceAlignment:
    span_id: str
    index: int = spec(minimum=0)  # into spans[span_id].evidence
    confidence: str = spec(enum=ALIGNMENT_CONFIDENCES)
    claim_id: str | None = None
    source_id: str | None = None
    context: str | None = None
    reason: str = spec("", empty=True)


@dataclass(frozen=True)
class QualificationAlignment:
    claim_id: str
    qualification: str  # the planned qualification, verbatim from plan.json
    confidence: str = spec(enum=ALIGNMENT_CONFIDENCES)
    observed: tuple[ObservationRef, ...] = ()  # into spans[].qualifications
    reason: str = spec("", empty=True)


@dataclass(frozen=True)
class PlanAlignment:
    """The comparison step: maps a blind reading's observations to the brief and plan.

    It is produced after the reading, by a step that sees the plan, and is pinned to
    the exact draft bytes and reading digest. Values, directions and quotes always
    come from the blind reading; the alignment only says which planned item each
    observation realizes.
    """
    schema_version: str = spec(const=SCHEMA_VERSION)
    draft_sha256: str
    reading_digest: str
    brief_id: str
    plan_id: str
    origin: AlignmentOrigin
    moves: tuple[MoveAlignment, ...] = ()
    claims: tuple[ClaimAlignment, ...] = ()
    evidence: tuple[EvidenceAlignment, ...] = ()
    qualifications: tuple[QualificationAlignment, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return _drop_absent_run(_to_plain(asdict(self)))


@dataclass(frozen=True)
class Finding:
    rule_id: str
    checklist_rules: tuple[str, ...]
    severity: str = spec(enum=SEVERITIES)
    stage: str
    location: dict[str, Any]
    failed_condition: str
    evidence_path: tuple[str, ...]
    assumption_provenance: str
    reader_effect: str
    possible_repair: str

    def to_dict(self) -> dict[str, Any]:
        return _to_plain(asdict(self))


@dataclass(frozen=True)
class ApprovedException:
    rule_id: str
    approver: str
    reason: str
    target_digest: str
    recorded_at: str


@dataclass(frozen=True)
class VerificationRecord:
    schema_version: str = spec(const=SCHEMA_VERSION)
    record_kind: str = spec(enum=frozenset({"verification_certificate"}))
    stage: str = spec(enum=frozenset({"plan_only", "draft_verify", "controlled_handoff"}))
    status: str = spec(enum=frozenset({"passed", "failed", "incomplete"}))
    exit_code: int = spec(schema={"enum": [0, 1, 2]})
    inputs: dict[str, Any]
    checks_run: tuple[str, ...]
    checks_unavailable: tuple[dict[str, str], ...]
    layers: dict[str, str]
    findings: tuple[Finding, ...]
    summary: dict[str, Any] = field(default_factory=dict)
    exceptions: tuple[ApprovedException, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return _to_plain(asdict(self))


# --- Generic decoding ---


@dataclass(frozen=True)
class _FieldRule:
    name: str
    type: Any
    rules: dict[str, Any]
    required: bool
    default: Any  # a zero-argument callable returning the default


_RULE_CACHE: dict[type, tuple[_FieldRule, ...]] = {}
_NO_RULES: dict[str, Any] = spec().metadata["quill"]


def _field_rules(cls: type) -> tuple[_FieldRule, ...]:
    if cls not in _RULE_CACHE:
        hints = typing.get_type_hints(cls)
        out = []
        for f in fields(cls):
            rules = f.metadata.get("quill", _NO_RULES)
            if rules["input_default"] is not MISSING:
                value = rules["input_default"]
                default, required = (lambda v=value: v), False
            elif f.default is not MISSING:
                default, required = (lambda v=f.default: v), False
            elif f.default_factory is not MISSING:
                default, required = f.default_factory, False
            else:
                default, required = (lambda: None), True
            out.append(_FieldRule(f.name, hints[f.name], rules, required, default))
        _RULE_CACHE[cls] = tuple(out)
    return _RULE_CACHE[cls]


def _is_number_or_str(args: tuple[Any, ...]) -> bool:
    return {a for a in args if a is not type(None)} == {str, float, int}


def _decode_value(tp: Any, val: Any, path: str, rules: dict[str, Any]) -> Any:
    if rules["decoder"] is not None:
        return rules["decoder"](val, path)
    origin, args = typing.get_origin(tp), typing.get_args(tp)
    if origin in (types.UnionType, typing.Union):
        if _is_number_or_str(args):
            return _opt_number_or_str(val, path)
        if val is None and type(None) in args:
            return None
        (inner,) = [a for a in args if a is not type(None)]
        return _decode_value(inner, val, path, rules)
    if tp is str:
        if rules["enum"] is not None:
            return _req_enum(val, path, rules["enum"])
        s = _req_str(val, path, allow_empty=rules["empty"])
        if rules["const"] is not None and s != rules["const"]:
            raise ContractError(f"unsupported schema_version {s!r}; expected {rules['const']!r}", path,
                                rule_id="INPUT.UNSUPPORTED_VERSION")
        if rules["pattern"] is not None and not re.fullmatch(rules["pattern"], s):
            raise ContractError(rules["pattern_message"] or f"must match {rules['pattern']}", path)
        return s
    if tp is bool:
        return _req_bool(val, path)
    if tp is int:
        return _req_int(val, path, minimum=rules["minimum"])
    if origin is tuple:
        items = _req_list(val, path)
        if rules["nonempty"] and not items:
            message = rules["nonempty"] if isinstance(rules["nonempty"], str) else "list must not be empty"
            raise ContractError(message, path)
        item_type = args[0]
        item_rules = {**_NO_RULES, "enum": rules["enum"], "minimum": rules["minimum"]}
        out = []
        for i, item in enumerate(items):
            ip = f"{path}[{i}]"
            if is_dataclass(item_type) and rules["shorthand"] and isinstance(item, str):
                out.append(item_type(_req_str(item, ip)))
            else:
                out.append(_decode_value(item_type, item, ip, item_rules))
        return tuple(out)
    if is_dataclass(tp):
        return decode(tp, val, path)
    raise TypeError(f"no decoder for {tp!r} at {path}")


def decode(cls: type, raw: Any, path: str = "$") -> Any:
    """Decode one JSON object into `cls`, enforcing every field's type and `spec` rules.

    Unknown keys, missing required keys, wrong types, blank strings, values outside an
    enumeration, and empty lists that must not be empty are all rejected with the
    field's JSON path. Cross-field rules are left to the caller.
    """
    frs = _field_rules(cls)
    d = _req_dict(raw, path, allowed=frozenset(fr.name for fr in frs),
                  required=frozenset(fr.name for fr in frs if fr.required))
    kwargs: dict[str, Any] = {}
    for fr in frs:
        if fr.name not in d or (fr.rules["null_is_absent"] and d[fr.name] is None):
            kwargs[fr.name] = fr.default()
        else:
            kwargs[fr.name] = _decode_value(fr.type, d[fr.name], f"{path}.{fr.name}", fr.rules)
    return cls(**kwargs)


# --- Cross-field rules ---


def _unique(seen: set[Any], key: Any, what: str, path: str) -> None:
    if key in seen:
        raise ContractError(f"duplicate {what} {key!r}", path, rule_id="INPUT.DUPLICATE_ID")
    seen.add(key)


def _check_budget(budget: WordBudget | None, path: str) -> None:
    if budget is not None and budget.min is not None and budget.max is not None and budget.max < budget.min:
        raise ContractError("max < min", path, rule_id="INPUT.INVALID_RANGE")


def _check_brief(b: Brief) -> None:
    for i, sp in enumerate(b.scope.authorized_spans):
        path = f"$.scope.authorized_spans[{i}]"
        if (sp.start_byte is None) != (sp.end_byte is None) or (
                sp.start_byte is not None and sp.end_byte is not None and sp.end_byte < sp.start_byte):
            raise ContractError("invalid byte range", path, rule_id="INPUT.INVALID_RANGE")
        if (sp.start_line is None) != (sp.end_line is None) or (
                sp.start_line is not None and sp.end_line is not None and sp.end_line < sp.start_line):
            raise ContractError("invalid line range", path, rule_id="INPUT.INVALID_RANGE")
        if sp.start_byte is None and sp.start_line is None:
            raise ContractError("authorized span needs byte or line range", path)
    for i, pr in enumerate(b.scope.protected_ranges):
        path = f"$.scope.protected_ranges[{i}]"
        if pr.end_byte <= pr.start_byte:
            raise ContractError("end_byte must exceed start_byte", path, rule_id="INPUT.INVALID_RANGE")
        if pr.quote is None and pr.sha256 is None:
            raise ContractError("protected range requires quote or sha256", path)

    readers: set[str] = set()
    for i, r in enumerate(b.readers):
        _unique(readers, r.id, "reader id", f"$.readers[{i}].id")
    outcomes: set[str] = set()
    for i, o in enumerate(b.outcomes):
        _unique(outcomes, o.id, "outcome id", f"$.outcomes[{i}].id")
        if o.reader_id not in readers:
            raise ContractError(f"outcome references unknown reader_id {o.reader_id!r}", f"$.outcomes[{i}].reader_id",
                                rule_id="INPUT.DANGLING_REF")
    sources: set[str] = set()
    for i, s in enumerate(b.sources):
        _unique(sources, s.id, "source id", f"$.sources[{i}].id")
    claims: set[str] = set()
    for i, c in enumerate(b.claims):
        _unique(claims, c.id, "claim id", f"$.claims[{i}].id")
        for sid in c.allowed_sources:
            if sid not in sources:
                raise ContractError(f"claim references unknown source {sid!r}", f"$.claims[{i}].allowed_sources",
                                    rule_id="INPUT.DANGLING_REF")
    for i, o in enumerate(b.outcomes):
        for cid in o.required_claims:
            if cid not in claims:
                raise ContractError(f"outcome {o.id!r} references unknown claim {cid!r}",
                                    f"$.outcomes[{i}].required_claims", rule_id="INPUT.DANGLING_REF")
    req = b.requirements
    if req.max_words is not None and req.min_words is not None and req.max_words < req.min_words:
        raise ContractError("max_words < min_words", "$.requirements", rule_id="INPUT.INVALID_RANGE")


def _check_plan(p: Plan) -> None:
    sections: set[str] = set()
    paragraphs: set[str] = set()
    moves: set[str] = set()
    obligations: set[str] = set()
    for si, s in enumerate(p.sections):
        sp = f"$.sections[{si}]"
        _unique(sections, s.id, "section id", f"{sp}.id")
        for pi, para in enumerate(s.paragraphs):
            pp = f"{sp}.paragraphs[{pi}]"
            _unique(paragraphs, para.id, "paragraph id", f"{pp}.id")
            for mi, m in enumerate(para.moves):
                mp = f"{pp}.moves[{mi}]"
                _unique(moves, m.id, "move id", f"{mp}.id")
                for kind in ("previews", "asks"):
                    for oi, ob in enumerate(getattr(m, kind)):
                        _unique(obligations, ob.id, "obligation id", f"{mp}.{kind}[{oi}].id")
                _check_budget(m.word_budget, f"{mp}.word_budget")
            _check_budget(para.word_budget, f"{pp}.word_budget")
        _check_budget(s.word_budget, f"{sp}.word_budget")
    paths: set[str] = set()
    for i, rp in enumerate(p.reading_paths):
        rpp = f"$.reading_paths[{i}]"
        _unique(paths, rp.id, "reading_path id", f"{rpp}.id")
        for mid in rp.move_ids:
            if mid not in moves:
                raise ContractError(f"reading_path references unknown move {mid!r}", f"{rpp}.move_ids",
                                    rule_id="INPUT.DANGLING_REF")
        for li, link in enumerate(rp.authorized_links):
            if link.from_move not in moves or link.to_move not in moves:
                raise ContractError("authorized_link references unknown move", f"{rpp}.authorized_links[{li}]",
                                    rule_id="INPUT.DANGLING_REF")


def _check_reading(r: IndependentReading) -> None:
    spans: set[str] = set()
    for i, s in enumerate(r.spans):
        sp = f"$.spans[{i}]"
        _unique(spans, s.span_id, "span_id", f"{sp}.span_id")
        # Absent and null both mean "locate the quote" (to_dict writes null).
        if (s.start_byte is None) != (s.end_byte is None):
            raise ContractError("give both start_byte and end_byte, or neither", sp, rule_id="INPUT.INVALID_RANGE")
        if s.start_byte is not None and s.end_byte is not None and s.end_byte <= s.start_byte:
            raise ContractError("end_byte must exceed start_byte", sp, rule_id="INPUT.INVALID_RANGE")
        if s.occurrence is not None and s.start_byte is not None:
            raise ContractError("give byte offsets or occurrence, not both", sp, rule_id="INPUT.INVALID_RANGE")
    for i, rel in enumerate(r.relations):
        for ref in rel.origins + rel.targets:
            if ref not in spans:
                raise ContractError(f"relation references unknown span_id {ref!r}", f"$.relations[{i}]",
                                    rule_id="INPUT.DANGLING_REF")


def _check_alignment_contract(a: PlanAlignment) -> None:
    """Uniqueness and non-empty confident mappings. References into the reading, brief and
    plan are checked by `quill verify`, which has them in hand."""
    moves: set[str] = set()
    for i, m in enumerate(a.moves):
        _unique(moves, m.move_id, "move alignment", f"$.moves[{i}].move_id")
        if m.confidence in CONFIDENT_ALIGNMENTS and not m.span_ids:
            raise ContractError("list must not be empty", f"$.moves[{i}].span_ids")
    claims: set[str] = set()
    for i, c in enumerate(a.claims):
        _unique(claims, c.claim_id, "claim alignment", f"$.claims[{i}].claim_id")
        if c.confidence in CONFIDENT_ALIGNMENTS and not c.observed and not c.main_claim_indices:
            raise ContractError(f"claim alignment {c.claim_id!r} with confidence {c.confidence!r} must cite an observation",
                                f"$.claims[{i}]", rule_id="INPUT.EMPTY_ALIGNMENT")
    evidence: set[tuple[str, int]] = set()
    for i, e in enumerate(a.evidence):
        key = (e.span_id, e.index)
        _unique(evidence, key, "evidence alignment for", f"$.evidence[{i}]")
        if e.confidence in CONFIDENT_ALIGNMENTS and e.source_id is None:
            raise ContractError(f"evidence alignment {key!r} with confidence {e.confidence!r} needs a source_id",
                                f"$.evidence[{i}]", rule_id="INPUT.EMPTY_ALIGNMENT")
    quals: set[tuple[str, str]] = set()
    for i, q in enumerate(a.qualifications):
        key = (q.claim_id, q.qualification)
        _unique(quals, key, "qualification alignment", f"$.qualifications[{i}]")
        if q.confidence in CONFIDENT_ALIGNMENTS and not q.observed:
            raise ContractError(f"qualification alignment {key!r} with confidence {q.confidence!r} must cite an observation",
                                f"$.qualifications[{i}]", rule_id="INPUT.EMPTY_ALIGNMENT")


# --- Strict parsers ---


def parse_brief(data: Any) -> Brief:
    brief = decode(Brief, data)
    _check_brief(brief)
    return brief


def parse_plan(data: Any) -> Plan:
    plan = decode(Plan, data)
    _check_plan(plan)
    return plan


def parse_independent_reading(data: Any) -> IndependentReading:
    reading = decode(IndependentReading, data)
    _check_reading(reading)
    return reading


def parse_plan_alignment(data: Any) -> PlanAlignment:
    """Parse the comparison step's mapping from a blind reading to the brief and plan."""
    alignment = decode(PlanAlignment, data)
    _check_alignment_contract(alignment)
    return alignment


def parse_exceptions(data: Any) -> tuple[ApprovedException, ...]:
    return tuple(decode(ApprovedException, raw, f"$[{i}]") for i, raw in enumerate(_req_list(data, "$")))


# --- JSON Schema, generated from the same field rules ---

_NONBLANK: dict[str, Any] = {"type": "string", "pattern": r"\S"}
_NULL: dict[str, Any] = {"type": "null"}


def _type_schema(tp: Any, rules: dict[str, Any], defs: dict[str, Any]) -> dict[str, Any]:
    if rules["schema"] is not None:
        return copy.deepcopy(rules["schema"])
    origin, args = typing.get_origin(tp), typing.get_args(tp)
    if origin in (types.UnionType, typing.Union):
        if _is_number_or_str(args):
            return {"anyOf": [{"type": "number"}, _NONBLANK, _NULL]}
        (inner,) = [a for a in args if a is not type(None)]
        return {"anyOf": [_type_schema(inner, rules, defs), _NULL]}
    if tp is str:
        if rules["enum"] is not None:
            return {"enum": sorted(rules["enum"])}
        if rules["const"] is not None:
            return {"const": rules["const"]}
        if rules["pattern"] is not None:
            return {"type": "string", "pattern": f"^{rules['pattern']}$"}
        return {"type": "string"} if rules["empty"] else dict(_NONBLANK)
    if tp is bool:
        return {"type": "boolean"}
    if tp is int:
        return {"type": "integer"} | ({"minimum": rules["minimum"]} if rules["minimum"] is not None else {})
    if origin is tuple:
        item_rules = {**_NO_RULES, "enum": rules["enum"], "minimum": rules["minimum"]}
        items = _type_schema(args[0], item_rules, defs)
        if rules["shorthand"]:
            items = {"anyOf": [_NONBLANK, items]}
        return {"type": "array", "items": items} | ({"minItems": 1} if rules["nonempty"] else {})
    if is_dataclass(tp):
        return _class_ref(tp, defs)
    if origin is dict:
        value = args[1] if len(args) == 2 else Any
        return {"type": "object"} | ({} if value is Any else {"additionalProperties": _type_schema(value, _NO_RULES, defs)})
    return {}


def _class_schema(cls: type, defs: dict[str, Any], *, closed: bool = True) -> dict[str, Any]:
    properties = {}
    for fr in _field_rules(cls):
        prop = _type_schema(fr.type, fr.rules, defs)
        if fr.rules["null_is_absent"]:
            prop = {"anyOf": [prop, _NULL]}
        properties[fr.name] = prop
    out: dict[str, Any] = {"type": "object", "additionalProperties": not closed,
                           "required": [fr.name for fr in _field_rules(cls) if fr.required],
                           "properties": properties}
    doc = (cls.__doc__ or "").strip()
    if doc and not doc.startswith(f"{cls.__name__}("):
        out = {"description": " ".join(doc.split("\n\n")[0].split())} | out
    return out


def _class_ref(cls: type, defs: dict[str, Any]) -> dict[str, Any]:
    if cls.__name__ not in defs:
        defs[cls.__name__] = {}  # placeholder so recursive references terminate
        defs[cls.__name__] = _class_schema(cls, defs)
    return {"$ref": f"#/$defs/{cls.__name__}"}


def _document_schema(cls: type, name: str, title: str) -> dict[str, Any]:
    defs: dict[str, Any] = {}
    root = _class_schema(cls, defs)
    out = {"$schema": "https://json-schema.org/draft/2020-12/schema",
           "$id": f"https://quill.local/schemas/{name}-{SCHEMA_VERSION}.json", "title": title, **root}
    if defs:
        out["$defs"] = defs
    return out


def export_json_schemas() -> dict[str, dict[str, Any]]:
    """JSON Schema (Draft 2020-12) generated from the contract dataclasses and their field rules.

    The parsers enforce the same rules (`decode`), so a document the schema rejects is one the
    CLI rejects. Cross-field rules (unique IDs, references between records, ranges whose ends
    depend on each other) are beyond JSON Schema and are checked only by the parsers.
    """
    return {
        "brief": _document_schema(Brief, "brief", "Quill Reader Brief"),
        "plan": _document_schema(Plan, "plan", "Quill Executable Argument Plan"),
        "reading": _document_schema(IndependentReading, "reading", "Quill Blind Reading"),
        "alignment": _document_schema(PlanAlignment, "alignment", "Quill Plan Alignment"),
        "verification": _document_schema(VerificationRecord, "verification", "Quill Verification Certificate"),
    }
