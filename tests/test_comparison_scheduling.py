"""Scheduling shared by the weekly workflow and the affected rerun selector."""

import yaml

from scripts import generate_affected_map as generator
from scripts import select_affected_suites as selector


def test_weekly_discovery_allows_a_named_dispatch_only():
    name = "ut-ui-grid"
    config = yaml.safe_load((generator.COMPARISONS_DIR / f"{name}.yaml").read_text())
    assert generator.ci_routing(config) == (name, None)
    assert not selector.include_by_schedule(name, config)
    assert selector.include_by_schedule(name, config, only=name)
    assert not selector.include_by_schedule(name, config, only="other")
    assert selector.include_by_schedule("other", {})
    assert not selector.include_by_schedule("other", {}, only=name)
    assert generator.repos_for_registry_config(config) == set()


def test_affected_rerun_honors_schedule_even_after_mapping(tmp_path, monkeypatch):
    monkeypatch.setattr(generator, "COMPARISONS_DIR", tmp_path)
    runner = {
        "type": "state-ui-grid",
        "parameters": {
            "outputs": {
                "max_weeks": {"axiom_output": "us-ut:policies/ui#max_weeks"},
            }
        },
    }
    for name, options in (("paused", {"scheduled": False}), ("regular", {})):
        (tmp_path / f"{name}.yaml").write_text(
            yaml.safe_dump({"name": name, "runner": runner, **options})
        )
    affected = generator.build_map()
    paused, regular = affected["suites"]
    assert paused["name"] == "paused" and paused["scheduled"] is False
    assert paused["repos"] == regular["repos"] == ["TheAxiomFoundation/rulespec-us"]
    assert selector.runnable_names(selector.select(affected, {}, {})) == ["regular"]
    assert selector.runnable_names(selector.force_all_selection(affected)) == [
        "regular"
    ]
