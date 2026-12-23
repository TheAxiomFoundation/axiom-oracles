import hashlib
import importlib
import types
from unittest.mock import Mock

import pytest
from click.testing import CliRunner
from hypothesis import given, settings
from hypothesis import strategies as st

from axiom_oracles.adapters.taxsim.projection import taxsim_input_for_case
from axiom_oracles.core.case import Concepts
from axiom_oracles.core.geography import GeographyScope
from axiom_oracles.populations.populace_us import (
    HF_DATASET_PINS,
    NYC_ECPS_REVISION_ENV,
    NYC_ECPS_SHA256_ENV,
    NYC_ENHANCED_CPS_DATASET,
    NYC_ENHANCED_CPS_PIN,
    POPULACE_PINS,
    POPULACE_US_DATASET,
    PopulacePin,
    PopulaceUsCaseLoader,
    _PERSON_NON_WAGE_VARIABLES,
    _STRICT_PERSON_NON_WAGE_VARIABLES,
    _TAX_UNIT_PERSON_NON_WAGE_VARIABLES,
    _clean_number,
    _resolve_hf_dataset,
    _resolve_microcosm_dataset,
    _scope_from_geography,
    dataset_for_scope,
    load_populace_us_cases,
    resolve_nyc_enhanced_cps_path,
)


def _install_fake_hf(monkeypatch, *, on_download):
    """Stub huggingface_hub so resolution tests need no network/heavy install.

    ``on_download`` records the kwargs the resolver passes to
    ``hf_hub_download`` and returns a local path (a real file, so the sha256
    gate reads actual bytes).
    """
    stub = types.ModuleType("huggingface_hub")
    stub.hf_hub_download = on_download
    monkeypatch.setitem(__import__("sys").modules, "huggingface_hub", stub)


def _artifact_file(tmp_path, contents: bytes):
    """Write ``contents`` to a temp artifact and return (path, its sha256)."""
    path = tmp_path / "populace_us_2024.h5"
    path.write_bytes(contents)
    return str(path), hashlib.sha256(contents).hexdigest()


def test_national_scope_defaults_to_the_microcosm_artifact() -> None:
    assert dataset_for_scope(None) == POPULACE_US_DATASET
    assert dataset_for_scope(GeographyScope(type="census_state", geoid="06")) == (
        POPULACE_US_DATASET
    )


def test_nyc_scope_uses_nyc_enhanced_cps_dataset() -> None:
    # The one remaining eCPS-derived path: populace-us has no place grain
    # yet (PolicyEngine/microcosm#204), so NYC keeps its dedicated file.
    assert (
        dataset_for_scope(GeographyScope(type="census_place", geoid="3651000"))
        == NYC_ENHANCED_CPS_DATASET
    )


def test_certified_microcosm_us_artifact_is_pinned() -> None:
    # The default US population must be content-pinned, not HF-latest: latest
    # follows the sparse L0 refit with dead input bases (microcosm#278).
    pin = POPULACE_PINS[("policyengine/populace-us", "populace_us_2024.h5")]
    assert pin.revision == "populace-us-2024-f0af251-703bd81a565c-20260620T201958Z"
    assert pin.sha256 == (
        "16be6338f9d0b3c339883dae59949e995663b64cf145de6728b3dd0f916c5d5f"
    )


def test_microcosm_reference_resolves_pinned_revision_and_verifies_hash(
    monkeypatch, tmp_path
) -> None:
    # huggingface_hub arrives with the policyengine extra; stub it so the
    # resolution contract tests without the heavyweight install.
    pin = POPULACE_PINS[("policyengine/populace-us", "populace_us_2024.h5")]
    local, digest = _artifact_file(tmp_path, b"dense-certified-bytes")
    monkeypatch.setitem(
        POPULACE_PINS,
        ("policyengine/populace-us", "populace_us_2024.h5"),
        PopulacePin(revision=pin.revision, sha256=digest),
    )
    calls = {}

    def fake_download(*, repo_id, filename, repo_type, revision):
        calls.update(
            repo_id=repo_id, filename=filename, repo_type=repo_type, revision=revision
        )
        return local

    _install_fake_hf(monkeypatch, on_download=fake_download)
    path = _resolve_microcosm_dataset(POPULACE_US_DATASET)
    assert path == local
    # The pinned revision is passed through, and the repo is the dataset repo.
    assert calls == {
        "repo_id": "policyengine/populace-us",
        "filename": "populace_us_2024.h5",
        "repo_type": "dataset",
        "revision": pin.revision,
    }


def test_microcosm_resolution_fails_loudly_on_sha256_mismatch(
    monkeypatch, tmp_path
) -> None:
    # A moved tag or corrupt transfer must raise, never silently swap the
    # population under a comparison.
    pin = POPULACE_PINS[("policyengine/populace-us", "populace_us_2024.h5")]
    local, _ = _artifact_file(tmp_path, b"sparse-wrong-artifact")
    monkeypatch.setitem(
        POPULACE_PINS,
        ("policyengine/populace-us", "populace_us_2024.h5"),
        PopulacePin(revision=pin.revision, sha256="0" * 64),
    )

    def fake_download(*, repo_id, filename, repo_type, revision):
        return local

    _install_fake_hf(monkeypatch, on_download=fake_download)
    with pytest.raises(RuntimeError, match="failed its sha256 check"):
        _resolve_microcosm_dataset(POPULACE_US_DATASET)


def test_unregistered_populace_with_inline_revision_is_refused(
    monkeypatch, tmp_path
) -> None:
    # An unregistered populace:// repo/file must fail closed even when an inline
    # @revision is provided (revision alone without a certified sha256 pin is unsafe).
    def fake_download(*, repo_id, filename, repo_type, revision):  # pragma: no cover
        raise AssertionError("must not download unregistered populace:// artifact")

    _install_fake_hf(monkeypatch, on_download=fake_download)
    with pytest.raises(ValueError, match="Unregistered populace://"):
        _resolve_microcosm_dataset(
            "populace://policyengine/populace-us-experiments/probe.h5@abc123"
        )


def test_inline_revision_conflicting_with_pin_raises(monkeypatch, tmp_path) -> None:
    # If a caller pins a different revision inline than the registered pin,
    # refuse rather than resolve an ambiguous reference.
    def fake_download(*, repo_id, filename, repo_type, revision):  # pragma: no cover
        raise AssertionError("must not download on ambiguous pin")

    _install_fake_hf(monkeypatch, on_download=fake_download)
    with pytest.raises(ValueError, match="ambiguous pin"):
        _resolve_microcosm_dataset(POPULACE_US_DATASET + "@some-other-revision")


def test_unregistered_populace_without_revision_is_refused(
    monkeypatch, tmp_path
) -> None:
    def fake_download(*, repo_id, filename, repo_type, revision):  # pragma: no cover
        raise AssertionError("must not download unregistered populace:// artifact")

    _install_fake_hf(monkeypatch, on_download=fake_download)
    with pytest.raises(ValueError, match="Unregistered populace://"):
        _resolve_microcosm_dataset("populace://some/other-dataset/file.h5")


def test_nyc_enhanced_cps_pin_and_same_name_swap_rejection(
    monkeypatch, tmp_path
) -> None:
    import os
    import sys

    monkeypatch.delenv(NYC_ECPS_REVISION_ENV, raising=False)
    monkeypatch.delenv(NYC_ECPS_SHA256_ENV, raising=False)
    orig = b"nyc-ecps-v1-bytes"
    swap = b"nyc-ecps-v9-bytes"
    assert len(swap) == len(orig)
    nyc_file = tmp_path / "NYC.h5"
    nyc_file.write_bytes(orig)
    orig_sha = hashlib.sha256(orig).hexdigest()

    monkeypatch.setitem(
        HF_DATASET_PINS,
        ("policyengine/policyengine-us-data", "cities/NYC.h5"),
        PopulacePin(revision=NYC_ENHANCED_CPS_PIN.revision, sha256=orig_sha),
    )
    calls: dict[str, object] = {}

    def fake_download(*, repo_id, filename, repo_type, revision):
        calls.update(
            repo_id=repo_id,
            filename=filename,
            repo_type=repo_type,
            revision=revision,
        )
        return str(nyc_file)

    _install_fake_hf(monkeypatch, on_download=fake_download)
    assert resolve_nyc_enhanced_cps_path() == str(nyc_file)
    assert calls == {
        "repo_id": "policyengine/policyengine-us-data",
        "filename": "cities/NYC.h5",
        "repo_type": "model",
        "revision": NYC_ENHANCED_CPS_PIN.revision,
    }

    # PopulaceUsCaseLoader delegates verified hf:// paths through managed_microsimulation
    # (not USSingleYearDataset, since cities/NYC.h5 is variable-centric h5py).
    managed_calls: list[tuple[str, bool]] = []

    def fake_managed(*, dataset, allow_unmanaged):
        managed_calls.append((dataset, allow_unmanaged))
        return types.SimpleNamespace(dataset=dataset)

    monkeypatch.setitem(
        sys.modules,
        "policyengine",
        types.SimpleNamespace(us=types.SimpleNamespace(managed_microsimulation=fake_managed)),
    )
    sim, _ = PopulaceUsCaseLoader(
        dataset=NYC_ENHANCED_CPS_DATASET
    )._build_microsimulation_and_dataset(NYC_ENHANCED_CPS_DATASET)
    assert sim.dataset == str(nyc_file)
    assert managed_calls == [(str(nyc_file), True)]

    # Env overrides re-pin revision/sha256, and malformed env sha fails closed.
    swap_sha = hashlib.sha256(swap).hexdigest()
    monkeypatch.setenv(NYC_ECPS_REVISION_ENV, "custom-nyc-rev")
    monkeypatch.setenv(NYC_ECPS_SHA256_ENV, orig_sha.upper())
    assert resolve_nyc_enhanced_cps_path() == str(nyc_file)
    assert calls["revision"] == "custom-nyc-rev"

    with pytest.raises(ValueError, match="ambiguous pin"):
        _resolve_hf_dataset(NYC_ENHANCED_CPS_DATASET + "@other-rev")

    monkeypatch.setenv(NYC_ECPS_SHA256_ENV, "not-a-sha")
    with pytest.raises(ValueError, match="Invalid sha256 pin"):
        resolve_nyc_enhanced_cps_path()

    monkeypatch.delenv(NYC_ECPS_REVISION_ENV, raising=False)
    monkeypatch.delenv(NYC_ECPS_SHA256_ENV, raising=False)

    # Equal-length same-name swap with preserved mtime fails closed.
    st = nyc_file.stat()
    nyc_file.write_bytes(swap)
    os.utime(nyc_file, ns=(st.st_atime_ns, st.st_mtime_ns))
    with pytest.raises(RuntimeError, match="failed its sha256 check"):
        resolve_nyc_enhanced_cps_path()

    # Re-pinning env to swap_sha succeeds cleanly.
    monkeypatch.setenv(NYC_ECPS_SHA256_ENV, swap_sha)
    assert resolve_nyc_enhanced_cps_path() == str(nyc_file)
    monkeypatch.delenv(NYC_ECPS_SHA256_ENV, raising=False)

    # Unregistered hf:// reference also fails closed.
    with pytest.raises(ValueError, match="Unregistered hf://"):
        _resolve_hf_dataset("hf://policyengine/policyengine-us-data/cities/OTHER.h5")


def test_populace_us_honors_env_repin_overrides(monkeypatch, tmp_path) -> None:
    local, digest = _artifact_file(tmp_path, b"repinned-us-bytes")
    calls: dict[str, object] = {}

    def fake_download(*, repo_id, filename, repo_type, revision):
        calls.update(repo_id=repo_id, filename=filename, revision=revision)
        return local

    _install_fake_hf(monkeypatch, on_download=fake_download)
    monkeypatch.setenv("AXIOM_POPULACE_US_REVISION", "custom-us-rev")
    monkeypatch.setenv("AXIOM_POPULACE_US_SHA256", digest)
    assert _resolve_microcosm_dataset(POPULACE_US_DATASET) == local
    assert calls["revision"] == "custom-us-rev"


def test_direct_local_dataset_requires_matching_sha256_pin(
    monkeypatch, tmp_path
) -> None:
    import os
    import sys

    local_file = tmp_path / "custom.h5"
    orig = b"local-dataset-v1"
    swap = b"local-dataset-v9"
    assert len(swap) == len(orig)
    local_file.write_bytes(orig)
    orig_sha = hashlib.sha256(orig).hexdigest()

    fake_pe = types.SimpleNamespace(
        us=types.SimpleNamespace(
            managed_microsimulation=lambda *, dataset, allow_unmanaged: types.SimpleNamespace(
                dataset=dataset
            )
        )
    )
    monkeypatch.setitem(sys.modules, "policyengine", fake_pe)

    with pytest.raises(ValueError, match="requires an explicit dataset_sha256 pin"):
        PopulaceUsCaseLoader(dataset=str(local_file))._build_microsimulation_and_dataset(
            str(local_file)
        )

    sim, _ = PopulaceUsCaseLoader(
        dataset=str(local_file), dataset_sha256=orig_sha
    )._build_microsimulation_and_dataset(str(local_file))
    assert sim.dataset == str(local_file)

    st = local_file.stat()
    local_file.write_bytes(swap)
    os.utime(local_file, ns=(st.st_atime_ns, st.st_mtime_ns))
    with pytest.raises(RuntimeError, match="failed its sha256 check"):
        PopulaceUsCaseLoader(
            dataset=str(local_file), dataset_sha256=orig_sha
        )._build_microsimulation_and_dataset(str(local_file))


def test_loader_projects_sampled_ecps_households_to_cases() -> None:
    sims = []

    def factory(dataset):
        sim = FakeMicrosimulation(dataset)
        sims.append(sim)
        return sim

    cases = load_populace_us_cases(
        scope=GeographyScope(type="census_place", geoid="3651000"),
        period="2026-05",
        sample_size=2,
        microsimulation_factory=factory,
    )

    assert sims[0].dataset == NYC_ENHANCED_CPS_DATASET
    assert sims[0].subsample_size == 2
    assert [case.case_id for case in cases] == ["ecps-101", "ecps-202"]
    assert cases[0].metadata["population"] == "enhanced-cps"
    assert cases[0].metadata["household_weight"] == 12.5
    assert cases[0].scope == GeographyScope(type="census_place", geoid="3651000")
    assert cases[0].entities[0].facts[Concepts.HOUSEHOLD_RELATION] == (
        "HeadOfHousehold"
    )
    assert cases[0].entities[1].facts[Concepts.HOUSEHOLD_RELATION] == "Child"
    assert cases[0].entities[0].facts[Concepts.YEARLY_EARNED_INCOME] == 20_000
    assert cases[0].entities[0].facts[Concepts.BENEFITS_MEDICAID] is True


def test_household_keeps_tax_roles_independent_of_member_order() -> None:
    def factory(dataset):
        sim = FakeMicrosimulation(dataset)
        sim.person_data.update(
            household_id=[101, 101, 101],
            tax_unit_id=[1001, 1001, 1001],
            age=[8, 35, 36],
            is_tax_unit_head=[False, True, False],
            is_tax_unit_spouse=[False, False, True],
            is_tax_unit_dependent=[True, False, False],
        )
        return sim

    [case] = load_populace_us_cases(period="2026", microsimulation_factory=factory)
    assert [p.fact(Concepts.TAX_UNIT_RELATION) for p in case.entities] == [
        "Child",
        "HeadOfHousehold",
        "Spouse",
    ]
    assert [p.fact(Concepts.HOUSEHOLD_RELATION) for p in case.entities] == [
        "HeadOfHousehold",
        "Other",
        "Other",
    ]


def test_missing_tax_roles_leave_household_relation_available_as_fallback() -> None:
    def factory(dataset):
        sim = FakeMicrosimulation(dataset)
        for role in ("head", "spouse", "dependent"):
            del sim.person_data[f"is_tax_unit_{role}"]
        return sim

    cases = load_populace_us_cases(period="2026", microsimulation_factory=factory)
    head = cases[0].entities[0]
    assert Concepts.TAX_UNIT_RELATION not in head.facts
    assert head.fact(Concepts.HOUSEHOLD_RELATION) == "HeadOfHousehold"


def _synthetic_population(**columns):
    import pandas as pd

    class SyntheticSimulation(FakeMicrosimulation):
        def calculate(self, variable, period, map_to=None):
            if variable == "person_id" and map_to is None:
                return self.person_data[variable]
            return super().calculate(variable, period, map_to)

    people = pd.DataFrame({"person_id": [1, 2, 3], **columns})
    return SyntheticSimulation(types.SimpleNamespace(person=people, time_period=2024))


@pytest.mark.parametrize("membership", [True, False])
def test_roleless_population_keeps_household_fallback(membership) -> None:
    """A custom population may supply neither constructor roles nor tax units."""
    sim = _synthetic_population()
    for role in ("head", "spouse", "dependent"):
        del sim.person_data[f"is_tax_unit_{role}"]
    if membership:
        sim.dataset.person["person_tax_unit_id"] = sim.person_data["tax_unit_id"]
    else:
        del sim.person_data["tax_unit_id"]

    cases = load_populace_us_cases(
        dataset="synthetic", period="2026", microsimulation_factory=lambda _: sim
    )
    assert [case.case_id for case in cases] == ["ecps-101", "ecps-202"]
    members = [p for case in cases for p in case.entities]
    assert [p.fact(Concepts.HOUSEHOLD_RELATION) for p in members] == [
        "HeadOfHousehold",
        "Child",
        "HeadOfHousehold",
    ]
    assert all(Concepts.TAX_UNIT_RELATION not in p.facts for p in members)
    assert [p.fact(Concepts.TAX_UNIT_ID) for p in members] == (
        [1001, 1001, 2002] if membership else [101, 101, 202]
    )


def test_population_distinguishes_general_and_permanent_disability() -> None:
    sim = _synthetic_population(is_permanently_and_totally_disabled=[False, True, False])
    sim.person_data["is_disabled"] = [True, True, False]
    cases = load_populace_us_cases(
        dataset="synthetic", period="2026", microsimulation_factory=lambda _: sim
    )
    first, second = cases[0].entities
    assert first.fact(Concepts.DISABLED) is True
    assert second.fact(Concepts.DISABLED) is True
    assert first.fact(Concepts.PERMANENTLY_AND_TOTALLY_DISABLED) is False
    assert second.fact(Concepts.PERMANENTLY_AND_TOTALLY_DISABLED) is True


@pytest.mark.parametrize(
    "flags", [(True, True, False), (False, False, False), (None, False, True)]
)
def test_inconsistent_tax_unit_roles_are_rejected(flags) -> None:
    sim = FakeMicrosimulation("synthetic")
    for role, flag in zip(("head", "spouse", "dependent"), flags, strict=True):
        sim.person_data[f"is_tax_unit_{role}"][0] = flag

    with pytest.raises(RuntimeError, match="inconsistent tax-unit roles"):
        load_populace_us_cases(period="2026", microsimulation_factory=lambda _: sim)


@pytest.mark.parametrize("membership", [[None, None, None], [1001, None, 2002]])
def test_simulated_roles_require_complete_membership(membership):
    sim = _synthetic_population()
    cases = load_populace_us_cases(dataset="synthetic", microsimulation_factory=lambda _: sim)
    assert [p.fact(Concepts.TAX_UNIT_RELATION) for p in cases[0].entities] == [
        "HeadOfHousehold",
        "Child",
    ]
    sim.person_data["tax_unit_id"] = membership
    with pytest.raises(RuntimeError, match="incomplete tax_unit_id membership"):
        load_populace_us_cases(dataset="synthetic", microsimulation_factory=lambda _: sim)


@settings(max_examples=20, deadline=None, derandomize=True)
@given(household_id=st.integers(min_value=203, max_value=1_000_000))
def test_roleless_population_groups_by_household_without_tax_units(household_id):
    sim = _synthetic_population()
    sim.household_data["household_id"][0] = household_id
    sim.person_data["household_id"][:2] = [household_id, household_id]
    del sim.person_data["tax_unit_id"]
    for role in ("head", "spouse", "dependent"):
        del sim.person_data[f"is_tax_unit_{role}"]
    cases = load_populace_us_cases(
        dataset="synthetic",
        period="2026",
        case_unit="tax_unit",
        microsimulation_factory=lambda _: sim,
    )
    assert [(case.metadata["tax_unit_id"], len(case.entities)) for case in cases] == [
        (household_id, 2),
        (202, 1),
    ]


def test_loader_can_project_sampled_ecps_tax_units_to_cases() -> None:
    cases = load_populace_us_cases(
        period="2026",
        sample_size=2,
        case_unit="tax_unit",
        microsimulation_factory=lambda dataset: FakeMicrosimulation(dataset),
    )

    assert [case.case_id for case in cases] == [
        "ecps-tax-unit-1001",
        "ecps-tax-unit-2002",
    ]
    assert cases[0].metadata["case_unit"] == "tax_unit"
    assert cases[0].metadata["household_id"] == 101
    assert cases[0].entities[0].facts[Concepts.HOUSEHOLD_RELATION] == (
        "HeadOfHousehold"
    )
    assert cases[0].entities[1].facts[Concepts.HOUSEHOLD_RELATION] == "Child"
    assert cases[1].entities[0].facts[Concepts.HOUSEHOLD_RELATION] == (
        "HeadOfHousehold"
    )


DIV = Concepts.DIVIDEND_INCOME
QDIV = Concepts.QUALIFIED_DIVIDEND_INCOME
CGD = Concepts.NON_SCHEDULE_D_CAPITAL_GAIN_DISTRIBUTIONS
STCG = Concepts.SHORT_TERM_CAPITAL_GAINS
LTCG = Concepts.LONG_TERM_CAPITAL_GAINS


def _load(case_unit, *, drop=(), **person_overrides):
    """Cases plus the fake simulation that produced them.

    The fake has persons 1 and 2 (a head and a child) in tax unit 1001 and
    person 3 alone in tax unit 2002, one household each.
    """
    sims = []

    def factory(dataset):
        sims.append(
            FakeMicrosimulation(dataset, person_overrides=person_overrides, drop=drop)
        )
        return sims[-1]

    cases = load_populace_us_cases(
        period="2026",
        case_unit=case_unit,
        microsimulation_factory=factory,
    )
    return cases, sims[-1]


def _facts(cases):
    return {
        entity.entity_id: entity.facts for case in cases for entity in case.entities
    }


@pytest.mark.parametrize("case_unit", ["household", "tax_unit"])
def test_loader_reads_form_1040_lines_3b_and_3a_from_the_dividend_split(
    case_unit,
) -> None:
    cases, sim = _load(
        case_unit,
        qualified_dividend_income=[3_000, 0, 250],
        non_qualified_dividend_income=[2_000, 0, 0],
        # The artifact's stored legacy column: never line 3b.
        dividend_income=[777, 777, 777],
    )
    facts = _facts(cases)

    # Line 3b is qualified + non-qualified; line 3a is the qualified part.
    assert facts["person-1"][DIV] == 5_000
    assert facts["person-1"][QDIV] == 3_000
    assert DIV not in facts["person-2"] and QDIV not in facts["person-2"]
    assert facts["person-3"][DIV] == 250
    assert facts["person-3"][QDIV] == 250
    assert "dividend_income" not in sim.calls
    assert "ordinary_dividend_income" not in sim.calls


@pytest.mark.parametrize("case_unit", ["household", "tax_unit"])
def test_loader_carries_line_7a_on_both_case_units(case_unit) -> None:
    cases, _ = _load(case_unit, non_sch_d_capital_gains=[2_000, 0, 500])
    facts = _facts(cases)

    assert facts["person-1"][CGD] == 2_000
    assert CGD not in facts["person-2"]
    assert facts["person-3"][CGD] == 500
    assert all(
        "capital_gain_distributions_folded_into_schedule_d" not in case.metadata
        for case in cases
    )


def test_loader_moves_line_7a_onto_schedule_d_when_the_return_files_one() -> None:
    cases, _ = _load(
        "tax_unit",
        non_sch_d_capital_gains=[2_000, 300, 500],
        # In tax unit 1001 the head's return has a long-term gain and the
        # child's own return a short-term loss, so Exception 1 fails for
        # each; tax unit 2002 has no Schedule D amount.
        short_term_capital_gains=[0, -400, 0],
        long_term_capital_gains=[5_000, 0, 0],
    )
    facts = _facts(cases)
    by_id = {case.case_id: case for case in cases}

    assert CGD not in facts["person-1"] and CGD not in facts["person-2"]
    assert facts["person-1"][LTCG] == 7_000
    assert facts["person-2"][LTCG] == 300
    assert facts["person-2"][STCG] == -400
    assert (
        by_id["ecps-tax-unit-1001"].metadata[
            "capital_gain_distributions_folded_into_schedule_d"
        ]
        == 2
    )
    assert facts["person-3"][CGD] == 500
    assert LTCG not in facts["person-3"]
    assert (
        "capital_gain_distributions_folded_into_schedule_d"
        not in by_id["ecps-tax-unit-2002"].metadata
    )

    # A person has the same facts on a household Case: the fold follows the
    # return, not the Case unit.
    household_cases, _ = _load(
        "household",
        non_sch_d_capital_gains=[2_000, 300, 500],
        short_term_capital_gains=[0, -400, 0],
        long_term_capital_gains=[5_000, 0, 0],
    )
    household_facts = _facts(household_cases)
    for person_id in ("person-1", "person-2", "person-3"):
        for concept in (CGD, STCG, LTCG):
            assert household_facts[person_id].get(concept) == facts[person_id].get(
                concept
            )
    assert [
        case.metadata.get("capital_gain_distributions_folded_into_schedule_d")
        for case in household_cases
    ] == [2, None]


def test_loader_keeps_the_filers_line_7a_when_only_a_dependent_files_schedule_d() -> (
    None
):
    cases, _ = _load(
        "tax_unit",
        non_sch_d_capital_gains=[2_000, 300, 0],
        short_term_capital_gains=[0, -400, 0],
    )
    facts = _facts(cases)
    by_id = {case.case_id: case for case in cases}

    # Schedule D is per return: the child's loss is on the child's return.
    assert facts["person-1"][CGD] == 2_000
    assert LTCG not in facts["person-1"]
    assert CGD not in facts["person-2"]
    assert facts["person-2"][LTCG] == 300
    assert (
        by_id["ecps-tax-unit-1001"].metadata[
            "capital_gain_distributions_folded_into_schedule_d"
        ]
        == 1
    )


@pytest.mark.parametrize("case_unit", ["tax_unit", "household"])
@pytest.mark.parametrize(
    "missing",
    [
        "qualified_dividend_income",
        "non_qualified_dividend_income",
        "non_sch_d_capital_gains",
    ],
)
def test_loader_fails_closed_when_an_investment_variable_is_missing(
    missing, case_unit
) -> None:
    # The shared table loads zeros for a variable PolicyEngine cannot
    # calculate; that silently zeroed a concept for the whole population.
    with pytest.raises(RuntimeError, match=missing):
        _load(case_unit, drop=(missing,))


@pytest.mark.parametrize("case_unit", ["tax_unit", "household"])
@pytest.mark.parametrize(
    "missing",
    [
        "qualified_dividend_income",
        "non_qualified_dividend_income",
        "non_sch_d_capital_gains",
        "tax_exempt_interest_income",
    ],
)
def test_loader_stops_when_the_dataset_stores_no_column(missing, case_unit) -> None:
    # PolicyEngine defines the variable, so it returns zeros for a column the
    # dataset lacks; only the simulation's stored inputs show the gap.
    def factory(dataset):
        sim = FakeMicrosimulation(dataset, person_overrides={missing: [0, 0, 0]})
        sim.input_variables = [name for name in sim.person_data if name != missing]
        return sim

    with pytest.raises(RuntimeError, match=f"no column for '{missing}'"):
        load_populace_us_cases(
            period="2026", case_unit=case_unit, microsimulation_factory=factory
        )


def test_loader_dividend_sources_are_policyengine_inputs() -> None:
    policyengine_us = pytest.importorskip("policyengine_us")
    variables = policyengine_us.system.system.variables
    from axiom_oracles.populations.populace_us import (
        _STRICT_PERSON_NON_WAGE_VARIABLES,
        POPULACE_DIVIDEND_VARIABLES,
    )

    for name in (
        *POPULACE_DIVIDEND_VARIABLES,
        *_STRICT_PERSON_NON_WAGE_VARIABLES.values(),
    ):
        variable = variables[name]
        assert variable.entity.key == "person"
        assert not variable.formulas and not getattr(variable, "adds", None)
    # PolicyEngine-US defines line 3b as exactly this sum.
    assert list(variables["ordinary_dividend_income"].adds) == list(
        POPULACE_DIVIDEND_VARIABLES
    )
    assert list(variables["dividend_income"].adds) == ["ordinary_dividend_income"]


# Zero is drawn often: whether a return has any Schedule D amount, or any
# distributions, is what the fold turns on.
AMOUNTS = st.lists(st.just(0) | st.integers(0, 90_000), min_size=3, max_size=3)
SIGNED = st.lists(st.just(0) | st.integers(-40_000, 90_000), min_size=3, max_size=3)


@settings(max_examples=150, deadline=None, derandomize=True)
@given(
    qualified=AMOUNTS,
    non_qualified=AMOUNTS,
    distributions=AMOUNTS,
    short_term=SIGNED,
    long_term=SIGNED,
)
def test_property_loader_emits_coherent_form_1040_facts(
    qualified, non_qualified, distributions, short_term, long_term
) -> None:
    overrides = {
        "qualified_dividend_income": qualified,
        "non_qualified_dividend_income": non_qualified,
        "non_sch_d_capital_gains": distributions,
        "short_term_capital_gains": short_term,
        "long_term_capital_gains": long_term,
    }
    tax_cases, _ = _load("tax_unit", **overrides)
    household_cases, _ = _load("household", **overrides)

    for cases in (tax_cases, household_cases):
        for index, facts in enumerate(_facts(cases).values()):
            # Line 3b = qualified + non-qualified, line 3a = qualified; for
            # the non-negative amounts drawn here, 3b >= 3a >= 0.
            assert facts.get(DIV, 0) == qualified[index] + non_qualified[index]
            assert facts.get(QDIV, 0) == qualified[index]
            assert 0 <= facts.get(QDIV, 0) <= facts.get(DIV, 0)
    # A person carries the same income facts on either Case unit.
    for person_id, facts in _facts(tax_cases).items():
        household = _facts(household_cases)[person_id]
        for concept in (DIV, QDIV, CGD, STCG, LTCG):
            assert household.get(concept) == facts.get(concept)

    # Returns: person 1 (head of tax unit 1001), person 2 (that head's
    # dependent child, on the child's own return), person 3 (head of tax
    # unit 2002).
    facts_by_person = _facts(tax_cases)
    for index, person_id in enumerate(("person-1", "person-2", "person-3")):
        row = facts_by_person[person_id]
        files_schedule_d = bool(short_term[index] or long_term[index])
        # Never both paths on one return.
        assert not (files_schedule_d and CGD in row)
        # The fold conserves long-term gain plus line 7a.
        assert row.get(LTCG, 0) + row.get(CGD, 0) == (
            long_term[index] + distributions[index]
        )
        if not files_schedule_d:
            assert row.get(CGD, 0) == distributions[index]


def test_loader_skips_geographically_unresolvable_records() -> None:
    loader = PopulaceUsCaseLoader(
        dataset="memory://fake",
        microsimulation_factory=lambda dataset: FakeMicrosimulation(
            dataset,
            place_fips=[b"", b"51000"],
        ),
    )

    cases = loader.load_cases(
        scope=GeographyScope(type="census_place", geoid="3651000"),
        period="2026",
    )

    assert [case.case_id for case in cases] == ["ecps-202"]


@pytest.mark.parametrize("case_unit", ["tax_unit", "household"])
def test_cases_carry_tax_exempt_interest_for_nonzero_persons(case_unit) -> None:
    """Both Case units carry the fact: tax-unit Cases feed the tax engines,
    household Cases the benefit lanes, whose Axiom inputs read it wherever the
    program's income definition counts it (axiom-oracles#567)."""
    cases = load_populace_us_cases(
        period="2026",
        case_unit=case_unit,
        microsimulation_factory=lambda dataset: FakeMicrosimulation(dataset),
    )

    head, child = cases[0].entities
    (other_head,) = cases[1].entities
    assert head.facts[Concepts.TAX_EXEMPT_INTEREST_INCOME] == 2_500
    assert other_head.facts[Concepts.TAX_EXEMPT_INTEREST_INCOME] == 700
    # Zeros are dropped, exactly like the shared non-wage table.
    assert Concepts.TAX_EXEMPT_INTEREST_INCOME not in child.facts


@pytest.mark.parametrize("case_unit", ["tax_unit", "household"])
def test_tax_exempt_interest_keeps_the_sign_it_is_given(case_unit) -> None:
    """The loader preserves signs for the projections. The #690 A/B runs
    reported 13,354 nonzero values and none negative on 2026-10-10. This
    fake-population test does not repeat that historical audit."""

    def factory(dataset):
        sim = FakeMicrosimulation(dataset)
        sim.person_data["tax_exempt_interest_income"] = [-40.0, 0.0, 700.0]
        return sim

    cases = load_populace_us_cases(
        period="2026",
        case_unit=case_unit,
        microsimulation_factory=factory,
    )

    assert cases[0].entities[0].facts[Concepts.TAX_EXEMPT_INTEREST_INCOME] == -40


def test_household_and_tax_unit_cases_carry_the_same_person_amounts() -> None:
    """The two Case units regroup one person table; each person keeps the
    same tax-exempt interest in either unit."""

    def amounts(case_unit):
        cases = load_populace_us_cases(
            period="2026",
            case_unit=case_unit,
            microsimulation_factory=lambda dataset: FakeMicrosimulation(dataset),
        )
        return sorted(
            entity.fact(Concepts.TAX_EXEMPT_INTEREST_INCOME, 0)
            for case in cases
            for entity in case.entities
        )

    assert amounts("household") == amounts("tax_unit") == [0, 700, 2_500]


@pytest.mark.parametrize("case_unit", ["tax_unit", "household"])
def test_loader_fails_closed_when_tax_exempt_interest_is_missing(case_unit) -> None:
    """A renamed or missing PolicyEngine variable must stop the load, not
    load every person's tax-exempt interest as zero: on household Cases a
    silent zero would hide income from PolicyEngine and Axiom alike."""

    def factory(dataset):
        sim = FakeMicrosimulation(dataset)
        del sim.person_data["tax_exempt_interest_income"]
        return sim

    with pytest.raises(RuntimeError, match="'tax_exempt_interest_income'"):
        load_populace_us_cases(
            period="2026",
            case_unit=case_unit,
            microsimulation_factory=factory,
        )


def test_tax_exempt_interest_reads_the_policyengine_us_person_input() -> None:
    """The loader asks for exactly ``tax_exempt_interest_income``, which the
    installed policyengine-us defines as a Person, yearly, stored float input
    (no formula, so no aggregate alias can double-count it)."""
    assert _STRICT_PERSON_NON_WAGE_VARIABLES == {
        Concepts.TAX_EXEMPT_INTEREST_INCOME: "tax_exempt_interest_income",
        Concepts.NON_SCHEDULE_D_CAPITAL_GAIN_DISTRIBUTIONS: "non_sch_d_capital_gains",
    }
    assert Concepts.TAX_EXEMPT_INTEREST_INCOME not in _PERSON_NON_WAGE_VARIABLES

    policyengine_us = pytest.importorskip("policyengine_us")
    variable = policyengine_us.CountryTaxBenefitSystem().variables[
        "tax_exempt_interest_income"
    ]
    assert variable.entity.key == "person"
    assert variable.definition_period == "year"
    assert variable.value_type is float
    assert not variable.formulas
    assert not getattr(variable, "adds", None)


def test_tax_unit_cases_carry_signed_farm_rent_for_nonzero_persons() -> None:
    """Schedule E line 40 is net income or (loss): the loader keeps the sign
    and drops zeros, like every other non-wage source."""
    cases = load_populace_us_cases(
        period="2026",
        case_unit="tax_unit",
        microsimulation_factory=lambda dataset: FakeMicrosimulation(dataset),
    )

    head, child = cases[0].entities
    (other_head,) = cases[1].entities
    assert head.facts[Concepts.FARM_RENT_INCOME] == -1_200
    assert other_head.facts[Concepts.FARM_RENT_INCOME] == 3_400
    assert Concepts.FARM_RENT_INCOME not in child.facts


def test_household_cases_never_carry_or_load_farm_rent() -> None:
    """PolicyEngine counts farm rent in benefit income (AGI-based Medicaid
    MAGI; TX, IL and SC TANF unearned income) that the Axiom benefit
    encodings do not read yet, so household Cases must neither attach it
    nor calculate it."""
    sims = []

    def factory(dataset):
        sim = FakeMicrosimulation(dataset)
        sims.append(sim)
        return sim

    cases = load_populace_us_cases(
        period="2026",
        case_unit="household",
        microsimulation_factory=factory,
    )

    assert cases
    assert all(
        Concepts.FARM_RENT_INCOME not in entity.facts
        for case in cases
        for entity in case.entities
    )
    assert "farm_rent_income" not in sims[0].calls


def test_tax_unit_loader_fails_closed_when_farm_rent_is_missing() -> None:
    """PolicyEngine cannot calculate it: a renamed or removed variable."""
    with pytest.raises(RuntimeError, match="could not calculate 'farm_rent_income'"):
        _load("tax_unit", drop=("farm_rent_income",))


def test_only_the_tax_unit_loader_needs_a_stored_farm_rent_column() -> None:
    """PolicyEngine defines ``farm_rent_income`` as an input, so it returns
    zeros for a dataset that does not store it. The tax-unit loader stops; the
    household loader, which never reads it, loads."""

    def factory(dataset):
        sim = FakeMicrosimulation(
            dataset, person_overrides={"farm_rent_income": [0, 0, 0]}
        )
        sim.input_variables.remove("farm_rent_income")
        return sim

    def load(case_unit):
        return load_populace_us_cases(
            period="2026", case_unit=case_unit, microsimulation_factory=factory
        )

    with pytest.raises(RuntimeError, match="no column for 'farm_rent_income'"):
        load("tax_unit")
    assert load("household")


@pytest.mark.parametrize("amount", [float("nan"), float("inf")])
def test_a_stored_farm_rent_that_is_not_finite_stops_the_projection(amount) -> None:
    """The loader keeps the amount, so the projections see it and refuse it."""
    cases, _ = _load("tax_unit", farm_rent_income=[0, amount, 0])
    with pytest.raises(ValueError, match="farm_rent_income must be finite"):
        taxsim_input_for_case(cases[0], taxsimid=1)


def test_farm_rent_reads_the_policyengine_us_person_input() -> None:
    """The loader asks for exactly ``farm_rent_income``, a Person, yearly,
    stored float input in the installed policyengine-us (no formula and no
    adds, so nothing else is folded into it), and the household table never
    names it."""
    assert _TAX_UNIT_PERSON_NON_WAGE_VARIABLES == {
        Concepts.FARM_RENT_INCOME: "farm_rent_income",
    }
    assert Concepts.FARM_RENT_INCOME not in {
        **_PERSON_NON_WAGE_VARIABLES,
        **_STRICT_PERSON_NON_WAGE_VARIABLES,
    }

    policyengine_us = pytest.importorskip("policyengine_us")
    variable = policyengine_us.CountryTaxBenefitSystem().variables[
        "farm_rent_income"
    ]
    assert variable.entity.key == "person"
    assert variable.definition_period == "year"
    assert variable.value_type is float
    assert not variable.formulas
    assert not getattr(variable, "adds", None)


def test_scope_from_geography_combines_state_and_county_components() -> None:
    assert _scope_from_geography(29, 135, "") == GeographyScope(
        type="census_county",
        geoid="29135",
    )
    assert _scope_from_geography(36, 36061, "") == GeographyScope(
        type="census_county",
        geoid="36061",
    )
    assert _scope_from_geography(21, 0, "") == GeographyScope(
        type="census_state",
        geoid="21",
    )
    assert _scope_from_geography(float("nan"), 0, "") is None


def test_clean_number_treats_unknown_as_missing() -> None:
    assert _clean_number("UNKNOWN") == 0


def test_deprecated_enhanced_cps_aliases_resolve_to_the_microcosm_loader() -> None:
    # The module was renamed enhanced_cps -> populace_us (axiom-oracles#74).
    # External callers may still use the old module path and names; they must
    # resolve to the SAME objects and emit a DeprecationWarning, so encode (and
    # any other consumer) migrates independently without behaviour change.
    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        with pytest.raises(DeprecationWarning):
            import importlib

            importlib.import_module("axiom_oracles.populations.enhanced_cps")

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        import importlib

        legacy = importlib.import_module("axiom_oracles.populations.enhanced_cps")

    assert legacy.load_enhanced_cps_cases is load_populace_us_cases
    assert legacy.EnhancedCpsCaseLoader is PopulaceUsCaseLoader
    # The package __init__ re-exports both the new and the aliased names.
    from axiom_oracles import populations

    assert populations.load_enhanced_cps_cases is load_populace_us_cases
    assert populations.load_populace_us_cases is load_populace_us_cases


class FakeSeries:
    def __init__(self, values):
        self.values = values


class FakeMicrosimulation:
    def __init__(self, dataset, *, place_fips=None, person_overrides=None, drop=()):
        self.dataset = dataset
        self.subsample_size = None
        self.calls = []
        self.household_data = {
            "household_id": [101, 202],
            "household_weight": [12.5, 34.0],
            "state_fips": [36, 36],
            "county_fips": ["36061", "36047"],
            "place_fips": place_fips or [b"51000", b"51000"],
        }
        self.person_data = {
            "household_id": [101, 101, 202],
            "person_id": [1, 2, 3],
            "tax_unit_id": [1001, 1001, 2002],
            "is_tax_unit_head": [True, False, True],
            "is_tax_unit_spouse": [False, False, False],
            "is_tax_unit_dependent": [False, True, False],
            "age": [30, 5, 67],
            "employment_income": [20_000, 0, 10_000],
            "is_pregnant": [False, False, False],
            "is_disabled": [False, False, True],
            "is_blind": [False, False, False],
            "is_veteran": [False, False, True],
            "has_medicaid_health_coverage_at_interview": [True, False, False],
            # The loader reads these fail closed (POPULACE_DIVIDEND_VARIABLES
            # and the strict table), so the fake must carry them.
            "qualified_dividend_income": [0, 0, 0],
            "non_qualified_dividend_income": [0, 0, 0],
            "non_sch_d_capital_gains": [0, 0, 0],
            "tax_exempt_interest_income": [2_500.0, 0.0, 700.0],
            # Signed, as the pinned artifact carries it (320 of its 1,065
            # nonzero rows are losses).
            "farm_rent_income": [-1_200.0, 0.0, 3_400.0],
        }
        self.person_data.update(person_overrides or {})
        # The person columns PolicyEngine read from the dataset. ``drop`` takes
        # a variable from PolicyEngine, not from the dataset.
        self.input_variables = list(self.person_data)
        for variable in drop:
            del self.person_data[variable]

    def subsample(self, sample_size):
        self.subsample_size = sample_size

    def calculate(self, variable, period, map_to=None):
        del period
        self.calls.append(variable)
        data = self.person_data if map_to == "person" else self.household_data
        if variable not in data:
            raise ValueError(variable)
        return FakeSeries(data[variable])


class _InputsCaptured(Exception):
    """Stop the real CLI after runner construction, before engine execution."""


def _capture_cli_population(
    monkeypatch, arguments, *, build_runners=False, allow_empty_surface=False
):
    cli_module = importlib.import_module("axiom_oracles.cli")
    original_loader = cli_module.load_populace_us_cases
    original_build_runner = cli_module._build_runner
    captured = {"runners": {}}

    def fake_source_loader(**kwargs):
        captured["loader_kwargs"] = kwargs.copy()
        if selector := kwargs.get("case_unit_selector"):

            def capture_case_unit(locales):
                case_unit = selector(locales)
                captured["loader_kwargs"]["case_unit"] = case_unit
                return case_unit

            kwargs["case_unit_selector"] = capture_case_unit
        cases = original_loader(
            **kwargs, microsimulation_factory=FakeMicrosimulation
        )
        captured["cases"] = cases
        return cases

    def capture_runner(engine, *args, **kwargs):
        captured["concepts"] = args[3]
        if "cases" not in captured:
            # Built while the population loads, to ask the Axiom program about
            # outputs nobody named. This stand-in has no program to ask, so
            # every output stays.
            assert engine == "axiom"
            return types.SimpleNamespace()
        if build_runners:
            captured["runners"][engine] = original_build_runner(
                engine, *args, **kwargs
            )
            if len(captured["runners"]) < 2:
                return captured["runners"][engine]
        raise _InputsCaptured

    monkeypatch.setattr(cli_module, "load_populace_us_cases", fake_source_loader)
    monkeypatch.setattr(cli_module, "_build_runner", capture_runner)
    # These New York fixtures reach the itemization guard after the CLI
    # resolves grain and concepts, but before it can construct a runner.
    check_scope = Mock(wraps=cli_module._require_itemization_scope)
    monkeypatch.setattr(cli_module, "_require_itemization_scope", check_scope)
    # The CLI is stopped before any engine runs, so the host's TAXSIM binary
    # is never consulted. Skip the law-year check: the pinned Linux build
    # refuses the default 2026 period, and CI is Linux.
    monkeypatch.setattr(cli_module, "_require_taxsim_law_year", lambda period, profile=None: None)
    monkeypatch.setattr(
        cli_module, "_echo_resolved_axiom_composition", lambda *args: None
    )
    result = CliRunner().invoke(cli_module.cli, ["compare", *arguments])
    if check_scope.called:
        cases, concepts = check_scope.call_args.args
        if cli_module._needs_axiom_tax_itemization_choice(concepts):
            assert not build_runners
            assert result.exit_code == 1
            assert f"{len(cases)} of {len(cases)} cases lack Colorado scope" in result.output
            captured["concepts"] = concepts
            return captured
    if allow_empty_surface and "No comparable concepts found" in result.output:
        captured["concepts"] = ()
        return captured
    assert isinstance(result.exception, _InputsCaptured), (
        result.output, result.exception
    )
    return captured


TAX_SURFACE_SELECTIONS = (
    (),
    ("--category", "tax"),
    ("--concept", Concepts.FEDERAL_INCOME_TAX),
    ("--suite", "nyc-synthetic"),
    ("--category", "tax", "--category", "food"),
)


@pytest.mark.parametrize("selection", TAX_SURFACE_SELECTIONS)
def test_cli_tax_surface_carries_interest_to_both_real_runner_inputs(
    monkeypatch, selection
):
    """A tax-only mapped surface always loads tax units, even with no filters.

    ECPS's --suite is a label; synthetic suite construction stays separate.
    These assertions inspect real runner inputs, without executing liabilities.
    """
    from axiom_oracles.adapters.policyengine import PolicyEngineRunner
    from axiom_oracles.adapters.taxcalc import TaxCalcPackageRunner

    captured = _capture_cli_population(
        monkeypatch, ["taxcalc", "policyengine", *selection], build_runners=True
    )
    taxcalc = captured["runners"]["taxcalc"]
    policyengine = captured["runners"]["policyengine"]
    assert type(taxcalc) is TaxCalcPackageRunner
    assert type(policyengine) is PolicyEngineRunner
    case = captured["cases"][0]
    head = case.entities[0]
    pe_inputs = policyengine._build_situation_from_case(case)["people"]
    assert pe_inputs[head.entity_id]["tax_exempt_interest_income"] == {2026: 2_500}
    assert taxcalc._input_rows([case])[0]["e00400"] == 2_500
    assert captured["concepts"] == (Concepts.FEDERAL_INCOME_TAX,)
    assert captured["loader_kwargs"]["case_unit"] == "tax_unit"
    assert case.case_id == "ecps-tax-unit-1001"


@settings(max_examples=25, deadline=None, derandomize=True)
@given(
    selection=st.sampled_from(TAX_SURFACE_SELECTIONS),
    reversed_pair=st.booleans(),
)
def test_property_cli_tax_grain_is_independent_of_surface_selection(
    selection, reversed_pair
):
    # Use a fresh patch context per generated command, without fixture reuse.
    pair = ["policyengine", "taxcalc"] if reversed_pair else ["taxcalc", "policyengine"]
    with pytest.MonkeyPatch.context() as patches:
        captured = _capture_cli_population(patches, [*pair, *selection])
    assert captured["concepts"] == (Concepts.FEDERAL_INCOME_TAX,)
    assert captured["loader_kwargs"]["case_unit"] == "tax_unit"
    assert captured["cases"][0].entities[0].fact(
        Concepts.TAX_EXEMPT_INTEREST_INCOME
    ) == 2_500


@pytest.mark.parametrize(
    "selection",
    [
        (),
        ("--category", "food"),
        ("--category", "tax", "--category", "food"),
        ("--concept", Concepts.SNAP_BENEFIT),
        ("--concept", Concepts.FEDERAL_INCOME_TAX, "--concept", Concepts.SNAP_BENEFIT),
        ("--suite", "nyc-synthetic", "--category", "food"),
    ],
)
def test_cli_benefit_and_mixed_surfaces_preserve_household_cases(
    monkeypatch, selection
):
    """Household construction keeps the same ids, facts, people and metadata,
    and household Cases carry tax-exempt interest like tax-unit Cases do
    (axiom-oracles#567)."""
    captured = _capture_cli_population(
        monkeypatch, ["axiom", "policyengine", *selection]
    )
    assert captured["loader_kwargs"]["case_unit"] == "household"
    # Load again with the grain the selector chose. The selector itself would
    # ask the Axiom program again, after this helper has stopped the CLI.
    del captured["loader_kwargs"]["case_unit_selector"]
    before = load_populace_us_cases(
        **captured["loader_kwargs"], microsimulation_factory=FakeMicrosimulation
    )
    assert captured["cases"] == before
    assert [case.case_id for case in before] == ["ecps-101", "ecps-202"]
    assert [
        [person.fact(Concepts.TAX_EXEMPT_INTEREST_INCOME, 0) for person in case.entities]
        for case in before
    ] == [[2_500, 0], [700]]


CA_TAX = (
    "us-ca:policies/income_tax/pilot_liability_pipeline"
    "#ca_pit_pilot_income_tax_liability"
)


@pytest.mark.parametrize(
    "selection",
    [
        ("--category", "tax"),
        ("--concept", Concepts.FEDERAL_INCOME_TAX, "--concept", CA_TAX),
        ("--concept", CA_TAX, "--locale", "US-CA"),
    ],
)
def test_cli_state_tax_selections_preserve_interest_in_real_inputs(
    monkeypatch, selection
):
    from axiom_oracles.adapters.axiom.tax_projection import (
        attach_axiom_tax_inputs_to_case,
    )
    from axiom_oracles.adapters.policyengine import PolicyEngineRunner

    captured = _capture_cli_population(
        monkeypatch, ["axiom", "policyengine", *selection]
    )
    case = captured["cases"][0]
    assert captured["loader_kwargs"]["case_unit"] == "tax_unit"
    assert case.entities[0].fact(Concepts.TAX_EXEMPT_INTEREST_INCOME) == 2_500
    pe_inputs = PolicyEngineRunner()._build_situation_from_case(case)["people"]
    assert pe_inputs[case.entities[0].entity_id]["tax_exempt_interest_income"] == {
        2026: 2_500
    }
    records = attach_axiom_tax_inputs_to_case(case).metadata["axiom_input_records"]
    for name in (
        "us:statutes/26/86#input.tax_exempt_interest_received_or_accrued",
        "us:tax/federal-income-tax#input.eitc_relevant_investment_income",
    ):
        assert [
            record["value"]
            for record in records
            if record["name"] == name and record["entity"] == "TaxUnit"
        ] == [2_500]
    if selection[0] == "--category":
        assert CA_TAX not in captured["concepts"]
        assert any(concept.startswith("us-ny:") for concept in captured["concepts"])
    elif "--locale" in selection:
        assert captured["concepts"] == (CA_TAX,)
    else:
        assert captured["concepts"] == (Concepts.FEDERAL_INCOME_TAX,)


@st.composite
def real_mapping_selections(draw):
    from axiom_oracles.comparison.mappings import load_program_mappings

    mappings = [
        mapping
        for mapping in load_program_mappings()
        if mapping.target_for_engine("policyengine")
    ]
    pair = draw(
        st.sampled_from(
            [
                ("axiom", "policyengine"),
                ("taxcalc", "policyengine"),
                ("policyengine", "taxsim"),
                ("axiom", "taxsim"),
            ]
        )
    )
    if draw(st.booleans()):
        pair = pair[::-1]
    # Draw actual mapping rows, including outputs unsupported by the pair.
    rows = draw(
        st.lists(
            st.sampled_from(mappings),
            min_size=1,
            max_size=4,
            unique_by=lambda m: m.concept_id,
        )
    )
    mode = draw(st.sampled_from(["default", "category", "concepts", "suite"]))
    arguments = list(pair)
    concepts = set()
    categories = set()
    if mode == "concepts":
        concepts = {row.concept_id for row in rows}
        for concept in sorted(concepts):
            arguments.extend(["--concept", concept])
    elif mode == "category":
        categories = {row.category for row in rows}
        for category in sorted(categories):
            arguments.extend(["--category", category])
    if mode == "suite" or draw(st.booleans()):
        arguments.extend(["--suite", "nyc-synthetic"])
    locales = draw(
        st.sampled_from(
            [(), ("US-CA",), ("US-NY-NYC",), ("US-CO",), ("US-CA", "US-NY")]
        )
    )
    for locale in locales:
        arguments.extend(["--locale", locale])
    components = draw(st.booleans())
    if components:
        arguments.append("--include-components")
    return pair, arguments, concepts, categories, locales, components


@settings(max_examples=100, deadline=None, derandomize=True)
@given(selection=real_mapping_selections())
def test_property_cli_grain_matches_final_real_mapping_surface(selection):
    """For every successful selection, tax-unit grain iff all final outputs
    are tax-unit concepts, including state outputs and locale restrictions.
    """
    from axiom_oracles.comparison.mappings import (
        comparable_mappings,
        comparison_scope_for_targets,
    )

    pair, arguments, concepts, categories, locales, components = selection
    with pytest.MonkeyPatch.context() as patches:
        captured = _capture_cli_population(patches, arguments, allow_empty_surface=True)
    effective_locales = set(locales) or {
        case.locale for case in captured["cases"] if case.locale
    }
    expected = comparable_mappings(
        *pair,
        locales=effective_locales,
        scope=comparison_scope_for_targets(*pair),
        concepts=concepts or None,
        categories=categories or None,
        include_components=components,
    )
    assert captured["concepts"] == tuple(mapping.concept_id for mapping in expected)
    if not expected:
        return  # No compared surface and no runners execute.
    expected_unit = (
        "tax_unit"
        if all(mapping.case_unit == "tax_unit" for mapping in expected)
        else "household"
    )
    assert captured["loader_kwargs"]["case_unit"] == expected_unit
    assert all(
        case.metadata.get("case_unit", "household") == expected_unit
        for case in captured["cases"]
    )


@pytest.mark.parametrize("locales", [(), ("--locale", "US-CA")])
def test_cli_locale_filtering_precedes_grain_selection(monkeypatch, locales):
    """A locale-filtered benefit cannot force household grain for final tax outputs."""
    from dataclasses import replace
    from axiom_oracles.comparison.mappings import (
        comparable_mappings,
        mappings_by_concept,
    )

    cli_module = importlib.import_module("axiom_oracles.cli")
    registered = mappings_by_concept()
    surface = [
        registered[Concepts.FEDERAL_INCOME_TAX],
        replace(registered[Concepts.SNAP_BENEFIT], locales=("US-CA",)),
    ]
    monkeypatch.setattr(
        cli_module,
        "comparable_mappings",
        lambda *args, **kwargs: comparable_mappings(*args, mappings=surface, **kwargs),
    )
    captured = _capture_cli_population(
        monkeypatch,
        [
            "axiom",
            "policyengine",
            "--concept",
            Concepts.FEDERAL_INCOME_TAX,
            "--concept",
            Concepts.SNAP_BENEFIT,
            *locales,
        ],
    )
    assert captured["concepts"] == (
        (Concepts.FEDERAL_INCOME_TAX, Concepts.SNAP_BENEFIT)
        if locales
        else (Concepts.FEDERAL_INCOME_TAX,)
    )
    assert captured["loader_kwargs"]["case_unit"] == (
        "household" if locales else "tax_unit"
    )


def test_cli_grain_uses_mapped_outputs_instead_of_category_label(monkeypatch):
    """Even a tax category cannot convert a mapped benefit into a tax unit."""
    cli_module = importlib.import_module("axiom_oracles.cli")
    from axiom_oracles.comparison.mappings import ProgramMapping

    benefit = ProgramMapping(
        standard=Concepts.SNAP_BENEFIT,
        description="Benefit with a broad category label",
        category="tax",
        targets={"axiom": "snap", "policyengine": "snap"},
    )
    monkeypatch.setattr(cli_module, "comparable_mappings", lambda *a, **kw: [benefit])
    captured = _capture_cli_population(
        monkeypatch, ["axiom", "policyengine", "--category", "tax"]
    )
    assert captured["concepts"] == (Concepts.SNAP_BENEFIT,)
    assert captured["loader_kwargs"]["case_unit"] == "household"
