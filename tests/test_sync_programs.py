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


SNAP = {
    "us:programs/snap#benefit": ("snap_benefit", "7 USC § 2017(a)"),
    "us:programs/snap#eligible": ("snap_eligible", "7 USC § 2014"),
}


def _sync(tmp_path, monkeypatch, programs):
    """Sync these prior programs against the two SNAP concepts."""
    output = tmp_path / "programs.json"
    output.write_text(json.dumps({"programs": programs}))
    concepts = {key: {"targets": {"axiom": rule}} for key, (rule, _) in SNAP.items()}
    mappings = tmp_path / "mappings.yaml"
    mappings.write_text(json.dumps({"concepts": concepts}))
    entry = {"corpus": "example", "file": "example", "label": "example"}
    index = {name: [entry] for name, _ in SNAP.values()}
    monkeypatch.setattr(sync_programs, "build_rule_index", lambda roots: index)
    argv = ["--corpus", tmp_path, "--mappings", mappings, "--output", output]
    monkeypatch.setattr(sys, "argv", ["sync", *map(str, argv)])
    assert sync_programs.main() == 0
    return {p["id"]: p for p in json.loads(output.read_text())["programs"]}


@pytest.mark.parametrize(
    "label", ["7 USC § 2014(u)", "7 USC § 2014/o", "7 U.S.C. 2014 (O)(1)", None]
)
def test_sync_drops_text_that_cites_a_retired_provision(tmp_path, monkeypatch, label):
    note = "No file at us:statutes/7/2014/o in the provided corpus."
    prior = [
        {"id": old, "rule_aliases": [old.split("#")[1]], "encoding_note": note}
        for old in LEGACY_CONCEPT_IDS
    ]
    for program in prior:
        if label is not None:
            program["statute_label"] = label

    synced = _sync(tmp_path, monkeypatch, prior)

    for concept_id, (rule, statute) in SNAP.items():
        assert synced[concept_id]["axiom_target"] == rule
        assert synced[concept_id]["statute_label"] == statute
        assert synced[concept_id]["encoding_status"] == "present"
        assert "encoding_note" not in synced[concept_id]


@pytest.mark.parametrize(
    "text",
    ["7 USC § 2014", "7 USC § 2014(n)", "7 USC § 2015(o)", "2014 U.S.C., title 7"],
)
def test_sync_keeps_text_that_cites_another_provision(tmp_path, monkeypatch, text):
    curated = {"statute_label": text, "encoding_note": text}
    prior = [
        {"id": concept_id, "rule_aliases": [rule], **curated}
        for concept_id, (rule, _) in SNAP.items()
    ]

    synced = _sync(tmp_path, monkeypatch, prior)

    for concept_id in SNAP:
        assert synced[concept_id]["statute_label"] == text
        assert synced[concept_id]["encoding_note"] == text


def test_other_program_keeps_its_title_42_citation(tmp_path):
    text = "42 USC § 2014(o)"
    program = {"id": "us:programs/other#eligible", "statute_label": text, "encoding_note": text}
    path = tmp_path / "programs.json"
    path.write_text(json.dumps({"programs": [program]}))
    assert sync_programs.load_existing(path)[program["id"]] == program


def test_the_published_programs_cite_no_retired_provision():
    path = sync_programs.REPO_ROOT / "dashboard/public/data/programs.json"
    programs = {p["id"]: p for p in json.loads(path.read_text())["programs"]}

    for concept_id, (rule, statute) in SNAP.items():
        assert programs[concept_id]["axiom_target"] == rule
        assert programs[concept_id]["statute_label"] == statute
    text = json.dumps([programs[key] for key in SNAP], ensure_ascii=False)
    assert not sync_programs._RETIRED_CITATION.search(text)
