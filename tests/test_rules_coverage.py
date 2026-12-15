"""Executable coverage test: every Quill checklist rule must be mapped to a verification layer."""
from __future__ import annotations

from pathlib import Path
import re

from quill.rules import RULE_COVERAGE, VerificationLayer, facets_by_layer

ROOT = Path(__file__).resolve().parents[1]
CHECKLIST_PATH = ROOT / "skills/quill/references/checklist.md"
RULE_RE = re.compile(r"^\*\*([A-Z]\d+) · ([^*]+)\.\*\*", re.M)


def test_every_checklist_rule_is_explicitly_mapped_and_no_stale_rules_exist():
    text = CHECKLIST_PATH.read_text(encoding="utf-8")
    checklist_ids = [m.group(1) for m in RULE_RE.finditer(text)]
    assert len(checklist_ids) == len(set(checklist_ids)) >= 30

    mapped_ids = set(RULE_COVERAGE.keys())
    assert set(checklist_ids) == mapped_ids, (
        f"missing={sorted(set(checklist_ids) - mapped_ids)}, "
        f"stale={sorted(mapped_ids - set(checklist_ids))}"
    )


def test_every_mapped_rule_has_nonempty_facets_and_valid_layers():
    seen_facets: set[str] = set()
    for rule_id, mapping in RULE_COVERAGE.items():
        assert mapping.rule_id == rule_id
        assert mapping.title.strip()
        assert mapping.facets, f"{rule_id} has no facets"
        for facet in mapping.facets:
            assert facet.facet_id.startswith(f"{rule_id}.")
            assert facet.facet_id not in seen_facets
            seen_facets.add(facet.facet_id)
            assert isinstance(facet.layer, VerificationLayer)
            assert facet.description.strip()
            assert facet.stage in {"plan", "draft_spans", "evidence", "reading", "handoff", "human"}

    by_layer = facets_by_layer()
    for layer in VerificationLayer:
        assert by_layer[layer], f"expected at least one facet in layer {layer.value}"
