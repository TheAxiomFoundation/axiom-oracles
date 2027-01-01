"""Worked cases of eight Social Security entries in rulespec-us's source-conflict register.

Each of these eight entries records the readings of a disputed rule and an invented case that shows
what the difference is worth. The register asks for a test that computes the amount. These are the
tests. Each one works out the same case under the competing readings, by hand, from the rules that its
comments name. The people and amounts are invented.

These tests work out the amounts that the competing readings give. They don't check a program: no rule
in rulespec-us computes these results yet. For four of the eight entries the register's own reading is
a refusal, and the tests don't check that either. Two more Social Security entries have no test here,
because the register gives no invented case with an amount for them.

A reduction for age goes up to the next 10 cents and a benefit down, the rule for months after
May 1982 (POMS RS 00601.020). The case of 1973 comes out in whole dollars either way. The amounts
stand before the last step, in which a monthly benefit goes down to whole dollars (same section).

The test of a month of hardship belongs to another entry, on student loans. It works out whether the
month counts, not an amount, and it doesn't check a program either.

Two more tests, of a payment above the amount that is due, belong to entries on student loans too.
They work out amounts and don't check a program.
"""

from fractions import Fraction
from math import ceil, floor, trunc

DIME = Fraction(1, 10)


def money(text):
    """An amount in dollars, exactly."""
    return Fraction(text)


def down_to_dime(amount):
    return floor(amount / DIME) * DIME


def up_to_dime(amount):
    return ceil(amount / DIME) * DIME


def after_age_reduction(benefit, share):
    """The benefit less the part `share` of it, which is rounded up."""
    return down_to_dime(benefit - up_to_dime(benefit * share))


def spouse_reduction(months):
    """25/36 of 1 percent for each of the first 36 months, then 5/12 of 1 percent (20 CFR 404.410(b))."""
    return Fraction(25, 3600) * min(months, 36) + Fraction(5, 1200) * max(
        months - 36, 0
    )


def widow_reduction(months, months_from_60_to_full_age):
    """28.5 percent, spread evenly over the months from 60 to full retirement age (POMS RS 00615.301)."""
    return Fraction(285, 1000) * Fraction(months, months_from_60_to_full_age)


def test_a_loss_from_self_employment_rounded_down_or_cut():
    # Full retirement age comes in June, so five months count. The loss of $13 is spread over twelve.
    loss, months_before = -13, 5
    wages_over_the_exempt_amount = 13
    january_rate = 600

    def january_check(whole_dollars):
        monthly_share = whole_dollars(Fraction(loss, 12))
        over = wages_over_the_exempt_amount + monthly_share * months_before
        # One dollar for every three over the exempt amount, in whole dollars (POMS RS 02501.080B.2).
        return january_rate - floor(Fraction(over, 3))

    assert january_check(floor) == 599
    assert january_check(trunc) == 598
    assert january_check(floor) - january_check(trunc) == money("1.00")


def test_months_of_retirement_benefits_beside_disability_benefits():
    wages, exempt_amount_2026 = 45_000, 24_480
    monthly_benefit, june_to_december = 600, 7
    # One dollar for every two over the exempt amount (20 CFR 404.430(b)).
    excess = Fraction(wages - exempt_amount_2026, 2)

    def withheld(months_that_can_be_charged):
        return min(excess, monthly_benefit * months_that_can_be_charged)

    # The regulation: none of the seven is a non-service month, so all can be charged.
    under_the_regulation = withheld(june_to_december)
    # The manual: all seven are non-service months, so none can be charged.
    under_the_manual = withheld(0)

    assert under_the_regulation == 4_200
    assert under_the_manual == 0
    assert under_the_regulation - under_the_manual == money("4200.00")


def test_own_earnings_of_a_child_or_widow_exempt_by_age():
    earnings_over_the_exempt_amount, monthly_benefit = 1_200, 200
    # One dollar for every two over the exempt amount (20 CFR 404.430(b)).
    excess = Fraction(earnings_over_the_exempt_amount, 2)

    under_the_regulation = min(excess, 12 * monthly_benefit)
    under_the_age_clauses = 0

    assert under_the_regulation == 600
    assert under_the_regulation - under_the_age_clauses == money("600.00")


def test_a_widow_born_in_1911_with_full_retirement_age_65_or_62():
    primary_insurance_amount = money("1000")
    # Born January 2, 1911, she is 62 in January 1973, the month she claims.
    age_at_claim = 62

    def monthly_benefit(full_retirement_age):
        months = 12 * (full_retirement_age - age_at_claim)
        share = widow_reduction(months, 12 * (full_retirement_age - 60))
        return after_age_reduction(primary_insurance_amount, share)

    assert monthly_benefit(65) == 829
    assert monthly_benefit(62) == 1_000
    assert monthly_benefit(62) - monthly_benefit(65) == money("171.00")


def test_a_widows_months_with_a_child_in_care_credited_or_not():
    primary_insurance_amount = money("1000")
    # She claims at 64 with full retirement age 67. Six months had a child in her care. Her benefit
    # was never raised to the mother's rate in them.
    months, months_from_60, child_in_care = 36, 84, 6

    def monthly_benefit(credited):
        share = widow_reduction(months - credited, months_from_60)
        return after_age_reduction(primary_insurance_amount, share)

    assert monthly_benefit(child_in_care) == money("898.20")
    assert monthly_benefit(0) == money("877.80")
    assert monthly_benefit(child_in_care) - monthly_benefit(0) == money("20.40")


def test_a_spouse_entitled_again_with_or_without_the_month_between():
    unreduced = money("650")
    # Born January 2, 1960: 62 in January 2022, full retirement age 67. February 2022 had no entitlement.
    months, without_entitlement = 60, 1

    original_months_kept = after_age_reduction(unreduced, spouse_reduction(months))
    month_removed = after_age_reduction(
        unreduced, spouse_reduction(months - without_entitlement)
    )

    assert original_months_kept == money("422.50")
    assert month_removed == money("425.20")
    assert month_removed - original_months_kept == money("2.70")


def test_a_family_maximum_after_a_spouse_falls_to_zero():
    primary_insurance_amount, family_maximum, own_benefit = (
        money("500"),
        money("750"),
        money("64"),
    )
    age_reduction_term, before_age_amount = money("20.90"), money("19.30")
    children = 2
    for_the_family = family_maximum - primary_insurance_amount

    # Both amounts follow from the case: a third of $250 for the spouse, 36 reduction months.
    spouse = down_to_dime(for_the_family / 3)
    assert up_to_dime(spouse * spouse_reduction(36)) == age_reduction_term
    assert spouse - own_benefit == before_age_amount
    assert (
        before_age_amount < age_reduction_term
    )  # zero only after the reduction for age

    def children_and_total(counted_for_the_spouse):
        child = down_to_dime((for_the_family - counted_for_the_spouse) / children)
        return child, primary_insurance_amount + children * child

    disregarded = children_and_total(0)
    age_reduction_counted = children_and_total(age_reduction_term)
    before_age_amount_counted = children_and_total(before_age_amount)

    assert disregarded == (125, 750)
    assert age_reduction_counted == (money("114.50"), 729)
    assert before_age_amount_counted == (money("115.30"), money("730.60"))
    assert disregarded[1] - age_reduction_counted[1] == money("21.00")


def test_a_family_total_that_falls_after_a_spouse_joins():
    # A retired worker with two children. In January a spouse aged 62 joins, 60 months early.
    november_pia, november_maximum = money("1000"), money("1500")
    increase = Fraction(1025, 1000)
    children = 2

    def total(pia, maximum, with_spouse):
        people = children + with_spouse
        each = down_to_dime(min((maximum - pia) / people, pia / 2))
        spouse = after_age_reduction(each, spouse_reduction(60)) if with_spouse else 0
        return pia + children * each + spouse

    pia, maximum = (
        down_to_dime(november_pia * increase),
        down_to_dime(november_maximum * increase),
    )
    november = total(november_pia, november_maximum, with_spouse=0)
    december = total(pia, maximum, with_spouse=0)
    january = total(pia, maximum, with_spouse=1)

    assert november == money("1500.00")
    # The increase itself doesn't lower the total, so SSA's reading doesn't protect November's.
    assert december > november
    ssa_reading = january
    # "Any such subsequent month": January may not fall below November.
    literal_reading = max(january, november)

    assert ssa_reading == money("1477.60")
    assert literal_reading == money("1500.00")
    assert literal_reading - ssa_reading == money("22.40")


def test_a_month_of_hardship_after_three_years_of_deferment():
    # 20 U.S.C. 1087e(q)(1)(F)(vi) counts "a month when the borrower did not make a payment because
    # the borrower was in deferment under subsection (f)(2)(B) or due to an economic hardship described
    # in subsection (f)(2)(D)". Subsection (f)(2)(D) gives a deferment "subject to paragraph (7), not in
    # excess of 3 years during which the Secretary determines" that the borrower has an economic hardship.
    # Paragraph (7) rules that deferment out for a loan made on or after July 1, 2027. This borrower's
    # loan is older.
    longest_deferment = 3 * 12
    # The hardship began in month 1 and lasts. The borrower was in deferment for it in months 1 to 36,
    # the longest there is, and has paid nothing in any month because of it.
    last_month_within, month_after = 36, 37

    def limits_apply(month):
        """The hardship "described in" (f)(2)(D) is one within its limits: 3 years, then no longer."""
        return month <= longest_deferment

    def hardship_alone(month):
        """Clause (vi) asks for the hardship, not for a deferment, so the 3 years don't matter."""
        return True

    def register_reading(month, stated_by_the_caller):
        """The register takes no side: the month counts if the caller states that it is such a month."""
        return stated_by_the_caller

    # Within three years nothing depends on the question.
    assert limits_apply(last_month_within) and hardship_alone(last_month_within)
    # The month after them counts under one reading and not under the other.
    assert limits_apply(month_after) is False
    assert hardship_alone(month_after) is True
    # Under the register's reading the answer is what the caller states, either way.
    assert register_reading(month_after, stated_by_the_caller=False) is False
    assert register_reading(month_after, stated_by_the_caller=True) is True


def test_a_payment_above_the_applicable_monthly_payment_and_its_order():
    # 20 U.S.C. 1087e(q)(1)(A) lets a borrower repay "an amount that exceeds" the applicable monthly
    # payment. Subparagraph (B) says how "the borrower's applicable monthly payment" is applied: "first
    # toward interest due on each such loan, next toward any fees due on each loan, and then toward the
    # principal of each loan". It doesn't mention the excess.
    # The borrower has one loan. The applicable payment covers the month's interest, so the subsidy for
    # unpaid interest in paragraph (2)(A) plays no part.
    applicable_payment, paid = 100, 160
    interest_due, fees_due, principal = 80, 30, 1_000

    def in_order(amount):
        """What the order in (B) gives to interest, to fees and to principal."""
        interest = min(amount, interest_due)
        fees = min(amount - interest, fees_due)
        return interest, fees, min(amount - interest - fees, principal)

    def applicable_amount_only():
        """The order covers the payment up to the applicable amount. It leaves the excess open."""
        return in_order(min(paid, applicable_payment))

    def entire_payment():
        """The order covers all that is paid."""
        return in_order(paid)

    def register_reading(amount_stated_by_the_caller):
        """The register takes no side: the order covers the amount that the caller states."""
        return in_order(amount_stated_by_the_caller)

    assert applicable_amount_only() == (80, 20, 0)
    assert entire_payment() == (80, 30, 50)
    # Under the register's reading the caller's amount decides, either way.
    assert register_reading(applicable_payment) == (80, 20, 0)
    assert register_reading(paid) == (80, 30, 50)


def test_a_payment_above_the_required_amount_and_the_reduction_of_principal():
    # 20 U.S.C. 1087e(q)(2)(B) reduces the principal, in a month in which the payment itself reduces it
    # "by less than $50", by "the lesser of" $50 and "the total amount paid by the borrower for such month
    # pursuant to paragraph (1)(A)", minus the part of that total that is applied to principal. Paragraph
    # (1)(A) sets the amount owed and lets the borrower repay more. It doesn't say if the excess is paid
    # "pursuant to" it.
    required, paid = 40, 70
    # The payment is on time, and the borrower isn't in deferment or forbearance. Interest of $30 and no
    # fees are due. Of the required $40, paragraph (1)(B) puts $30 toward the interest and $10 toward
    # principal. The $30 above it goes to principal too. That is a fact of this case, because the law
    # doesn't say where an excess goes. So principal falls by $40.
    to_interest = 30
    assert paid - to_interest < 50

    def reduction(total_paid):
        """One total for both clauses: the total paid, and the part of the same total for principal."""
        return min(50, total_paid) - (total_paid - to_interest)

    def include_excess():
        return reduction(paid)

    def exclude_excess():
        return reduction(min(paid, required))

    def register_reading(excess_counts):
        """The register takes no side: the caller states whether the excess counts, once for both clauses."""
        return reduction(paid if excess_counts else required)

    # $50 less $40, and $40 less $10.
    assert include_excess() == 10
    assert exclude_excess() == 30
    # Under the register's reading the caller's statement decides, either way.
    assert register_reading(excess_counts=True) == 10
    assert register_reading(excess_counts=False) == 30
