"""The published JSON Schemas and the parsers come from the same field rules.

Every document the parser accepts must validate against the schema, and every document
the parser rejects for a reason JSON Schema can express (unknown or missing fields, wrong
types, blank strings, values outside an enumeration, empty lists) must fail the schema too.
Only cross-field rules (unique IDs, references, dependent ranges) are parser-only.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

jsonschema = pytest.importorskip("jsonschema")

from quill.contracts import (  # noqa: E402
    ContractError,
    export_json_schemas,
    parse_brief,
    parse_independent_reading,
    parse_plan,
    parse_plan_alignment,
)
from quill.verify import verify_draft  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = ROOT / "evals/fixtures/school-ranking"
SCHEMAS = export_json_schemas()
PARSERS = {"brief": parse_brief, "plan": parse_plan, "reading": parse_independent_reading,
           "alignment": parse_plan_alignment}
FILES = {"brief": "brief.json", "plan": "plan.json", "reading": "reading_simulated.json",
         "alignment": "alignment_simulated.json"}
# Rejections that depend on several fields at once; JSON Schema cannot state them.
CROSS_FIELD_RULES = {"INPUT.DUPLICATE_ID", "INPUT.DANGLING_REF", "INPUT.INVALID_RANGE", "INPUT.EMPTY_ALIGNMENT"}
CROSS_FIELD_MESSAGES = ("authorized span needs byte or line range", "protected range requires quote or sha256")
VALUES = [None, "", "  ", 0, -1, 7, 1.5, True, "bogus", [], {}, ["x"], [""], {"zzz": 1}]


def _validator(kind: str):
    cls = jsonschema.validators.validator_for(SCHEMAS[kind])
    cls.check_schema(SCHEMAS[kind])
    return cls(SCHEMAS[kind])


def _mutations(doc):
    def walk(node, path):
        yield path, node
        if isinstance(node, dict):
            for k, v in node.items():
                yield from walk(v, path + (k,))
        elif isinstance(node, list):
            for i, v in enumerate(node):
                yield from walk(v, path + (i,))

    def at(d, path):
        for p in path:
            d = d[p]
        return d

    for path, node in list(walk(doc, ())):
        if path:
            for v in VALUES:
                m = copy.deepcopy(doc)
                at(m, path[:-1])[path[-1]] = v
                yield m
        if isinstance(node, dict):
            for k in list(node):
                m = copy.deepcopy(doc)
                del at(m, path)[k]
                yield m
            m = copy.deepcopy(doc)
            at(m, path)["zzz_extra"] = 1
            yield m


@pytest.mark.parametrize("kind", sorted(PARSERS))
def test_generated_schema_agrees_with_parser(kind):
    validator = _validator(kind)
    base = json.loads((FIXTURE_DIR / FILES[kind]).read_text(encoding="utf-8"))
    assert validator.is_valid(base)
    checked = 0
    for doc in _mutations(base):
        try:
            PARSERS[kind](copy.deepcopy(doc))
        except ContractError as exc:
            cross_field = exc.rule_id in CROSS_FIELD_RULES or exc.message in CROSS_FIELD_MESSAGES or (
                kind == "alignment" and exc.path.endswith(".span_ids"))
            if not cross_field:
                assert not validator.is_valid(doc), (exc.rule_id, exc.path, exc.message)
        else:
            errors = [e.message for e in validator.iter_errors(doc)]
            assert not errors, errors[:3]
        checked += 1
    assert checked > 500


def test_schemas_are_deep_not_placeholders():
    plan = SCHEMAS["plan"]
    move = plan["$defs"]["MoveNode"]
    assert move["additionalProperties"] is False
    assert set(move["required"]) == {"id", "objective", "roles"}
    assert move["properties"]["roles"]["items"]["enum"]
    assert move["properties"]["requires"]["items"]["anyOf"][0] == {"type": "string", "pattern": r"\S"}
    reading = SCHEMAS["reading"]
    span = reading["$defs"]["ObservedSpan"]
    assert span["properties"]["start_byte"]["anyOf"][1] == {"type": "null"}
    assert "start_byte" not in span["required"]
    assert reading["$defs"]["RunReceipt"]["properties"]["prompt_sha256"]["pattern"] == "^[0-9a-f]{64}$"
    # No object anywhere is left as an untyped placeholder.
    def objects(node):
        if isinstance(node, dict):
            if node.get("type") == "object" and "properties" not in node and "additionalProperties" not in node:
                yield node
            for v in node.values():
                yield from objects(v)
        elif isinstance(node, list):
            for v in node:
                yield from objects(v)
    for kind in ("brief", "plan", "reading", "alignment"):
        assert not list(objects(SCHEMAS[kind])), kind


def test_verification_records_validate_against_their_schema():
    brief = parse_brief(json.loads((FIXTURE_DIR / "brief.json").read_text(encoding="utf-8")))
    plan = parse_plan(json.loads((FIXTURE_DIR / "plan.json").read_text(encoding="utf-8")))
    reading = parse_independent_reading(json.loads((FIXTURE_DIR / "reading_simulated.json").read_text(encoding="utf-8")))
    record = verify_draft((FIXTURE_DIR / "draft.tex").read_bytes(), "evals/fixtures/school-ranking/draft.tex",
                          brief, plan, reading=reading)
    errors = [e.message for e in _validator("verification").iter_errors(record.to_dict())]
    assert not errors, errors[:3]
