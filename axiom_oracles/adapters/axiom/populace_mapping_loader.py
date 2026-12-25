"""Loader for the Microcosm-to-input mapping YAML.

Reads ``axiom_oracles/data/populace_input_mapping.yaml`` and turns the
declarative entries into an ``EcpsMapping`` — the callable-keyed dict that the
generic projector consumes. The mapping itself is pure data; this module is the
small adapter that translates "match this slot, read that fact, apply this
transform" into the lookups the projector needs.

Adding a new program comparison stays declarative: extend the YAML, no
Python changes here.

Renamed from ``ecps_mapping_loader`` — the projected population is the certified
populace-us artifact, not Enhanced CPS (TheAxiomFoundation/axiom-oracles#74).
The old module path and the old ``load_ecps_mapping_for_program`` name remain as
deprecation aliases (see the bottom of this module).
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Any, Callable

import yaml

from ...core.case import Concepts
from .generic_inputs import EcpsMapping, InputSlot, enumerate_inputs


_DEFAULT_MAPPING_PATH = (
    Path(__file__).parent.parent.parent / "data" / "populace_input_mapping.yaml"
)


def load_populace_mapping_for_program(
    compiled_program: Mapping[str, Any],
    *,
    mapping_path: Path | None = None,
) -> EcpsMapping:
    """Return an EcpsMapping keyed by absolute input slot name.

    The input slots come from the compiled program; the rules come from the
    YAML mapping table. We resolve which YAML entry matches which slot at
    load time, so the per-case projection is just a dict lookup.
    """
    path = mapping_path or _DEFAULT_MAPPING_PATH
    config = yaml.safe_load(Path(path).read_text())
    rules = list(config.get("mappings", []))
    slots = enumerate_inputs(compiled_program)

    mapping: dict[str, Callable[..., Any]] = {}
    for slot in slots:
        rule = _first_matching_rule(slot.name, rules)
        if rule is None:
            continue
        mapping[slot.name] = _build_mapper(slot, rule)
    return mapping


def facts_read_by_program(
    compiled_program: Mapping[str, Any],
    *,
    mapping_path: Path | None = None,
) -> set[str]:
    """Return the Case fact concepts the mapping reads for this program.

    Only the first matching rule of each input slot counts, as in
    :func:`load_populace_mapping_for_program`. Callers use it to attach a
    fact only when a compiled program consumes it.
    """
    path = mapping_path or _DEFAULT_MAPPING_PATH
    config = yaml.safe_load(Path(path).read_text())
    rules = list(config.get("mappings", []))
    facts: set[str] = set()
    for slot in enumerate_inputs(compiled_program):
        rule = _first_matching_rule(slot.name, rules)
        if rule is None:
            continue
        source = rule.get("source", {})
        names: list[str] = []
        if source.get("name"):
            names.append(str(source["name"]))
        if source.get("where_fact"):
            names.append(str(source["where_fact"]))
        for entry in source.get("from_facts", []):
            names.append(str(entry["fact"]) if isinstance(entry, dict) else str(entry))
        facts.update(_resolve_concept(name) for name in names)
    return facts


# ---------------------------------------------------------------------------
# Match resolution
# ---------------------------------------------------------------------------


def _first_matching_rule(slot_name: str, rules: list[dict]) -> dict | None:
    for rule in rules:
        match = rule.get("match", {})
        if _match(slot_name, match):
            return rule
    return None


def _match(slot_name: str, match: Mapping[str, Any]) -> bool:
    kind = match.get("kind")
    value = match.get("value", "")
    if kind == "exact":
        return slot_name == value
    if kind == "suffix":
        return slot_name.endswith(value)
    if kind == "substring":
        return value in slot_name
    return False


# ---------------------------------------------------------------------------
# Mapper construction
# ---------------------------------------------------------------------------


def _build_mapper(slot: InputSlot, rule: dict) -> Callable[..., Any]:
    """Return a callable(case_facts, person_facts) → value for one slot.

    The callable matches the ``project_case_inputs`` ECPS-mapping protocol:
    person-scoped slots get (case_facts, person_facts); household-scoped
    slots get (case_facts, None).
    """
    source = rule.get("source", {})
    kind = source.get("kind")
    scope = rule.get("scope", "household")

    if kind == "constant":
        constant = source.get("value")
        return lambda case_facts, person_facts: constant

    if kind == "fact":
        fact_name = source["name"]
        concept = _resolve_concept(fact_name)
        default = source.get("default")
        cast = source.get("cast")

        def fact_mapper(case_facts, person_facts):
            facts_table = person_facts if scope == "person" else case_facts
            value = (facts_table or {}).get(concept, default)
            return _cast(value, cast)

        return fact_mapper

    if kind == "derived":
        return _build_derived_mapper(scope, source)

    return lambda case_facts, person_facts: None


# 42 USC 1382a(b)(2): "the first $240 per year (or proportionately smaller
# amounts for shorter periods) of income (whether earned or unearned)".
SSI_ANNUAL_GENERAL_EXCLUSION = 240.0


def _ssi_unused_general_exclusion(unearned: float) -> float:
    """The part of the annual general exclusion unearned income leaves unused."""
    return SSI_ANNUAL_GENERAL_EXCLUSION - min(SSI_ANNUAL_GENERAL_EXCLUSION, max(0.0, unearned))


def _ssi_unearned_income(person: Mapping[str, Any], keys: list[str]) -> float:
    """Apply SI 00830.505(B)(2) before pooling sources or spouses."""
    total = 0.0
    for key in keys:
        value = float(person.get(key, 0) or 0)
        # Excess rental expenses can offset only this person's rent.
        total += max(0.0, value) if key == Concepts.RENTAL_INCOME else value
    return total


def _build_derived_mapper(scope: str, source: dict) -> Callable[..., Any]:
    transform = source.get("transform")
    # from_facts accepts bare names and {fact: NAME, scale: <float>}.
    # In either from_facts or zero_facts, {net: [NAME, ...]} supplies one
    # signed amount per person before sum_positive_over_people floors it.
    # {fact: NAME, floor_household_loss: true} counts a fact's household total
    # only when it is positive, so its loss cannot reduce the other facts.
    from_facts = []
    fact_scales = {}
    floored = set()
    for entry in source.get("from_facts", []):
        key = _fact_key(entry)
        if isinstance(entry, dict):
            fact_scales[key] = float(entry.get("scale", 1.0))
            if entry.get("floor_household_loss"):
                floored.add(key)
        from_facts.append(key)
    zero_keys = [_fact_key(entry) for entry in source.get("zero_facts", [])]
    aggregate = source.get("aggregate")
    if floored and (
        transform not in ("monthly", "positive") or aggregate != "sum_over_people"
    ):
        raise ValueError(
            "floor_household_loss needs transform monthly or positive and "
            "aggregate sum_over_people"
        )
    unearned_keys = [_resolve_concept(n) for n in source.get("unearned_facts", [])]
    constant = source.get("constant")
    geoids = tuple(str(value) for value in source.get("geoids", ()))

    def derived(case_facts, person_facts):
        if transform == "hh_size":
            # The number of people is on the case (not a fact); the generic
            # attach passes person_facts as a list of dicts upstream, but
            # at the slot level we only see one. Fall back to length of a
            # "people" key the attach function injects (see below).
            people = (case_facts or {}).get("__people__")
            return len(people) if people is not None else 1

        if transform == "sum":
            value = _gather_facts(
                from_facts, case_facts, person_facts, aggregate,
                scales=fact_scales,
            )
            return round(float(value), 2)

        if transform == "flag_and_not_flags":
            # First fact truthy AND every remaining fact falsy — e.g.
            # "disabled and not blind" for SSI's disabled-branch exclusion.
            facts = person_facts if scope == "person" else (case_facts or {})
            facts = facts or {}
            if not from_facts:
                return False
            first = bool(facts.get(from_facts[0], False) or False)
            rest = [bool(facts.get(key, False) or False) for key in from_facts[1:]]
            return first and not any(rest)

        if transform == "age_at_least_and_not_flags":
            # First fact (an age) >= source.threshold AND every remaining
            # fact falsy — e.g. SSI's age-65 earned-income branch, which
            # applies only to people not in the blind/disabled branches.
            facts = person_facts if scope == "person" else (case_facts or {})
            facts = facts or {}
            if not from_facts:
                return False
            age = float(facts.get(from_facts[0], 0) or 0)
            rest = [bool(facts.get(key, False) or False) for key in from_facts[1:]]
            return age >= float(source.get("threshold", 0)) and not any(rest)

        if transform == "abd_adult_with_abd_adult_partner":
            # SSI eligible-spouse approximation: this person is an
            # aged (65+)/blind/disabled adult AND exactly one other
            # aged/blind/disabled adult lives in the household. ECPS lacks
            # marital linkage at this layer, so two ABD adults in one
            # household are treated as an eligible couple.
            facts = person_facts or {}
            def _abd(f):
                return (
                    float(f.get(Concepts.PERSON_AGE, 0) or 0) >= 65
                    or bool(f.get(Concepts.BLIND, False) or False)
                    or bool(f.get(Concepts.DISABLED, False) or False)
                )
            def _adult(f):
                return float(f.get(Concepts.PERSON_AGE, 0) or 0) >= 18
            if not (_abd(facts) and _adult(facts)):
                return False
            others = [
                f for f in facts.get("__others__", []) if _abd(f) and _adult(f)
            ]
            return len(others) == 1

        if transform == "ssi_unearned_income":
            return round(_ssi_unearned_income(person_facts or {}, from_facts), 2)

        if transform == "ssi_couple_countable_income":
            # Combined countable income for an SSI eligible couple (this
            # person + the single other ABD adult): unearned less the $240
            # annual general exclusion, plus earned less $780 and half the
            # remainder — mirroring the individual-side wrapper math.
            facts = person_facts or {}
            def _abd2(f):
                return (
                    float(f.get(Concepts.PERSON_AGE, 0) or 0) >= 65
                    or bool(f.get(Concepts.BLIND, False) or False)
                    or bool(f.get(Concepts.DISABLED, False) or False)
                ) and float(f.get(Concepts.PERSON_AGE, 0) or 0) >= 18
            members = [facts] + [
                f for f in facts.get("__others__", []) if _abd2(f)
            ][:1]
            earned_keys = [
                Concepts.YEARLY_EARNED_INCOME,
                Concepts.SELF_EMPLOYMENT_INCOME,
            ]
            unearned = sum(_ssi_unearned_income(m, unearned_keys) for m in members)
            earned = sum(
                float(m.get(k, 0) or 0) for m in members for k in earned_keys
            )
            countable_unearned = max(0.0, unearned - SSI_ANNUAL_GENERAL_EXCLUSION)
            # The part of the $240 general exclusion the unearned income does
            # not use reduces earned income (20 CFR 416.1124(c)(12),
            # 416.1112(c)(4)), before the $780 and the half.
            unused_general = _ssi_unused_general_exclusion(unearned)
            earned_after_initial = max(0.0, earned - unused_general - 780.0)
            countable_earned = earned_after_initial / 2
            return round(countable_unearned + countable_earned, 2)

        if transform == "ssi_earned_after_unused_general_exclusion":
            # Earned income "not excluded by the preceding paragraphs" of 42
            # USC 1382a(b), as 1382a(b)(4) uses it: earnings less the part of
            # the 1382a(b)(2) general exclusion that unearned income left
            # unused (20 CFR 416.1124(c)(12)). unearned_facts must list the
            # same sources as the unearned input
            # annual_income_not_paid_on_basis_of_need.
            facts = person_facts or {}
            earned = sum(float(facts.get(k, 0) or 0) for k in from_facts)
            unearned = _ssi_unearned_income(facts, unearned_keys)
            return round(max(0.0, earned - _ssi_unused_general_exclusion(unearned)), 2)

        if transform == "count_age_below":
            people = (case_facts or {}).get("__people__") or []
            threshold = float(source.get("threshold", 0))
            return sum(
                1 for p in people
                if float(p.get(Concepts.PERSON_AGE, 0) or 0) < threshold
            )

        if transform == "count_age_at_least":
            people = (case_facts or {}).get("__people__") or []
            threshold = float(source.get("threshold", 0))
            cap = source.get("cap")
            count = sum(
                1 for p in people
                if float(p.get(Concepts.PERSON_AGE, 0) or 0) >= threshold
            )
            return min(count, int(cap)) if cap is not None else count

        if transform == "monthly_rate_plus_flat":
            # Earned income disregard shaped as rate x monthly income + flat,
            # capped at the income itself (a disregard can't exceed income).
            value = _gather_facts(from_facts, case_facts, person_facts, aggregate)
            monthly = float(value) / 12
            rate = float(source.get("rate", 0))
            flat = float(source.get("flat", 0))
            return round(min(monthly, monthly * rate + flat), 2)

        if transform == "monthly_flat_then_rate":
            # Countable monthly income where a flat amount is subtracted
            # first and a rate of the remainder is then disregarded
            # (CalWORKs recipient: (gross - $600) x 50%). With
            # flat_per_earner, the flat applies once per member with
            # positive income after netting (MFIP's $65 per earner).
            value = _gather_facts(from_facts, case_facts, person_facts, aggregate)
            monthly = float(value) / 12
            flat = float(source.get("flat", 0))
            if source.get("flat_per_earner"):
                people = (case_facts or {}).get("__people__") or []
                earners = sum(
                    1 for p in people
                    if any(_fact_amount(p, k) > 0 for k in from_facts)
                )
                flat *= max(1, earners)
            rate = float(source.get("rate", 0))
            return round(max(0.0, (monthly - flat)) * (1 - rate), 2)

        if transform == "annual_flat_plus_rate_of_remainder":
            # Annualized deduction total where a flat monthly amount applies
            # per earner and a rate of the remaining earned income is then
            # deducted (Arizona cash assistance: $90 cost-of-employment per
            # earner plus the 30% earned income deduction). Returns the
            # DEDUCTION amount, not the countable remainder.
            value = _gather_facts(from_facts, case_facts, person_facts, aggregate)
            monthly = float(value) / 12
            flat = float(source.get("flat", 0))
            if source.get("flat_per_earner"):
                people = (case_facts or {}).get("__people__") or []
                earners = sum(
                    1 for p in people
                    if any(float(p.get(k, 0) or 0) > 0 for k in from_facts)
                )
                flat *= earners
            flat = min(flat, monthly)
            rate = float(source.get("rate", 0))
            deduction_monthly = flat + max(0.0, monthly - flat) * rate
            return round(deduction_monthly * 12, 2)

        if transform == "monthly_countable_after_exclusion":
            # Countable monthly income after a rate + flat exclusion.
            value = _gather_facts(from_facts, case_facts, person_facts, aggregate)
            monthly = float(value) / 12
            rate = float(source.get("rate", 0))
            flat = float(source.get("flat", 0))
            return round(max(0.0, monthly - (monthly * rate + flat)), 2)

        if transform == "adult_table_plus_per_child":
            # Standard tables keyed by capped adult count with a per-child
            # add-on beyond the first child (Colorado Works need standards).
            people = (case_facts or {}).get("__people__") or []
            adults = sum(
                1 for p in people
                if float(p.get(Concepts.PERSON_AGE, 0) or 0) >= 18
            )
            children = sum(
                1 for p in people
                if float(p.get(Concepts.PERSON_AGE, 0) or 0) < 18
            )
            table = {int(k): float(v) for k, v in (source.get("table") or {}).items()}
            if not table:
                return 0.0
            key = min(adults, max(table))
            per_child = float(source.get("per_child", 0))
            return round(
                table.get(key, 0.0)
                + per_child * max(0, children - 1),
                2,
            )

        if transform == "table_by_hh_size":
            # Standard schedules keyed by household size, with an optional
            # per-additional-person increment beyond max_size and a scalar
            # multiplier (e.g. MFIP family wage level = 110% of the
            # transitional standard).
            people = (case_facts or {}).get("__people__") or []
            size = max(1, len(people))
            table = {int(k): float(v) for k, v in (source.get("table") or {}).items()}
            if not table:
                return 0.0
            cap = int(source.get("max_size", max(table)))
            key = min(size, cap)
            extra = float(source.get("per_additional", 0)) * max(0, size - cap)
            return round(
                (table.get(key, 0.0) + extra) * float(source.get("multiplier", 1)),
                2,
            )

        if transform == "sum_is_zero":
            value = _gather_facts(from_facts, case_facts, person_facts, aggregate)
            return float(value) <= 0

        if transform == "sum_positive_and_zero":
            value = _gather_facts(from_facts, case_facts, person_facts, aggregate)
            zero_sum = _gather_facts(zero_keys, case_facts, person_facts, aggregate)
            return float(value) > 0 and float(zero_sum) <= 0

        if transform == "age_below":
            # Person-scope: age fact strictly below source.threshold.
            facts = person_facts or {}
            age_key = from_facts[0] if from_facts else Concepts.PERSON_AGE
            return float(facts.get(age_key, 0) or 0) < float(source.get("threshold", 0))

        if transform == "age_at_least_or_flags":
            # Person-scope: age >= threshold OR any of the remaining flags —
            # e.g. Medicaid's aged (65+) / blind / disabled status.
            facts = person_facts or {}
            if not from_facts:
                return False
            age_key, *flag_keys = from_facts
            if float(facts.get(age_key, 0) or 0) >= float(source.get("threshold", 0)):
                return True
            return any(bool(facts.get(key, False) or False) for key in flag_keys)

        if transform == "fpl_ratio":
            # Medicaid evaluates each member before the household rollup.
            # Use that person's return for both income and guideline size.
            # Older Cases without tax-unit IDs still use the whole household.
            people = (case_facts or {}).get("__people__") or []
            unit_id = (person_facts or {}).get(Concepts.TAX_UNIT_ID)
            if scope == "person" and unit_id is not None:
                people = [p for p in people if p.get(Concepts.TAX_UNIT_ID) == unit_id]
            total = 0.0
            roles = source.get("include_tax_unit_roles")
            for index, person in enumerate(people):
                if roles:
                    # Older Cases only have a household relation. The first
                    # member is the implicit head if neither role is supplied.
                    role = person.get(
                        Concepts.TAX_UNIT_RELATION,
                        person.get(Concepts.HOUSEHOLD_RELATION),
                    )
                    if role is None and index == 0:
                        role = "HeadOfHousehold"
                    if role not in roles:
                        continue
                for key in from_facts:
                    total += float(person.get(key, 0) or 0)
            base = float(source.get("fpg_base", 0) or 0)
            per = float(source.get("fpg_per_person", 0) or 0)
            size = max(1, len(people))
            guideline = base + per * (size - 1)
            return round(total / guideline, 6) if guideline else 0.0

        if transform == "any_age_below_or_flags":
            # True when any person is younger than source.threshold OR has
            # any of the remaining flags — e.g. TANF's "unit contains a
            # minor child or pregnant member" demographic gate.
            people = (case_facts or {}).get("__people__") or []
            threshold = float(source.get("threshold", 0))
            if not from_facts:
                return False
            age_key, *flag_keys = from_facts
            for person in people:
                if float(person.get(age_key, 0) or 0) < threshold:
                    return True
                if any(bool(person.get(key, False) or False) for key in flag_keys):
                    return True
            return False

        if transform == "monthly":
            value = _gather_facts(
                from_facts, case_facts, person_facts, aggregate,
                scales=fact_scales, floored=floored,
            )
            return round(float(value) / 12, 2)

        if transform in {"monthly_sum_where", "any_positive_where"}:
            # Household sum of from_facts over the members whose where_fact
            # is true (e.g. medical expenses of elderly or disabled members).
            # monthly_sum_where returns the annual sum / 12 (2dp);
            # any_positive_where returns whether that sum is positive.
            people = (case_facts or {}).get("__people__") or []
            where_key = _resolve_concept(str(source.get("where_fact", "")))
            total = sum(
                float(person.get(key, 0) or 0) * fact_scales.get(key, 1.0)
                for person in people
                if bool(person.get(where_key, False) or False)
                for key in from_facts
            )
            if transform == "any_positive_where":
                return total > 0
            return round(total / 12, 2)

        if transform == "weekly":
            value = _gather_facts(from_facts, case_facts, person_facts, aggregate)
            return round(float(value) / 52, 2)

        if transform == "elderly_or_disabled":
            facts = person_facts or {}
            age = float(facts.get(Concepts.PERSON_AGE, 0) or 0)
            disabled = bool(facts.get(Concepts.DISABLED, False) or False)
            return age >= 60 or disabled

        if transform == "positive":
            value = _gather_facts(
                from_facts, case_facts, person_facts, aggregate,
                scales=fact_scales, floored=floored,
            )
            return float(value) > 0

        if transform == "positive_to_constant":
            value = _gather_facts(from_facts, case_facts, person_facts, aggregate)
            return constant if float(value) > 0 else 0

        if transform == "all_people_any_positive":
            people = (case_facts or {}).get("__people__") or []
            if not people:
                return False
            return all(
                any(float(person.get(key, 0) or 0) > 0 for key in from_facts)
                for person in people
            )

        if transform == "scope_geoid_in":
            metadata = (case_facts or {}).get("__metadata__") or {}
            case_scope = metadata.get("scope") or {}
            geoid = str(case_scope.get("geoid") or "")
            return any(
                geoid == candidate or geoid.startswith(candidate)
                for candidate in geoids
            )

        return None

    return derived


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _resolve_concept(name: str) -> str:
    """Resolve a Concepts class attribute name (e.g. PERSON_AGE) to its value.

    Bare strings (like ``yearly_earned_income``) pass through unchanged so
    YAML authors can use whichever form is more readable.
    """
    if hasattr(Concepts, name):
        return getattr(Concepts, name)
    return name


def _cast(value: Any, cast: str | None) -> Any:
    if cast is None or value is None:
        return value
    if cast == "int":
        return int(value)
    if cast == "bool":
        return bool(value)
    if cast == "float":
        return float(value)
    return value


_FactKey = str | tuple[str, ...]


def _fact_key(entry: str | dict) -> _FactKey:
    if isinstance(entry, str):
        return _resolve_concept(entry)
    if "net" in entry:
        return tuple(_resolve_concept(name) for name in entry["net"])
    return _resolve_concept(entry["fact"])


def _fact_amount(person: Mapping[str, Any], key: _FactKey) -> float:
    if isinstance(key, tuple):
        return sum(float(person.get(k, 0) or 0) for k in key)
    return float(person.get(key, 0) or 0)


def _gather_facts(
    fact_keys: list[_FactKey],
    case_facts: Mapping[str, Any] | None,
    person_facts: Mapping[str, Any] | None,
    aggregate: str | None,
    scales: Mapping[_FactKey, float] | None = None,
    floored: Collection[_FactKey] = (),
) -> float:
    """Read fact values either from a single person or summed over people."""
    scales = scales or {}
    if aggregate in ("sum_over_people", "sum_positive_over_people"):
        people = (case_facts or {}).get("__people__") or []
        total = 0.0
        floored_totals = dict.fromkeys(floored, 0.0)
        for person in people:
            for key in fact_keys:
                amount = _fact_amount(person, key) * scales.get(key, 1.0)
                if key in floored_totals:
                    floored_totals[key] += amount
                    continue
                if aggregate == "sum_positive_over_people" and amount <= 0:
                    continue
                total += amount
        return total + sum(max(0.0, amount) for amount in floored_totals.values())
    facts = person_facts if person_facts is not None else (case_facts or {})
    return sum(_fact_amount(facts, key) for key in fact_keys)


# Deprecated alias — the loader was renamed from ``ecps_mapping_loader`` to
# ``populace_mapping_loader`` (axiom-oracles#74). Same function, old name.
load_ecps_mapping_for_program = load_populace_mapping_for_program
