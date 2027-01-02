"""Form 1040 dividend, capital-gain-distribution and farm rent semantics for
the Case.

Every engine projection (PolicyEngine, Axiom, TAXSIM, Tax-Calculator and the
Axiom benefit mapping) reads dividends and capital gain distributions through
this module, so all of them price the same household from the same facts. The
four tax projections read farm rent through it too.

The Case carries these amounts the way Form 1040 (2025) reports them:

- ``Concepts.DIVIDEND_INCOME`` is line 3b, ordinary dividends. The 2025
  instructions for line 3b: "Enter your total ordinary dividends on line 3b.
  This amount should be shown in box 1a of Form(s) 1099-DIV."
- ``Concepts.QUALIFIED_DIVIDEND_INCOME`` is line 3a, which is part of line 3b,
  not an addition to it. The 2025 instructions for line 3a: "Qualified
  dividends are also included in the ordinary dividend total required to be
  shown on line 3b." Line 3a feeds line 2 of the Qualified Dividends and
  Capital Gain Tax Worksheet (26 USC 1(h)).
- ``Concepts.NON_SCHEDULE_D_CAPITAL_GAIN_DISTRIBUTIONS`` is line 7a on the
  no-Schedule-D path. The 2025 instructions for line 7a: "If Exception 1
  applies, enter your total capital gain distributions (from box 2a of
  Form(s) 1099-DIV) on line 7a and check the box 'Schedule D not required' on
  line 7b." Exception 1 requires that "You have no capital losses, and your
  only capital gains are capital gain distributions from Form(s) 1099-DIV,
  box 2a". A return that carries this concept therefore carries no Schedule D
  amounts (``SHORT_TERM_CAPITAL_GAINS``, ``LONG_TERM_CAPITAL_GAINS``); when
  Exception 1 fails, Exception 2 lists "Capital gain distributions" among the
  amounts reported on Schedule D, and 26 USC 852(b)(3)(B) treats a capital
  gain dividend "as a gain from the sale or exchange of a capital asset held
  for more than 1 year". :func:`fold_capital_gain_distributions_into_schedule_d`
  applies that rule to one return, :func:`fold_tax_unit_returns` to a
  producer's tax unit (its filers, then each dependent), and
  :func:`with_schedule_d_fold` to the people a tax projection is about to
  price.
- ``Concepts.FARM_RENT_INCOME`` is Schedule E line 40, net farm rental income
  or loss from Form 4835. It is signed and apart from Part I rents
  (``RENTAL_INCOME``, line 26); docs/case-farm-rent-income.md says where each
  engine counts it.

Where the amounts flow on the 2025 return (each engine must follow them):
line 3b and line 7a both enter total income (the Social Security Benefits
Worksheet, line 3, combines "lines 1z, 2b, 3b, 4b, 5b, 7a, and 8");
the Qualified Dividends and Capital Gain Tax Worksheet takes line 3a on its
line 2 and, on a return without Schedule D, line 7a on its line 3; and the EIC
investment income (Pub. 596 Worksheet 1) takes line 3b on its line 3,
line 7a (a loss entered as zero) on its line 5, and Schedule E lines 26 and 40
on its lines 11 (net income) and 12 (losses), which line 13 combines and floors
at zero.

Dividends and distributions are never negative: they are payments that Form
1099-DIV reports.
The normalization below makes every engine price a Case that violates the
line 3a / line 3b relation (qualified above ordinary, which some legacy rows
carry) identically: it floors qualified dividends at zero and never lets
ordinary dividends fall short of the qualified part.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, MutableMapping
from dataclasses import dataclass, replace
import math
from typing import Any

from .case import Concepts, Entity


@dataclass(frozen=True)
class Dividends:
    """Form 1040 lines 3b (``ordinary``) and 3a (``qualified``)."""

    ordinary: float = 0.0
    qualified: float = 0.0

    @property
    def non_qualified(self) -> float:
        """Ordinary dividends that are not qualified (line 3b less line 3a)."""

        return self.ordinary - self.qualified

    def __add__(self, other: "Dividends") -> "Dividends":
        return Dividends(
            ordinary=self.ordinary + other.ordinary,
            qualified=self.qualified + other.qualified,
        )


def person_dividends(person: Entity | Mapping[str, Any]) -> Dividends:
    """One person's line 3b / line 3a pair, normalized as the module states."""

    qualified = max(0.0, _fact(person, Concepts.QUALIFIED_DIVIDEND_INCOME))
    ordinary = max(qualified, _fact(person, Concepts.DIVIDEND_INCOME))
    return Dividends(ordinary=ordinary, qualified=qualified)


def sum_dividends(people: Iterable[Entity | Mapping[str, Any]]) -> Dividends:
    total = Dividends()
    for person in people:
        total = total + person_dividends(person)
    return total


def person_non_schedule_d_capital_gain_distributions(
    person: Entity | Mapping[str, Any],
) -> float:
    """One person's line 7a capital gain distributions (no Schedule D)."""

    return max(
        0.0,
        _fact(person, Concepts.NON_SCHEDULE_D_CAPITAL_GAIN_DISTRIBUTIONS),
    )


def sum_non_schedule_d_capital_gain_distributions(
    people: Iterable[Entity | Mapping[str, Any]],
) -> float:
    return sum(person_non_schedule_d_capital_gain_distributions(p) for p in people)


def sum_schedule_d_gains(
    people: Iterable[Entity | Mapping[str, Any]],
) -> tuple[float, float]:
    """The people's Schedule D net short- and long-term gain or loss, without
    line 7a. A gain that is not finite raises ``ValueError``."""

    people = list(people)
    return (
        sum(_fact(person, Concepts.SHORT_TERM_CAPITAL_GAINS) for person in people),
        sum(_fact(person, Concepts.LONG_TERM_CAPITAL_GAINS) for person in people),
    )


def person_capital_gains_for_gross_income(person: Entity | Mapping[str, Any]) -> float:
    """Gains for the qualifying-relative gross income test, 26 USC 152(d)(1)(B).

    Read the original Case facts before the Schedule D fold. Count each
    positive holding-period amount and distributions separately. A long-term
    loss is a deduction and cannot cancel a distribution for this test.

    If the producer already folded the return, line 15 includes line 13.
    Count at least line 13, even when the net long-term amount is a loss.
    """
    return (
        max(0.0, _fact(person, Concepts.SHORT_TERM_CAPITAL_GAINS))
        + max(
            0.0,
            _fact(person, Concepts.LONG_TERM_CAPITAL_GAINS),
            _fact(person, Concepts.SCHEDULE_D_CAPITAL_GAIN_DISTRIBUTIONS),
        )
        + person_non_schedule_d_capital_gain_distributions(person)
    )


def person_farm_rent(person: Entity | Mapping[str, Any]) -> float:
    """One person's Schedule E line 40 net farm rent, signed. An amount that is
    not finite raises ``ValueError``."""

    return _fact(person, Concepts.FARM_RENT_INCOME)


def sum_farm_rent(people: Iterable[Entity | Mapping[str, Any]]) -> float:
    return sum(person_farm_rent(person) for person in people)


def normalized_investment_income_facts(facts: Mapping[str, Any]) -> dict[str, Any]:
    """A copy of person facts with the dividend and line 7a facts normalized.

    For projections that read facts by concept id (the Axiom benefit
    mapping), so they see exactly the amounts the tax projections see.
    Facts that are absent stay absent.
    """

    normalized = dict(facts)
    if Concepts.DIVIDEND_INCOME in facts or Concepts.QUALIFIED_DIVIDEND_INCOME in facts:
        dividends = person_dividends(facts)
        normalized[Concepts.DIVIDEND_INCOME] = dividends.ordinary
        normalized[Concepts.QUALIFIED_DIVIDEND_INCOME] = dividends.qualified
    if Concepts.NON_SCHEDULE_D_CAPITAL_GAIN_DISTRIBUTIONS in facts:
        normalized[Concepts.NON_SCHEDULE_D_CAPITAL_GAIN_DISTRIBUTIONS] = (
            person_non_schedule_d_capital_gain_distributions(facts)
        )
    return normalized


def fold_capital_gain_distributions_into_schedule_d(
    members: Iterable[MutableMapping[str, Any]],
) -> int:
    """Move one return's line 7a distributions onto Schedule D when it files one.

    ``members`` are the mutable fact mappings of the people on one return:
    the filers (head and spouse) of a tax unit, or one dependent, whose
    capital gains belong on the dependent's own return. When any of them
    carries a Schedule D amount (a nonzero short- or long-term capital gain
    or loss), Exception 1 does not apply, so this adds each member's capital
    gain distributions to that member's long-term capital gains
    (26 USC 852(b)(3)(B)) and removes the no-Schedule-D fact. Returns the
    number of members whose distributions it moved.
    """

    members = list(members)
    # A list, so that it reads every gain: one that is not finite always raises.
    schedule_d_amounts = [
        _fact(member, concept)
        for member in members
        for concept in (
            Concepts.SHORT_TERM_CAPITAL_GAINS,
            Concepts.LONG_TERM_CAPITAL_GAINS,
        )
    ]
    if not any(schedule_d_amounts):
        return 0
    folded = 0
    for member in members:
        distributions = person_non_schedule_d_capital_gain_distributions(member)
        member.pop(Concepts.NON_SCHEDULE_D_CAPITAL_GAIN_DISTRIBUTIONS, None)
        if not distributions:
            continue
        long_term = _fact(member, Concepts.LONG_TERM_CAPITAL_GAINS)
        if long_term < 0:
            # A producer may fold the Case before any projection sees it.
            # Preserve line 13 when line 15 would hide part of it from §152.
            member[Concepts.SCHEDULE_D_CAPITAL_GAIN_DISTRIBUTIONS] = distributions
        member[Concepts.LONG_TERM_CAPITAL_GAINS] = long_term + distributions
        folded += 1
    return folded


def fold_tax_unit_returns(
    filers: Iterable[MutableMapping[str, Any]],
    others: Iterable[MutableMapping[str, Any]],
) -> int:
    """Fold a tax unit return by return: the filers together, then each
    other member alone. Returns the number of members folded."""

    folded = fold_capital_gain_distributions_into_schedule_d(filers)
    for member in others:
        folded += fold_capital_gain_distributions_into_schedule_d([member])
    return folded


def with_schedule_d_fold(
    people: Iterable[Entity],
    *returns: Iterable[Entity | None],
) -> list[Entity]:
    """A Case's people with line 7a folded onto Schedule D, per return.

    The PolicyEngine, Axiom and Tax-Calculator projections start from this
    list, so they all fold a Case whose filers carry both line 7a and
    Schedule D amounts (which Exception 1 rules out) the same way. TAXSIM has
    one long-term column for both and needs no fold. Each of ``returns`` is
    one return's filers, the head and spouse among ``people`` (it skips
    ``None`` entries); a household Case has one per tax unit. Everyone else
    files alone. It returns the entities as they are when it folds nothing.
    """

    people = list(people)
    facts = [dict(person.facts) for person in people]
    filings = [
        {id(person) for person in filers if person is not None} for filers in returns
    ]
    filers_ids = {person_id for filing in filings for person_id in filing}
    filings += [{id(person)} for person in people if id(person) not in filers_ids]
    folded = sum(
        fold_capital_gain_distributions_into_schedule_d(
            [f for person, f in zip(people, facts, strict=True) if id(person) in filing]
        )
        for filing in filings
    )
    if not folded:
        return people
    return [
        replace(person, facts=person_facts)
        for person, person_facts in zip(people, facts, strict=True)
    ]


def schedule_d_by_person(
    people: list[Entity], filers: Iterable[Entity | None]
) -> dict[str, Entity]:
    """Fold each return for tax inputs, keeping the original people for §152."""
    return {
        person.entity_id: person for person in with_schedule_d_fold(people, filers)
    }


def _fact(person: Entity | Mapping[str, Any], concept: str) -> float:
    if isinstance(person, Entity):
        raw = person.fact(concept, 0)
    else:
        raw = person.get(concept, 0)
    if raw in (None, ""):
        return 0.0
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError(f"Case fact {concept} must be finite, got {raw!r}")
    return value
