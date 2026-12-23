"""US-representative population loader over the certified populace-us artifact.

This module was formerly named ``enhanced_cps``, but every
scope it serves now resolves the certified **populace-us** release
(:data:`POPULACE_US_DATASET`, content-pinned via :data:`POPULACE_PINS`) — the
sole exception is NYC, which keeps its dedicated Enhanced-CPS per-city file
until the Microcosm spine grows place geography (see
:data:`NYC_ENHANCED_CPS_DATASET` and TheAxiomFoundation/axiom-oracles#74).

The public names ``load_populace_us_cases`` / ``PopulaceUsCaseLoader`` replace
the old ``load_enhanced_cps_cases`` / ``EnhancedCpsCaseLoader``; the old names
remain as deprecation aliases (and the old module path
``axiom_oracles.populations.enhanced_cps`` re-exports this one) so external
callers migrate independently.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
import hashlib
import os
import re
from typing import Any, Literal

from ..bridges.population import POPULACE_PINS as _CERTIFIED_MICROCOSM_PINS
from ..bridges.tax_unit_roles import (
    apply_source_tax_unit_roles,
    dataset_person_table,
    dataset_year,
)
from ..core.case import Case, Concepts, Entity
from ..core.geography import GeographyScope, normalize_scope, scope_contains
from ..core.investment_income import fold_tax_unit_returns


# The certified populace-us artifact is the standing US population: Enhanced
# CPS is retired for everything Microcosm can serve (2026-07-02). The populace://
# scheme resolves through the Hugging Face *dataset* repo (policyengine-us's
# own hf:// loader only reaches model repos).
POPULACE_US_DATASET = "populace://policyengine/populace-us/populace_us_2024.h5"
#: PolicyEngine's *managed* Enhanced-CPS dataset identifier. Retained only as
#: the managed-layer sentinel below: passing this literal as ``dataset`` is the
#: one input that keeps ``allow_unmanaged=False``. No live path supplies it —
#: the default is the Microcosm artifact and NYC uses its own hf:// file — so it
#: names the legacy eCPS managed dataset purely to gate against it, not to load
#: it.
ENHANCED_CPS_DATASET = "enhanced_cps_2024"
#: The one remaining Enhanced-CPS-derived dependency in this repo: populace-us
#: carries no place/county geography yet (its county_fips/place_fips are empty
#: and in_nyc is degenerate), so NYC-scoped comparisons cannot filter a national
#: Microcosm artifact. This is the ONLY legacy-eCPS load left — every other scope
#: reads the pinned populace-us release below. Retire this the moment the
#: Microcosm spine grows place grain (PolicyEngine/microcosm#204), per
#: TheAxiomFoundation/axiom-oracles#74.
NYC_ENHANCED_CPS_DATASET = "hf://policyengine/policyengine-us-data/cities/NYC.h5"

_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
NYC_ECPS_REVISION_ENV = "AXIOM_NYC_ECPS_REVISION"
NYC_ECPS_SHA256_ENV = "AXIOM_NYC_ECPS_SHA256"


@dataclass(frozen=True)
class PopulacePin:
    """A content-addressed pin for a ``populace://`` or ``hf://`` artifact.

    ``revision`` names a Hugging Face git ref (tag or commit) so the download
    is reproducible instead of following ``main`` (HF-latest); ``sha256`` is
    the expected content hash of the downloaded file, verified on every
    resolution so a moved tag or a corrupted transfer fails loudly rather than
    silently swapping the population under a comparison.
    """

    revision: str
    sha256: str


# Content-addressed pin for the sole remaining Enhanced-CPS file in this repo
# (policyengine/policyengine-us-data cities/NYC.h5, promoted 2026-05-20).
NYC_ENHANCED_CPS_PIN = PopulacePin(
    revision="dfe7c90b50511d653be9e85c61e956aa21f8745c",
    sha256="5340074d51c2a6a27aa21404115aa3886178602a064ebc660cf1527d65932b4a",
)

HF_DATASET_PINS: dict[tuple[str, str], PopulacePin] = {
    ("policyengine/policyengine-us-data", "cities/NYC.h5"): NYC_ENHANCED_CPS_PIN,
}


# Content pins for the ``populace://`` artifacts this repo resolves, keyed by
# ``(repo_id, filename)``. WITHOUT a pin the resolver falls back to HF-latest
# (``main``), which is exactly the failure this table exists to prevent:
# HF-latest for policyengine/populace-us currently points at the sparse L0
# refit that zeroes untargeted input bases (PolicyEngine/microcosm#278), so a
# weekly comparison following latest would silently score Axiom against ~$0
# bases and report spurious agreement.
#
# The certified pin values (revision + sha256) are owned by ONE shared
# definition: ``axiom_oracles.bridges.population.POPULACE_PINS`` — the same
# table the axiom-encode harnesses consume. Re-pins (e.g. once the post-#279
# dense-parity release is published AND certified in a PolicyEngine bundle)
# happen there; this module just re-keys the shared table by
# ``(repo_id, filename)`` for the ``populace://`` resolver below.
POPULACE_PINS: dict[tuple[str, str], PopulacePin] = {
    (pin.repo_id, pin.filename): PopulacePin(
        revision=pin.revision,
        sha256=pin.sha256,
    )
    for pin in _CERTIFIED_MICROCOSM_PINS.values()
}


MicrosimulationFactory = Callable[[str], Any]
CaseUnit = Literal["household", "tax_unit"]
CaseUnitSelector = Callable[[set[str]], CaseUnit]


def dataset_for_scope(scope: GeographyScope | dict[str, Any] | None) -> str:
    normalized = normalize_scope(scope)
    if normalized == GeographyScope(type="census_place", geoid="3651000"):
        return NYC_ENHANCED_CPS_DATASET
    return POPULACE_US_DATASET


def _normalize_sha256(value: str, *, context: str) -> str:
    normalized = value.strip().lower()
    if not _SHA256_HEX_RE.match(normalized):
        raise ValueError(
            f"Invalid sha256 pin for {context}: expected 64 hex characters, got {value!r}."
        )
    return normalized


def resolve_nyc_enhanced_cps_pin() -> PopulacePin:
    """Return the effective NYC Enhanced-CPS pin, honoring env re-pin overrides."""
    base = HF_DATASET_PINS[("policyengine/policyengine-us-data", "cities/NYC.h5")]
    revision = (os.environ.get(NYC_ECPS_REVISION_ENV) or "").strip()
    sha256_raw = (os.environ.get(NYC_ECPS_SHA256_ENV) or "").strip()
    if not revision and not sha256_raw:
        return base
    sha256 = (
        _normalize_sha256(sha256_raw, context=NYC_ECPS_SHA256_ENV)
        if sha256_raw
        else base.sha256
    )
    return PopulacePin(revision=revision or base.revision, sha256=sha256)


def _parse_hf_reference(dataset: str, *, scheme: str) -> tuple[str, str, str]:
    reference = dataset.removeprefix(scheme)
    reference, _, inline_revision = reference.partition("@")
    parts = [part for part in reference.split("/") if part]
    if len(parts) < 3:
        raise ValueError(
            f"Malformed {scheme} reference {dataset!r}: expected "
            f"{scheme}<owner>/<repo>/<filename>."
        )
    repo_id = "/".join(parts[:2])
    filename = "/".join(parts[2:])
    return repo_id, filename, inline_revision.strip()


def _resolve_microcosm_dataset(dataset: str) -> str:
    """Download a pinned ``populace://`` artifact and return its verified local path.

    ``populace://<repo_id>/<filename>`` must match a registered
    :data:`POPULACE_PINS` entry with a valid 64-hex ``sha256`` digest. Unregistered
    references (even with an inline ``@revision``) are refused so an unverified
    population cannot silently enter a comparison.
    """
    from huggingface_hub import hf_hub_download

    repo_id, filename, inline_revision = _parse_hf_reference(
        dataset, scheme="populace://"
    )

    pin = POPULACE_PINS.get((repo_id, filename))
    if pin is None or not pin.sha256:
        raise ValueError(
            f"Unregistered populace:// reference {dataset!r} has no certified "
            "POPULACE_PINS entry (revision + sha256). Refusing to resolve an "
            "unpinned population artifact."
        )
    # Honor documented AXIOM_POPULACE_{CC}_{REVISION,SHA256} re-pin overrides
    # when set, falling back to the POPULACE_PINS entry otherwise.
    for country, base in _CERTIFIED_MICROCOSM_PINS.items():
        if (base.repo_id, base.filename) == (repo_id, filename):
            token = country.upper().replace("-", "_")
            env_rev = (os.environ.get(f"AXIOM_POPULACE_{token}_REVISION") or "").strip()
            env_sha = (os.environ.get(f"AXIOM_POPULACE_{token}_SHA256") or "").strip()
            if env_rev or env_sha:
                pin = PopulacePin(
                    revision=env_rev or pin.revision,
                    sha256=(
                        _normalize_sha256(
                            env_sha, context=f"AXIOM_POPULACE_{token}_SHA256"
                        )
                        if env_sha
                        else pin.sha256
                    ),
                )
            break
    expected_sha256 = _normalize_sha256(
        pin.sha256, context=f"POPULACE_PINS[{repo_id}/{filename}]"
    )
    if inline_revision and inline_revision != pin.revision:
        raise ValueError(
            f"populace:// reference pins revision {inline_revision!r} for "
            f"{repo_id}/{filename}, but the registered POPULACE_PINS entry "
            f"expects {pin.revision!r}. Refusing to resolve an ambiguous pin."
        )

    local_path = hf_hub_download(
        repo_id=repo_id,
        filename=filename,
        repo_type="dataset",
        revision=pin.revision,
    )

    _verify_sha256(local_path, expected=expected_sha256, source=f"{repo_id}/{filename}")
    return local_path


def _resolve_hf_dataset(dataset: str) -> str:
    """Download a pinned ``hf://`` model-repo artifact and verify its sha256."""
    from huggingface_hub import hf_hub_download

    repo_id, filename, inline_revision = _parse_hf_reference(dataset, scheme="hf://")
    if (repo_id, filename) == ("policyengine/policyengine-us-data", "cities/NYC.h5"):
        pin = resolve_nyc_enhanced_cps_pin()
    else:
        pin = HF_DATASET_PINS.get((repo_id, filename))
    if pin is None or not pin.sha256:
        raise ValueError(
            f"Unregistered hf:// reference {dataset!r} has no certified "
            "HF_DATASET_PINS entry (revision + sha256). Refusing to resolve an "
            "unpinned population artifact."
        )
    expected_sha256 = _normalize_sha256(
        pin.sha256, context=f"HF_DATASET_PINS[{repo_id}/{filename}]"
    )
    if inline_revision and inline_revision != pin.revision:
        raise ValueError(
            f"hf:// reference pins revision {inline_revision!r} for "
            f"{repo_id}/{filename}, but the registered HF_DATASET_PINS entry "
            f"expects {pin.revision!r}. Refusing to resolve an ambiguous pin."
        )

    local_path = hf_hub_download(
        repo_id=repo_id,
        filename=filename,
        repo_type="model",
        revision=pin.revision,
    )
    _verify_sha256(local_path, expected=expected_sha256, source=f"{repo_id}/{filename}")
    return local_path


def resolve_nyc_enhanced_cps_path() -> str:
    """Download and SHA-256-verify the pinned NYC Enhanced-CPS artifact."""
    return _resolve_hf_dataset(NYC_ENHANCED_CPS_DATASET)


def _verify_sha256(path: str, *, expected: str, source: str) -> None:
    """Raise unless ``path`` hashes to ``expected`` (loud integrity gate)."""
    normalized_expected = _normalize_sha256(expected, context=source)
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    actual = digest.hexdigest()
    if actual != normalized_expected:
        raise RuntimeError(
            f"Population artifact {source} at {path} failed its sha256 check: "
            f"expected {normalized_expected}, got {actual}. Refusing to run a "
            "comparison against an unverified population. Verify the file or "
            "clear the cache and retry, or update the certified pin if this is "
            "an intended re-pin."
        )


def load_populace_us_cases(
    *,
    scope: GeographyScope | dict[str, Any] | None = None,
    period: str = "2026",
    sample_size: int | None = None,
    dataset: str | None = None,
    dataset_sha256: str | None = None,
    case_unit: CaseUnit = "household",
    case_unit_selector: CaseUnitSelector | None = None,
    microsimulation_factory: MicrosimulationFactory | None = None,
) -> list[Case]:
    return PopulaceUsCaseLoader(
        dataset=dataset,
        dataset_sha256=dataset_sha256,
        microsimulation_factory=microsimulation_factory,
    ).load_cases(
        scope=scope,
        period=period,
        sample_size=sample_size,
        case_unit=case_unit,
        case_unit_selector=case_unit_selector,
    )


@dataclass
class PopulaceUsCaseLoader:
    dataset: str | None = None
    dataset_sha256: str | None = None
    microsimulation_factory: MicrosimulationFactory | None = None

    def load_cases(
        self,
        *,
        scope: GeographyScope | dict[str, Any] | None = None,
        period: str = "2026",
        sample_size: int | None = None,
        case_unit: CaseUnit = "household",
        case_unit_selector: CaseUnitSelector | None = None,
    ) -> list[Case]:
        if case_unit not in {"household", "tax_unit"}:
            raise ValueError("case_unit must be 'household' or 'tax_unit'.")
        normalized_scope = normalize_scope(scope)
        dataset = self.dataset or dataset_for_scope(normalized_scope)
        sim, engine_dataset = self._build_microsimulation_and_dataset(dataset)
        calculation_period = _year(period)
        data_year = dataset_year(engine_dataset, calculation_period)
        # Local HDF5 paths can be expanded into USMultiYearDataset. Keep the
        # original person table before subsampling replaces sim.dataset.
        if hasattr(engine_dataset, "get_year"):
            engine_dataset = engine_dataset.get_year(data_year)
        persons = dataset_person_table(engine_dataset)
        if sample_size:
            sim.subsample(sample_size)

        if persons is not None:
            # The tax-unit relations below read PolicyEngine's role flags, so
            # they follow the Microcosm constructor's roles, as the tax bridge's
            # filers do (axiom-oracles#633). After subsample, which rebuilds
            # the simulation.
            apply_source_tax_unit_roles(
                sim,
                persons,
                data_year=data_year,
                year=calculation_period,
            )
        households = self._households(sim, calculation_period)
        household_ids = _values(
            sim.calculate("household_id", period=calculation_period, map_to="person")
        )
        if case_unit_selector is not None:
            # Resolve grain from the same sampled, populated and scoped
            # households that will produce Cases.
            populated_ids = {_clean_id(value) for value in household_ids}
            locales = {
                locale
                for household in households
                if household.household_id in populated_ids
                and (
                    normalized_scope is None
                    or (
                        household.scope is not None
                        and scope_contains(normalized_scope, household.scope)
                    )
                )
                if (locale := _locale_metadata(household.scope).get("locale"))
            }
            del populated_ids
            case_unit = case_unit_selector(locales)
            if case_unit not in {"household", "tax_unit"}:
                raise ValueError("case_unit must be 'household' or 'tax_unit'.")
        people_by_household = self._people_by_household(
            sim,
            calculation_period,
            case_unit=case_unit,
            household_ids=household_ids,
            persons=persons,
        )
        del household_ids
        cases = []
        for household in households:
            household_scope = household.scope
            if normalized_scope is not None:
                if household_scope is None:
                    continue
                if not scope_contains(normalized_scope, household_scope):
                    continue

            people = people_by_household.get(household.household_id, [])
            if not people:
                continue
            metadata = {
                "population": "enhanced-cps",
                "dataset": dataset,
                "household_weight": household.weight,
                **({"scope": household_scope.as_dict()} if household_scope else {}),
                **_locale_metadata(household_scope),
            }
            people_by_tax_unit: dict[int | str, list[_PersonRow]] = defaultdict(list)
            for person in people:
                people_by_tax_unit[person.tax_unit_id].append(person)
            # Form 1040 line 7 Exception 1: a return with Schedule D amounts
            # reports its capital gain distributions there. The filers share
            # a return; a dependent's gains are on the dependent's own.
            folded_by_tax_unit = {
                tax_unit_id: fold_tax_unit_returns(
                    [
                        person.non_wage_income
                        for person in tax_unit_people
                        if person.is_tax_unit_head or person.is_tax_unit_spouse
                    ],
                    [
                        person.non_wage_income
                        for person in tax_unit_people
                        if not (person.is_tax_unit_head or person.is_tax_unit_spouse)
                    ],
                )
                for tax_unit_id, tax_unit_people in people_by_tax_unit.items()
            }
            if case_unit == "household":
                folded = sum(folded_by_tax_unit.values())
                if folded:
                    metadata[SCHEDULE_D_FOLD_METADATA_KEY] = folded
                entities = [
                    _person_entity(person, index, case_unit=case_unit)
                    for index, person in enumerate(people)
                ]
                cases.append(
                    Case(
                        case_id=f"ecps-{household.household_id}",
                        period=period,
                        facts={
                            Concepts.CASH_ON_HAND: 0,
                            Concepts.RENT_PAID: household.housing_cost,
                            Concepts.CHILDCARE_EXPENSES: household.childcare_expenses,
                        },
                        entities=tuple(entities),
                        metadata=metadata,
                    )
                )
                continue

            for tax_unit_id, tax_unit_people in people_by_tax_unit.items():
                folded = folded_by_tax_unit[tax_unit_id]
                cases.append(
                    Case(
                        case_id=f"ecps-tax-unit-{tax_unit_id}",
                        period=period,
                        facts={Concepts.CASH_ON_HAND: 0},
                        entities=tuple(
                            _person_entity(person, index, case_unit=case_unit)
                            for index, person in enumerate(tax_unit_people)
                        ),
                        metadata={
                            **metadata,
                            "case_unit": "tax_unit",
                            "household_id": household.household_id,
                            "tax_unit_id": tax_unit_id,
                            **(
                                {SCHEDULE_D_FOLD_METADATA_KEY: folded}
                                if folded
                                else {}
                            ),
                        },
                    )
                )
        return cases

    def _build_microsimulation_and_dataset(self, dataset: str) -> tuple[Any, Any]:
        """Return the simulation and its source dataset, when available."""
        if self.microsimulation_factory is not None:
            sim = self.microsimulation_factory(dataset)
            return sim, getattr(sim, "dataset", None)
        try:
            import policyengine as pe
        except ImportError as exc:
            raise RuntimeError(
                "Install the PolicyEngine extra: uv sync --locked --extra policyengine"
            ) from exc
        if pe.us is None:
            raise RuntimeError(
                "Install the US PolicyEngine extra: uv sync --locked --extra policyengine"
            )
        if dataset.startswith("populace://"):
            # policyengine's managed layer validates references against its
            # vendored bundle manifest, which exists to enforce certified
            # defaults — exactly what a Microcosm override replaces. Build
            # the engine dataset directly instead.
            from policyengine_us import Microsimulation
            from policyengine_us.data import USSingleYearDataset

            local_path = _resolve_microcosm_dataset(dataset)
            engine_dataset = USSingleYearDataset(file_path=local_path)
            return Microsimulation(dataset=engine_dataset), engine_dataset
        if dataset.startswith("hf://"):
            local_path = _resolve_hf_dataset(dataset)
            sim = pe.us.managed_microsimulation(
                dataset=local_path,
                allow_unmanaged=True,
            )
            return sim, getattr(sim, "dataset", None)
        if dataset == ENHANCED_CPS_DATASET:
            sim = pe.us.managed_microsimulation(
                dataset=dataset,
                allow_unmanaged=False,
            )
            return sim, getattr(sim, "dataset", None)
        if self.dataset_sha256 is None:
            raise ValueError(
                f"Direct population dataset {dataset!r} requires an explicit "
                "dataset_sha256 pin. Refusing to load an unverified dataset."
            )
        _verify_sha256(dataset, expected=self.dataset_sha256, source=dataset)
        sim = pe.us.managed_microsimulation(
            dataset=dataset,
            allow_unmanaged=True,
        )
        return sim, getattr(sim, "dataset", None)

    def _households(self, sim, period: int) -> list["_HouseholdRow"]:
        household_ids = _values(sim.calculate("household_id", period=period))
        size = len(household_ids)
        weights = _calculate_values(sim, "household_weight", period, default=1, size=size)
        state_fips = _calculate_values(sim, "state_fips", period, default="", size=size)
        county_fips = _calculate_values(sim, "county_fips", period, default="", size=size)
        place_fips = _calculate_values(sim, "place_fips", period, default="", size=size)
        # housing_cost is an SPMUnit variable; map_to="household" sums across
        # SPM units per household so the result is one value per household.
        housing_costs = _calculate_values(
            sim,
            "housing_cost",
            period,
            map_to="household",
            default=0,
            size=size,
        )
        # childcare_expenses is an SPMUnit variable (annual USD); same
        # household roll-up as housing_cost. Feeds programs whose earned-income
        # computation deducts observed child care (e.g. AL TANF Appendix N §2
        # step 2), matching the value PolicyEngine's own formulas read.
        childcare_expenses = _calculate_values(
            sim,
            "childcare_expenses",
            period,
            map_to="household",
            default=0,
            size=size,
        )

        return [
            _HouseholdRow(
                household_id=_clean_id(household_id),
                weight=float(_clean_number(weight)),
                scope=_scope_from_geography(state, county, place),
                housing_cost=float(_clean_number(housing_cost)),
                childcare_expenses=float(_clean_number(childcare)),
            )
            for household_id, weight, state, county, place, housing_cost, childcare in zip(
                household_ids,
                weights,
                state_fips,
                county_fips,
                place_fips,
                housing_costs,
                childcare_expenses,
                strict=True,
            )
        ]

    def _people_by_household(
        self,
        sim,
        period: int,
        *,
        case_unit: CaseUnit,
        household_ids: list[Any] | None = None,
        persons: Any = None,
    ) -> dict[int | str, list["_PersonRow"]]:
        if household_ids is None:
            household_ids = _values(
                sim.calculate("household_id", period=period, map_to="person")
            )
        size = len(household_ids)
        person_ids = _calculate_values(
            sim,
            "person_id",
            period,
            map_to="person",
            default=None,
            size=size,
        )
        is_tax_unit_head = _calculate_values(
            sim,
            "is_tax_unit_head",
            period,
            map_to="person",
            default=None,
            size=size,
        )
        is_tax_unit_spouse = _calculate_values(
            sim,
            "is_tax_unit_spouse",
            period,
            map_to="person",
            default=None,
            size=size,
        )
        has_filer_flags = any(v is not None for v in is_tax_unit_head) or any(
            v is not None for v in is_tax_unit_spouse
        )
        has_membership = persons is not None and "person_tax_unit_id" in persons.columns
        requires_membership = has_membership or has_filer_flags
        tax_unit_ids = _calculate_values(
            sim,
            "tax_unit_id",
            period,
            map_to="person",
            default=None,
            size=size,
            strict=requires_membership,
        )
        # A population with no tax units uses its households as before.
        # Never fill gaps in supplied or partially calculated membership.
        if not requires_membership and tax_unit_ids == [None] * size:
            tax_unit_ids = household_ids
        if len(tax_unit_ids) != size or any(
            tid in (None, "") or tid != tid for tid in tax_unit_ids
        ):
            raise RuntimeError(f"PolicyEngine returned incomplete tax_unit_id membership for {period}")
        if has_membership:
            # The simulation may have been sampled since the table was read.
            source = dict(zip(persons["person_id"], persons["person_tax_unit_id"], strict=True))
            if any(
                source.get(pid) != tid
                for pid, tid in zip(person_ids, tax_unit_ids, strict=True)
            ):
                raise ValueError("PolicyEngine membership differs from source person_tax_unit_id")
        is_tax_unit_dependent = _calculate_values(
            sim,
            "is_tax_unit_dependent",
            period,
            map_to="person",
            # A source without any roles can still use household relations.
            # Once a filer is known, losing a dependent would change filing.
            strict=has_filer_flags,
            default=None,
            size=size,
        )
        for flags in zip(is_tax_unit_head, is_tax_unit_spouse, is_tax_unit_dependent, strict=True):
            if flags != (None, None, None) and (None in flags or sum(map(bool, flags)) != 1):
                raise RuntimeError(f"PolicyEngine returned inconsistent tax-unit roles for {period}")
        ages = _calculate_values(sim, "age", period, map_to="person", default=0, size=size)
        employment_income = _calculate_values(
            sim,
            "employment_income",
            period,
            map_to="person",
            default=0,
            size=size,
        )
        pregnant = _calculate_values(
            sim,
            "is_pregnant",
            period,
            map_to="person",
            default=False,
            size=size,
        )
        disabled = _calculate_values(
            sim,
            "is_disabled",
            period,
            map_to="person",
            default=False,
            size=size,
        )
        blind = _calculate_values(
            sim,
            "is_blind",
            period,
            map_to="person",
            default=False,
            size=size,
        )
        veteran = _calculate_values(
            sim,
            "is_veteran",
            period,
            map_to="person",
            default=False,
            size=size,
        )
        medicaid = _calculate_values(
            sim,
            "has_medicaid_health_coverage_at_interview",
            period,
            map_to="person",
            default=False,
            size=size,
        )
        # Non-wage income variables. Missing variables fall back to 0.
        non_wage_income = {
            concept: _calculate_values(
                sim,
                pe_variable,
                period,
                map_to="person",
                default=0,
                size=size,
            )
            for concept, pe_variable in _PERSON_NON_WAGE_VARIABLES.items()
        }
        # These sources fail closed: a renamed variable or a column that the
        # dataset does not store must stop the load, not zero the concept. Form
        # 1040 lines 3b and 3a come from the artifact's PUF dividend split; see
        # POPULACE_DIVIDEND_VARIABLES.
        strict_variables = dict(_STRICT_PERSON_NON_WAGE_VARIABLES)
        if case_unit == "tax_unit":
            strict_variables |= _TAX_UNIT_PERSON_NON_WAGE_VARIABLES
            require_stored_inputs(sim, TAX_UNIT_STORED_INPUTS)
        else:
            require_stored_inputs(sim)
        qualified, non_qualified = (
            _calculate_values(
                sim,
                pe_variable,
                period,
                map_to="person",
                default=0,
                size=size,
                strict=True,
            )
            for pe_variable in POPULACE_DIVIDEND_VARIABLES
        )
        non_wage_income[Concepts.QUALIFIED_DIVIDEND_INCOME] = qualified
        non_wage_income[Concepts.DIVIDEND_INCOME] = [
            _clean_number(qualified_value) + _clean_number(non_qualified_value)
            for qualified_value, non_qualified_value in zip(
                qualified, non_qualified, strict=True
            )
        ]
        non_wage_income.update(
            {
                concept: _calculate_values(
                    sim,
                    pe_variable,
                    period,
                    map_to="person",
                    default=0,
                    size=size,
                    strict=True,
                )
                for concept, pe_variable in strict_variables.items()
            }
        )

        # Read the same recorded facts as the federal bridge. General
        # disability alone does not establish permanent and total disability.
        def flagged_ids(column: str) -> set[int | str]:
            if persons is None or column not in persons.columns:
                return set()
            return set(persons.loc[persons[column].fillna(False).astype(bool), "person_id"])

        students = flagged_ids("is_full_time_college_student")
        permanently_disabled = flagged_ids("is_permanently_and_totally_disabled")
        people_by_household: dict[int | str, list[_PersonRow]] = defaultdict(list)
        for index, household_id in enumerate(household_ids):
            key = _clean_id(household_id)
            person_id = person_ids[index]
            people_by_household[key].append(
                _PersonRow(
                    person_id=(
                        _clean_id(person_id)
                        if person_id is not None
                        else f"{key}-{len(people_by_household[key])}"
                    ),
                    tax_unit_id=_clean_id(tax_unit_ids[index]),
                    is_tax_unit_head=bool(is_tax_unit_head[index]),
                    is_tax_unit_spouse=bool(is_tax_unit_spouse[index]),
                    is_tax_unit_dependent=bool(is_tax_unit_dependent[index]),
                    age=int(_clean_number(ages[index])),
                    yearly_earned_income=float(_clean_number(employment_income[index])),
                    pregnant=bool(pregnant[index]),
                    disabled=bool(disabled[index]),
                    full_time_college_student=person_id in students,
                    permanently_and_totally_disabled=person_id in permanently_disabled,
                    blind=bool(blind[index]),
                    veteran=bool(veteran[index]),
                    benefits_medicaid=bool(medicaid[index]),
                    non_wage_income={
                        concept: float(_clean_number(values[index]))
                        for concept, values in non_wage_income.items()
                    },
                )
            )
        return people_by_household


@dataclass(frozen=True)
class _HouseholdRow:
    household_id: int | str
    weight: float
    scope: GeographyScope | None
    housing_cost: float = 0.0
    childcare_expenses: float = 0.0


# Dividends are not in this table; see POPULACE_DIVIDEND_VARIABLES.
_PERSON_NON_WAGE_VARIABLES = {
    Concepts.INTEREST_INCOME: "taxable_interest_income",
    Concepts.SHORT_TERM_CAPITAL_GAINS: "short_term_capital_gains",
    Concepts.LONG_TERM_CAPITAL_GAINS: "long_term_capital_gains",
    Concepts.PENSION_INCOME: "taxable_pension_income",
    Concepts.SSI_BENEFITS: "ssi",
    Concepts.SOCIAL_SECURITY_BENEFITS: "social_security",
    Concepts.UNEMPLOYMENT_INSURANCE_INCOME: "unemployment_compensation",
    Concepts.RENTAL_INCOME: "rental_income",
    Concepts.SELF_EMPLOYMENT_INCOME: "self_employment_income",
    # Person-level resource STOCK (not an income flow), projected through the same
    # per-person fact mechanism: SSI countable resources so the composed us/ssi
    # program can apply the 42 USC 1382(a)(1)(B) resource screen. Its fact concept
    # lives in the axiom:resources/person namespace, so it never mixes with the
    # income concepts downstream — only the SSI resource input slot reads it.
    Concepts.SSI_COUNTABLE_RESOURCES: "ssi_countable_resources",
}

# Loaded onto every Case (tax-unit and household), failing closed.
#
# Tax-exempt interest: household Cases feed the benefit lanes, whose Axiom
# input projection (data/populace_input_mapping.yaml) counts tax-exempt
# interest wherever the program's own income definition does (SNAP, TANF,
# Medicaid MAGI) and leaves it out of SSI, whose 42 USC 1382a(b)(23) excludes
# interest on countable resources (axiom-oracles#567).
#
# Form 1040 line 7a: like the Schedule D gains above, since the two report one
# kind of income and the fold between them must give a person the same facts
# on either Case. No Axiom benefit income list reads capital gains of either
# kind yet.
_STRICT_PERSON_NON_WAGE_VARIABLES = {
    Concepts.TAX_EXEMPT_INTEREST_INCOME: "tax_exempt_interest_income",
    Concepts.NON_SCHEDULE_D_CAPITAL_GAIN_DISTRIBUTIONS: "non_sch_d_capital_gains",
}

# Loaded onto tax-unit Cases only, failing closed. Household Cases feed the
# benefit lanes, where PolicyEngine counts farm rent (through AGI for Medicaid
# MAGI, and in several TANF unearned income lists) but the Axiom benefit
# encodings do not read it yet, so carrying it there would hand PolicyEngine
# income Axiom never sees (axiom-oracles#610).
_TAX_UNIT_PERSON_NON_WAGE_VARIABLES = {
    # PUF E27200, "Sch E: Farm rent net income or loss" (Schedule E line 40).
    Concepts.FARM_RENT_INCOME: "farm_rent_income",
}

#: PolicyEngine person variables that give Form 1040 line 3a (qualified) and
#: the non-qualified rest of line 3b. ``Concepts.DIVIDEND_INCOME`` is their sum
#: and ``Concepts.QUALIFIED_DIVIDEND_INCOME`` the first (core/investment_income).
#: PolicyEngine-US defines ``dividend_income`` as this same sum (an alias of
#: ``ordinary_dividend_income``, which adds the two), but the pinned artifact
#: also *stores* a legacy ``dividend_income`` column, and a stored value
#: overrides the alias: that column holds survey-reported amounts on 16,090
#: persons (unweighted sum about $86M at the 2024 base), is below the qualified
#: amount on 2,631 of the 4,103 persons that carry both, and sits beside a PUF
#: split worth about $35B (qualified $28.6B, non-qualified $6.4B). Reading it
#: as line 3b dropped the non-qualified dividends from every engine.
POPULACE_DIVIDEND_VARIABLES = (
    "qualified_dividend_income",
    "non_qualified_dividend_income",
)

#: Person inputs that a dataset must store (:func:`require_stored_inputs`). The
#: Case loader and the state campaign's TAXSIM leg both read them. The
#: certified artifact stores all four.
POPULACE_STORED_INPUTS = (
    *POPULACE_DIVIDEND_VARIABLES,
    *_STRICT_PERSON_NON_WAGE_VARIABLES.values(),
)

#: The same for tax-unit Cases and the TAXSIM leg, which also read farm rent.
#: The certified artifact stores all five.
TAX_UNIT_STORED_INPUTS = (
    *POPULACE_STORED_INPUTS,
    *_TAX_UNIT_PERSON_NON_WAGE_VARIABLES.values(),
)

#: Case metadata key recording how many of the Case's people had their Form
#: 1040 line 7a capital gain distributions moved onto Schedule D (long-term
#: capital gains) because their return also carries Schedule D amounts.
#: Present only when nonzero.
SCHEDULE_D_FOLD_METADATA_KEY = "capital_gain_distributions_folded_into_schedule_d"


@dataclass(frozen=True)
class _PersonRow:
    person_id: int | str
    tax_unit_id: int | str
    is_tax_unit_head: bool
    is_tax_unit_spouse: bool
    is_tax_unit_dependent: bool
    age: int
    yearly_earned_income: float
    pregnant: bool
    disabled: bool
    blind: bool
    veteran: bool
    benefits_medicaid: bool
    non_wage_income: dict[str, float]
    full_time_college_student: bool = False
    permanently_and_totally_disabled: bool = False


def _person_entity(
    person: _PersonRow,
    index: int,
    *,
    case_unit: CaseUnit,
) -> Entity:
    facts: dict[str, Any] = {
        Concepts.PERSON_AGE: person.age,
        Concepts.TAX_UNIT_ID: person.tax_unit_id,
        Concepts.HOUSEHOLD_RELATION: _relation_for_person(
            person,
            index,
            case_unit=case_unit,
        ),
        Concepts.YEARLY_EARNED_INCOME: person.yearly_earned_income,
        Concepts.PREGNANT: person.pregnant,
        Concepts.DISABLED: person.disabled,
        Concepts.BLIND: person.blind,
        Concepts.VETERAN: person.veteran,
        Concepts.BENEFITS_MEDICAID: person.benefits_medicaid,
    }
    if person.full_time_college_student:
        facts[Concepts.FULL_TIME_COLLEGE_STUDENT] = True
    if person.disabled or person.permanently_and_totally_disabled:
        # Without an explicit False the Case projection falls back to DISABLED.
        facts[Concepts.PERMANENTLY_AND_TOTALLY_DISABLED] = (
            person.permanently_and_totally_disabled
        )
    if person.is_tax_unit_head or person.is_tax_unit_spouse or person.is_tax_unit_dependent:
        # The household's first person need not be the tax-unit head.
        # Medicaid uses tax roles independently of household relationships.
        # Leave the fact absent when the dataset supplies no role.
        facts[Concepts.TAX_UNIT_RELATION] = _relation_for_person(
            person, index, case_unit="tax_unit"
        )
    for concept, value in person.non_wage_income.items():
        if value:
            facts[concept] = value
    return Entity(
        entity_id=f"person-{person.person_id}",
        kind="person",
        facts=facts,
    )


def _relation_for_person(
    person: _PersonRow,
    index: int,
    *,
    case_unit: CaseUnit,
) -> str:
    """A tax-unit Case's relations come from PolicyEngine's role flags, which
    ``load_cases`` sets from the Microcosm constructor's ``tax_unit_role_input``
    (``apply_source_tax_unit_roles``)."""
    if case_unit == "tax_unit":
        if person.is_tax_unit_head:
            return "HeadOfHousehold"
        if person.is_tax_unit_spouse:
            return "Spouse"
        if person.is_tax_unit_dependent:
            return "Child" if person.age < 19 else "Dependent"
        return "Other"
    if index == 0:
        return "HeadOfHousehold"
    if person.age < 18:
        return "Child"
    return "Other"


def _calculate_values(
    sim,
    variable: str,
    period: int,
    *,
    map_to: str | None = None,
    default: Any,
    size: int,
    strict: bool = False,
) -> list[Any]:
    try:
        kwargs = {"period": period}
        if map_to is not None:
            kwargs["map_to"] = map_to
        value = sim.calculate(variable, **kwargs)
    except TypeError:
        if map_to is not None:
            value = sim.calculate(variable, period=period)
        else:
            raise
    except Exception as exc:
        if strict:
            raise RuntimeError(
                f"PolicyEngine could not calculate {variable!r} for {period}: {exc}"
            ) from exc
        return [default] * size
    values = _values(value)
    if strict and len(values) != size:
        raise RuntimeError(
            f"PolicyEngine {variable!r} returned {len(values)} values for "
            f"{size} people"
        )
    return values


def require_stored_inputs(
    sim,
    variables: Iterable[str] = POPULACE_STORED_INPUTS,
    *,
    error: type[Exception] = RuntimeError,
) -> None:
    """Raise ``error`` unless the dataset stores all ``variables``.

    PolicyEngine returns zeros, not an error, for an input that the dataset does
    not store, so a successful ``calculate`` cannot show the gap.
    ``input_variables`` names the inputs that the simulation read from its
    dataset.
    """
    stored = set(sim.input_variables)
    missing = [variable for variable in variables if variable not in stored]
    if missing:
        raise error("The dataset stores no column for " + ", ".join(map(repr, missing)))


def _values(value) -> list[Any]:
    raw = value.values if hasattr(value, "values") else value
    return [_clean_value(item) for item in list(raw)]


def _clean_value(value):
    if isinstance(value, bytes):
        return value.decode()
    if hasattr(value, "item"):
        return value.item()
    return value


def _clean_id(value) -> int | str:
    cleaned = _clean_value(value)
    if isinstance(cleaned, float) and cleaned.is_integer():
        return int(cleaned)
    return cleaned


def _clean_number(value) -> float:
    cleaned = _clean_value(value)
    if cleaned in {"", "UNKNOWN", None}:
        return 0
    return float(cleaned)


def _scope_from_geography(
    state_fips: Any,
    county_fips: Any,
    place_fips: Any,
) -> GeographyScope | None:
    state = _clean_code(state_fips, 2, zero_is_missing=True)
    county = _clean_code(county_fips, 5, zero_is_missing=True)
    place = _clean_code(place_fips, 5, zero_is_missing=True)
    if state and place:
        return GeographyScope(type="census_place", geoid=f"{state}{place}")
    if county:
        if state and not county.startswith(state):
            county = f"{state}{county[-3:]}"
        return GeographyScope(type="census_county", geoid=county)
    if state:
        return GeographyScope(type="census_state", geoid=state)
    return None


def _clean_code(value: Any, length: int, *, zero_is_missing: bool = False) -> str:
    cleaned = _clean_value(value)
    if cleaned in {"", "UNKNOWN", None}:
        return ""
    if isinstance(cleaned, float) and cleaned != cleaned:
        return ""
    if isinstance(cleaned, float) and cleaned.is_integer():
        cleaned = int(cleaned)
    if zero_is_missing and str(cleaned).strip() in {"0", "0.0"}:
        return ""
    return str(cleaned).zfill(length)


def _locale_metadata(scope: GeographyScope | None) -> dict[str, str]:
    if scope == GeographyScope(type="census_place", geoid="3651000"):
        return {"locale": "US-NY-NYC"}
    return {}


def _year(period: str | int) -> int:
    return int(str(period).split("-", 1)[0])


# ---------------------------------------------------------------------------
# Deprecated aliases
# ---------------------------------------------------------------------------
#
# The loader was renamed from ``enhanced_cps`` to ``populace_us`` (the data is
# the certified populace-us artifact for every scope but NYC — axiom-oracles#74).
# These aliases keep the old public names working for external callers so they
# migrate independently. They are the same objects, not copies, so behaviour is
# identical; only the names differ.
EnhancedCpsCaseLoader = PopulaceUsCaseLoader
load_enhanced_cps_cases = load_populace_us_cases
