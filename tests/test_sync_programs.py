import json
import sys

import pytest
from hypothesis import given, settings, strategies as st

from axiom_oracles.core.case import LEGACY_CONCEPT_IDS
from dashboard.scripts import sync_programs


@settings(deadline=None)
@given(st.sampled_from(list(LEGACY_CONCEPT_IDS.items())), st.booleans())
def test_snap_sync_keeps_curated_program(tmp_path_factory, pair, reverse):
    prior, requested = reversed(pair) if reverse else pair
    root = tmp_path_factory.mktemp("sync")
    output = root / "programs.json"
    mappings = root / "mappings.yaml"
    target = pair[0].split("#")[1]
    curated = {
        "rule_aliases": ["curated_rule"], "encoding_status": "partial",
        "encoding_note": "verified", "statute_label": "custom", "program_family": "SNAP",
        "subsection_name": "custom section", "oracles": ["policyengine"],
    }
    output.write_text(json.dumps({"programs": [{"id": prior, **curated}]}))
    mappings.write_text(json.dumps({"concepts": {requested: {"targets": {"axiom": target}}}}))
    entry = {"corpus": "example", "file": "example", "label": "example"}
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sync_programs, "build_rule_index", lambda roots: {"curated_rule": [entry]})
        patch.setattr(sys, "argv", ["sync", "--corpus", str(root), "--mappings", str(mappings),
                                   "--output", str(output)])
        assert sync_programs.main() == 0
    [program] = json.loads(output.read_text())["programs"]
    assert program["coverage"] == [entry]
    assert program["id"] == pair[1]
    assert all(program[key] == value for key, value in curated.items())
