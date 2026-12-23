# Farm rental income on the Case surface

`Concepts.FARM_RENT_INCOME` is Schedule E (Form 1040) line 40: net farm rental
income or (loss) from Form 4835, per person, signed. This page records how
each tax engine receives it, the decisions the Axiom federal oracle bridge
makes where the law turns on facts the Case does not carry, and the known
departures between engines. It closes axiom-oracles#566.

Every quotation was extracted on 2026-10-10 from the source named beside it.
IRS forms, instructions and publications are the 2025 revisions on irs.gov;
statute text is from law.cornell.edu (its §199A text includes the Pub. L.
119-21 amendments); regulations are from eCFR. Statements about the code
describe it as of 2026-12-23; a figure measured earlier carries its date.

## Where the amount sits on the return

- Form 4835 (2025), header: "Farm Rental Income and Expenses (Crop and
  Livestock Shares (Not Cash) Received by Landowner (or Sub-Lessor)) (Income
  Not Subject to Self-Employment Tax)".
- Form 4835 line 32: "Net farm rental income or (loss). Subtract line 31 from
  line 7. If the result is income, enter it here and on Schedule E (Form
  1040), line 40. If the result is a loss, you must go to line 34." Line 34c:
  "enter the deductible loss here and on Schedule E (Form 1040), line 40."
- Schedule E (2025), line 41: "Total income or (loss). Combine lines 26, 32,
  37, 39, and 40. Enter the result here and on Schedule 1 (Form 1040), line
  5".

The data source is the Microcosm `farm_rent_income` column, built from PUF
`E27200` ("Sch E: Farm rent net income or loss"). The pinned Microcosm US 2024
artifact has 1,065 person rows with a nonzero amount, 320 of them negative
(counted 2026-09-27, per axiom-oracles#566).

## What each engine receives

| Engine | Input | Reaches |
|---|---|---|
| Axiom bridge | `person_farm_rent_income` (every person) | For filers: gross income (positive part), the §461(l) business income and loss sums, QBI, Pub. 596 Worksheet 1 lines 11-13, the §1411 rents input, and the Colorado withholding proxy. For a dependent: only the head-of-household gross-income test |
| PolicyEngine-US | `farm_rent_income` | Gross income, `loss_ald`, QBI. Not `eitc_relevant_investment_income` and not `net_investment_income` (see departures) |
| TAXSIM | `otherprop` (head + spouse) | AGI and EITC investment income. No QBID |
| Tax-Calculator | `e02000 +=`, `e27200 =` (head + spouse) | AGI and EITC investment income through `e02000`; QBI through `e27200` |

A dependent's Schedule E is on the dependent's own return. On the bridge, one
rule (`person_filer_farm_rent_income`) zeroes a dependent's amount, and every
computed leg reads farm rent through it. The projections read the amount
through `person_farm_rent` and `sum_farm_rent`
(`axiom_oracles/core/investment_income.py`), beside the dividend and line 7a
readers of `docs/case-investment-income.md`; an amount that is not finite
stops all four.

The Microcosm loader (`populations/populace_us.py`) carries the fact on
**tax-unit** Cases only. `farm_rent_income` is an input in PolicyEngine-US,
with no formula, so PolicyEngine returns zeros for a dataset that does not
store it. The tax-unit loader and the state-tax campaign's TAXSIM leg
(`bridges/state_tax_populace_runner.py`) therefore stop when the dataset
stores no `farm_rent_income` column, and the household loader, which never
reads it, does not ask for it.

Household Cases feed the benefit lanes. The pinned PolicyEngine counts farm
rent there (Medicaid MAGI through AGI; the unearned income lists of the TX, IL
and SC TANF programs and of Illinois AABD and HBWD; HUD annual income in
1.764.6), and its `main` adds more, SNAP among them. The Axiom benefit
encodings do not read it yet (axiom-oracles#610).

## Decision 1: farm rent is qualified business income

**The law.** 26 USC 199A(c)(1): "The term “qualified business income” means,
for any taxable year, the net amount of qualified items of income, gain,
deduction, and loss with respect to any qualified trade or business of the
taxpayer." The exclusions in 199A(c)(3)(B) are capital gains and losses,
dividends, interest "other than interest income which is properly allocable
to a trade or business", certain section 954(c)(1) items, and annuities not
received in connection with the trade or business. Rents are not among them.
So the question is whether the rental is a trade or business:

- 26 CFR 1.199A-1(b)(14): "Trade or business means a trade or business that
  is a trade or business under section 162 (a section 162 trade or business)
  other than the trade or business of performing services as an employee. In
  addition, rental or licensing of tangible or intangible property (rental
  activity) that does not rise to the level of a section 162 trade or business
  is nevertheless treated as a trade or business for purposes of section 199A,
  if the property is rented or licensed to a trade or business conducted by
  the individual or an RPE which is commonly controlled under §
  1.199A-4(b)(1)(i) [...]".
- Instructions for Form 8995 (2025): "an activity qualifies as a trade or
  business if your primary purpose for engaging in the activity is for income
  or profit and you’re involved in the activity with continuity and
  regularity"; "Material participation under section 469 isn’t required to
  qualify for the QBI deduction"; "The ownership and rental of real property
  may constitute a trade or business if it meets the standard described
  above."
- Rev. Proc. 2019-38 gives a safe harbor for a "rental real estate
  enterprise", which needs "250 or more hours of rental services" in the year
  (or, once the enterprise is four years old, "in any three of the five
  consecutive taxable years") and leaves out "Real estate rented or leased
  under a triple net lease". It does
  not decide the question here: the Case carries no hours, and the Form 8995
  instructions add that rental real estate outside the safe harbor "may still
  be treated as a trade or business for purposes of the QBI deduction if it’s
  a section 162 trade or business."
- For crop shares specifically, Treasury's closest statement is 26 CFR
  1.175-3: "For the purpose of section 175, a taxpayer who receives a rental
  (either in cash or in kind) which is based upon farm production is engaged
  in the business of farming. However, a taxpayer who receives a fixed rental
  (without reference to production) is engaged in the business of farming
  only if he participates to a material extent in the operation or management
  of the farm." Pub. 225 (2025) repeats it under conservation expenses. It is
  written for section 175, so it does not settle section 199A, but Form 4835
  covers only production-based rent ("Crop and Livestock Shares (Not Cash)").

**What the sources do not say.** No IRS form, instruction, publication or FAQ
read here, and nothing in the T.D. 9847 preamble, says Form 4835 income is, or
is not, QBI as such. The 2025 Schedule E instructions say only, in a tip
before line 1a, that "Income you report on Schedule E may be qualified
business income and entitle you to a deduction", and they have no
instructions for line 40. Form 4835 and its instructions do not mention the
QBI deduction.

**The decision.** Whether one landowner's rental is a section 162 trade or
business depends on facts the Case does not carry (the lease terms, the
landowner's continuity and regularity, whether the tenant is a commonly
controlled business). The bridge therefore needs a convention, and it uses the
one it already applies to Schedule E Part I rents: the rent is QBI, netted
over the head and spouse with their other business income ("the net amount",
199A(c)(1)). PolicyEngine-US (`farm_rent_income_would_be_qualified` defaults to
true) and Tax-Calculator (`e27200` is in `qbinc`) count it too. TAXSIM's
`otherprop` is "rent not eligible for QBI deduction", so its leg grants none.

**The $400 minimum does not count farm rent.** 26 USC 199A(i) raises the
deduction to $400 for a taxpayer "whose aggregate qualified business income
with respect to all active qualified trades or businesses ... is at least
$1,000", and 199A(i)(2)(B) defines active as "any qualified trade or business
of the taxpayer in which the taxpayer materially participates (within the
meaning of section 469(h))". Here the form itself is evidence: Form 4835 is
for a landowner who "did not materially participate (for self-employment tax
purposes) in the operation or management of the farm". That is the section
1402(a)(1) test and not section 469(h), and 469(h)(3) ("Treatment of certain
retired individuals and surviving spouses") treats some landowners as
materially participating "in any farming activity", so some Form 4835 filers
are active. But on the form's own terms the typical filer is not, so the
bridge tests the $1,000 floor on an amount without farm rent
(`active_qualified_business_income`). Schedule C income and Part I rents stay
in that amount, as before; for a unit with no farm rent it equals QBI and
nothing changes. Two readings are built in:

- "Aggregate" nets the filers' active items, so one spouse's active loss
  reduces the other's active income. A farm loss is not an active item and
  does not reduce the amount.
- Part I rents count as active, although 199A(i)(2)(B) asks for material
  participation there too. The Case has no fact on either, and Schedule E Part
  I, unlike Form 4835, says nothing about it. PolicyEngine's source notes that
  the draft instructions for the 2026 Form 8995 leave out all income that is
  passive under section 469, "which most rental income is"; recheck this when
  the IRS publishes the final instructions.

PolicyEngine-US adopted the same split on its `main` in
PolicyEngine/policyengine-us#12786 (2026-12-22).

## Decision 2: income and loss enter §461(l) as trade-or-business amounts

26 USC 461(l)(3)(A) measures "the aggregate deductions of the taxpayer for
the taxable year which are attributable to trades or businesses of such
taxpayer" against "the aggregate gross income or gain of such taxpayer for
the taxable year which is attributable to such trades or businesses, plus"
the threshold. Form 461 (2025) line 5 is "Enter amount from Schedule 1 (Form
1040), line 5", and lines 10 and 11 take back out "income or gain" and
"losses or deductions" that are "not attributable to a trade or business".

Having treated the farm rental as a trade or business for QBI, the bridge
treats it the same way here, as it does Part I rents and as PolicyEngine's
`loss_ald` does:

- the positive part is a gross-income leaf and counts as business gross
  income, so it raises the loss allowance;
- the loss is deducted above the line inside the limited business-loss sum.

One source cuts the other way and does not explain itself. The 2025 Schedule
E instructions' reminder reads "If you report a loss on line 26, 32, 37, or
39 of your Schedule E (Form 1040), you may be subject to a business loss
limitation", which leaves out line 40, while their general instructions say
the rules "apply to losses from all noncorporate trades or businesses" and
Form 461 line 5 takes Schedule 1 line 5 in full. The treatment only matters
for a farm rental loss large enough to reach the threshold.

Not modeled: the passive loss rules. Form 4835 says "Use this form only if
the activity was a rental activity for purposes of the passive activity loss
limitations", line 34c is the loss after Form 8582, and Pub. 225 says "any
loss from these activities may be subject to the limits under the passive
loss rules." No engine on the Case surface applies section 469 to rents.

The bridge's 2026 threshold is 256,000 (512,000 joint), from Rev. Proc.
2025-32 section 4.31 (axiom-oracles#611). The pinned PolicyEngine still
applies 305,000 (610,000 joint).

## Decision 3: farm rent is passive income in the EITC investment-income test

Pub. 596 (2025) Worksheet 1: "11. Enter the total of any net income from
passive activities (such as income included on Schedule E, line 26, 29a (col.
(h)), 34a (col. (d)), or 40; or an ordinary gain on Form 4797, line 10)";
"12. Enter the total of any losses from passive activities (such as losses
included on Schedule E, line 26, 29b (col. (g)), 34b (col. (c)), or 40 ...)";
"13. Combine the amounts on lines 11 and 12 of this worksheet. (If the result
is less than zero, enter -0-.)"

The filers' farm rent is added to their Part I rents before the line 13
floor, so a loss on one offsets income on the other and a net loss never
offsets interest, dividends or capital gains.

26 USC 32(i)(2) lists rents "not derived in the ordinary course of a trade or
business" in (C) and net passive income in (E), as separate items. The bridge
follows the worksheet, which puts both on lines 11 to 13 and nets them there.

One function, `_eitc_relevant_investment_income` in
`adapters/axiom/tax_projection.py`, adds up the whole worksheet, and each
amount enters once:

| Worksheet 1 | Case amounts | Tax-Calculator | TAXSIM |
|---|---|---|---|
| Lines 1 and 2, interest | taxable and tax-exempt interest | `e00300`, `e00400` | `intrec` (no column for tax-exempt interest) |
| Line 3, dividends | line 3b, which already holds the qualified part | `e00600` | `dividends` (qualified) and `otherprop` (the rest) |
| Lines 5 to 7, capital gain | Schedule D net gain plus line 7a | `p22250`, `p23250`, `e01100` | `stcg`, `ltcg` |
| Lines 11 to 13, passive | Part I rents plus farm rent | `e02000`, which holds `e27200` | `otherprop` |

`test_every_engine_gets_each_worksheet_1_amount_once` checks the sums on one
return that has them all.

## Decision 4: farm rent is net investment income

Instructions for Form 8960 (2025), line 4a: "Enter the following amount from
your properly completed return. • Schedule 1 (Form 1040), line 3. • Schedule
1 (Form 1040), line 5. • Schedule 1 (Form 1040), line 6." And: "Farm income
from a passive activity is subject to the tax under section 1411(c)(2)."
26 USC 469(c)(2): "Except as provided in paragraph (7), the term “passive
activity” includes any rental activity." (Paragraph (7) is "Special rules
for taxpayers in real property business".)

The projection adds the filers' farm rent to the section 1411 rents input.
This has no effect today: `us:statutes/26/1411` is stripped from every
composition (`_tax_oracle_imports_for_concepts` in `axiom_oracles/cli.py`).
Not modeled: Form 8960 line 4b adjustments, including rental income
recharacterized as nonpassive and the 469(c)(7) exception.

## The dependent gross-income test is an approximation

The Axiom and Tax-Calculator projections apply 26 USC 152(d)(1)(B) themselves
when they decide head of household: the gross income of a dependent who is no
longer a qualifying child must be "less than the exemption amount", $5,300 for
2026 (Rev. Proc. 2025-32 section 4.23). Both count the positive part of the
dependent's farm rent, as they do for Part I rents. Pub. 501 (2025): "Gross
receipts from rental property are gross income. Don’t deduct taxes, repairs, or
other expenses to determine the gross income from rental property." The Case
carries only the net amount, so the positive net amount stands in for gross
rents. It understates them, and a dependent with a net loss can have gross
rents over the limit.

## Known departures

| Departure | Side | Record |
|---|---|---|
| The pinned PolicyEngine leaves farm rent out of the EITC investment-income test, so its credit survives above $12,200 | pinned PolicyEngine | PolicyEngine/policyengine-us#9635, fixed on its `main` by #9889 (2026-10-12); Axiom encoding debt TheAxiomFoundation/rulespec-us#1416 |
| The pinned PolicyEngine leaves farm rent out of net investment income | pinned PolicyEngine | PolicyEngine/policyengine-us#10075, fixed on `main` by #10076 (2026-11-05); moot on the Axiom lanes while §1411 is stripped |
| The pinned PolicyEngine counts a dependent's amounts on the filers' return: a dependent's farm rent adds to the filers' QBID, and `loss_ald` sums a dependent's loss and positive income | pinned PolicyEngine | PolicyEngine/policyengine-us#9646, fixed on `main` by #9647, and #9574 (2026-09-28) for the QBID |
| The pinned PolicyEngine floors each person's QBI at zero before summing; the bridge, Tax-Calculator and PolicyEngine `main` net the head's and spouse's amounts. Joint, farm rent +5,000 and −2,000: pinned PolicyEngine QBID 1,000, the others 600 | pinned PolicyEngine | PolicyEngine/policyengine-us#9574; axiom-oracles#618 made the same fix in the bridge |
| The pinned PolicyEngine and Tax-Calculator test the $400 minimum against all QBI; the bridge leaves farm rent out of the active amount. Single, farm rent 17,500 only: bridge QBID 280, the other two 400 | convention (Decision 1) | this page; PolicyEngine `main` leaves farm rent out too since #12786 (2026-12-22) |
| The pinned PolicyEngine applies a 2026 §461(l) threshold of 305,000; the bridge and Tax-Calculator apply the 256,000 of Rev. Proc. 2025-32 section 4.31 | pinned PolicyEngine | axiom-oracles#611 made the bridge's change |
| TAXSIM grants no QBID on `otherprop` | TAXSIM | `docs/taxsim-oracle-playbook.md`, "no rental in the QBI base" |
| TAXSIM reduces the childless EITC dollar for dollar above the investment-income limit instead of denying it | TAXSIM | disposition class `taxsim-2026-eitc-investment-limit-vintage` |
| TAXSIM cannot floor Worksheet 1 line 13 on its own: `otherprop` is one column for Part I rents, farm rent and non-qualified dividends, so a rental or farm loss offsets those dividends in its investment-income test. Non-qualified dividends 13,000 and a farm loss of 1,000: `otherprop` 12,000, Worksheet 1 13,000 | TAXSIM | this page and `docs/taxsim-oracle-playbook.md`; read from the projection, not measured |
| TAXSIM pays no EITC when AGI falls below zero, as a farm loss can make it | TAXSIM | axiom-oracles#692; [Suite A/B](#suite-ab-october-2026), unit 111331 |
| TAXSIM can report a standard deduction of 0 and deduct a smaller itemized amount | TAXSIM | axiom-oracles#689 |

"Pinned PolicyEngine" is PolicyEngine-US 1.764.6 (`uv.lock`); the Case tax
suites install 1.752.2, whose farm-rent formulas are the same. The figures
for PolicyEngine, Tax-Calculator 6.7.1 and TAXSIM-35 2.30.0 were measured on
2026-10-10. The bridge's 600 on the joint return and its 256,000 threshold
follow from its rules as they stand now: `tests/test_farm_rent_case_surface.py`
computes them without the engine, and `tests/test_farm_rent_cross_engine.py`
reruns every engine. The two zero-AGI and standard-deduction rows come from
replays of the pinned TAXSIM binary in the suite A/B.

## Suite A/B, October 2026

**Every number in this section was measured in October 2026, on the code at
`f4fef6fb7`, and describes that code.** Main has since changed results that
these tables rest on: #664 (2026-12-18) moved the bridge to the 2026 values of
the §461(l) threshold, the Social Security base and the dependent gross-income
limit, netted QBI over the filers and restored `employee_fica`; #615 changed
how dividends reach the engines and added Form 1040 line 7a. The tables show
which units farm rent moved and why. They are not the lanes' current results,
and the refresh in "Landing the dispositions" replaces them.

Three of the five suites that load tax-unit Cases from Microcosm US ran twice
on their pinned stack (PolicyEngine-US 1.752.2, policyengine 4.18.9,
policyengine-core 3.28.0, policyengine-taxsim 2.30.0, the Axiom engine at
`0c39023e`, rulespec-us at `ca2d424f`):

- once at `db2777c54`, the head of #608, without farm rent;
- once at `f4fef6fb7`, with it.

A unit counts as having farm rent when its TAXSIM `otherprop` or
Tax-Calculator `e27200` differs between the runs. Both read the filers' farm
rent only; a dependent's farm rent reaches only the head-of-household
gross-income test. The last column counts moved rows on every other unit, so it
would also catch a result moved by a dependent's farm rent alone.

| Suite | Units | With farm rent (a loss) | Mismatch rows, before → after | Moved rows on units without farm rent |
|---|---|---|---|---|
| `fiit-taxsim-ecps` | 87,519 | 1,065 (320) | 95,278 → 95,275 | 0 |
| `co-tax-intersection-taxsim` | 1,201 | 9 (3) | 3,030 → 3,041 | 0 |
| `taxcalc-fiit-ecps` | 31 | 0 | 20 → 20 | 0 |

`co-state-income-tax-ecps` and `co-state-income-tax-taxsim` load the same
Colorado tax units for state liability alone and were not run. Neither was the
state income tax campaign, whose TAXSIM leg now takes farm rent.

No engine value moved on a unit without farm rent. The tables below round
values to the cent, so a product of a rounded farm rent can differ by a cent
from a difference of rounded values (137698: 0.2106 × 65.25212 = 13.7421
= 1,730.3557 − 1,716.6136). In both runs both TAXSIM lanes have no Axiom
`employee_fica` value on any unit (axiom-oracles#612, fixed since by #664).
Farm rent moves no FICA row, because Form 4835 income is not self-employment
income. Replaying each unit's persisted `taxsim_input` row on its own through
the pinned binary reproduced every TAXSIM value cited below.

### National lane

Axiom against TAXSIM on EITC and the standard deduction. Sixteen rows moved
(Axiom / TAXSIM).

| Unit | Farm rent | Concept | Before | After | Class |
|---|---|---|---|---|---|
| 102926 | 2,583.82 | EITC | 5,357.91 / 0 | 4,813.76 / 0 | stays in `taxsim-2026-eitc-child-machinery-absent` |
| 132235 | 2,583.82 | EITC | 5,766.73 / 0 | 5,222.58 / 0 | stays in the same class |
| 137698 | 65.25 | EITC | 1,730.36 / 0 | 1,716.61 / 0 | stays in the same class |
| 10330 | 2,164.46 | EITC | 3,104.44 / 0 | 2,758.55 / 0 | stays in the same class |
| 64449 | 2,164.46 | EITC | 2,793.64 / 0 | 2,447.76 / 0 | stays in the same class |
| 71130 | 8,468.45 | EITC | 4,427.00 / 270.82 | 3,364.08 / 0 | moves from `taxsim-2026-eitc-childless-schedule-applied-to-units-with-children` to `taxsim-2026-eitc-child-machinery-absent` |
| 54605 | 12,770.32 | EITC | 4,088.98 / 0 | match | clears; leaves `taxsim-2026-eitc-child-machinery-absent` |
| 82787 | 28,679.10 | EITC | 4,427.00 / 0 | match | clears; leaves the same class |
| 136875 | 554,778.25 | EITC | 4,427.00 / 0 | match | clears; leaves the same class |
| 34333 | 554,778.25 | EITC | 15.84 / 0 | match | clears; leaves the same class |
| 102899 | 177,215.19 | EITC | 4,427.00 / 444.40 | match | clears; leaves `taxsim-2026-eitc-childless-schedule-applied-to-units-with-children` |
| 111331 | −39,366.12 | EITC | match (664.00) | 664.00 / 0 | new class: TAXSIM pays no EITC below zero AGI |
| 139776 | 154,758.91 | standard deduction | 18,150 / 17,750 | 18,150 / 0 | moves from `taxsim-binary-2025-parameter-fallback-r2-standard-deduction` to `taxsim-auto-itemized-standard-deduction-zeroed` |
| 28135 | −149,483.03 | standard deduction | 32,200 / 0 | match | clears; leaves `taxsim-auto-itemized-standard-deduction-zeroed` |
| 62306 | 554,778.25 | standard deduction | match (16,100) | 16,100 / 0 | joins `taxsim-auto-itemized-standard-deduction-zeroed` |
| 6565 | 7,712.48 | standard deduction | match (24,150) | 24,150 / 0 | joins the same class |

- **The EITC rows that stay in their class.** TAXSIM still pays 0. Axiom's
  credit falls by the 26 USC 32(b)(1) phaseout percentage times the farm
  rent: 21.06 percent on 102926, 132235 and 137698, and 15.98 percent on
  10330 and 64449. For example, 0.2106 × 2,583.82 = 544.15 = 5,357.91 −
  4,813.76.
- **71130.** TAXSIM's AGI (v10) rises by 14,531.88, more than the farm
  rent, because more of the unit's Social Security becomes taxable. Its
  childless credit phases out to 0.
- **The cleared EITC rows.** Axiom's credit is now 0. On each unit the farm
  rent alone puts Worksheet 1 line 13 over $12,200, so line 14, the unit's
  investment income, passes the 2026 limit (Rev. Proc. 2025-32 section
  .06(2)). TAXSIM already paid 0, or phases out to 0 on 102899.
- **111331: TAXSIM pays no EITC below zero AGI (axiom-oracles#692).** The unit is single, aged
  25, with wages of 9,840.05 and a farm loss of 39,366.12. Setting
  `otherprop` so that AGI is 1, 0 and −1 gives a TAXSIM credit of 664, 664
  and 0.
  - 26 USC 32(a)(2) limits the credit to the excess of "the credit
    percentage of the earned income amount, over (B) the phaseout
    percentage of so much of the adjusted gross income (or, if greater, the
    earned income) of the taxpayer for the taxable year as exceeds the
    phaseout amount". A negative AGI therefore cannot reduce it.
  - Worksheet 1 line 13 floors the net loss at 0.
  - Axiom pays 664 in both runs. The new entry attributes the row to
    `taxsim`, with row arithmetic `right == 0` and `left == 664`.
- **62306, 6565 and 139776: TAXSIM deducts less than the standard
  deduction.** TAXSIM reports v13 = 0 and deducts itemized deductions (v17)
  of 10,000, 111.16 and 11,913.24. The standard deductions are 16,100,
  24,150 and 18,150, and TAXSIM's taxable income (v18) equals v10 − v17 on
  all three.
  - 239 of the 244 rows already in `taxsim-auto-itemized-standard-deduction-zeroed`
    show the same thing, although that class says TAXSIM itemizes when its
    deductions beat the standard deduction (axiom-oracles#689).
  - 28135 leaves the class: its farm loss brings TAXSIM back to the 32,200
    standard deduction.

### Colorado intersection lane

Axiom against TAXSIM on federal taxable income, tax before credits and
liability, and on Colorado liability. Twenty-six rows moved: eleven are new
and fifteen changed. Differences are Axiom − TAXSIM. The ninth farm-rent unit,
136357 (farm rent 14,880.66), moved no row. The composite terms below (+2.69
on 136343, +0.09 on 136377, and 136208's Colorado arithmetic) come from the
October classification; step 2 of the landing re-derives them.

| Unit | Farm rent | Rows | Class |
|---|---|---|---|
| 136343 | 22,185.72 | new: taxable income −4,437.15, tax before credits −976.17, federal liability −976.17; changed: Colorado 1,112.64 → 920.10 | taxable income and tax before credits: new QBID farm-rent class (0.2 × 22,185.72 at 22 percent); liability: the existing `liability-composite-of-member-classes-and-niit-addmed-scope` entry selects it; Colorado: leaves `taxsim-co-refundable-credit-vintage` for a composite of that class and 4.4 percent of the QBID member (1,112.64 − 195.23 + 2.69) |
| 136377 | 716.98 | new: −143.39, −31.55, −31.55; changed: Colorado 932.48 → 926.26 | as 136343 (932.48 − 6.31 + 0.09) |
| 136449 | 3,246.69 | new: taxable income −649.34, tax before credits −77.92, federal liability −77.92, Colorado −34.40 | new QBID farm-rent class at 12 percent, with its liability shadow; Colorado: 0.044 × −649.34 − (58.00 − 52.17), the second member a TABOR refund tier of the refundable-credit class |
| 59064 | 27.06 | new: taxable income −5.41; changed: federal liability −3,400.00 → −3,401.20 | new QBID farm-rent class; liability stays in its composite entry |
| 58339 | −12,824.43 | changed: taxable income −676.39 → −400.00; tax before credits and federal liability −162.34 → −96.00 | The farm loss zeroes total QBI, but the $400 minimum on active QBI (3,381.97 of Part I rent) remains. Taxable income and tax before credits (24 percent) move from the rental-convention classes to a new class for a farm loss that leaves only the $400 minimum (not the QBID farm-rent class: the gap is the minimum, not 20 percent of the farm rent); liability stays in its composite entry |
| 136208 | −15,421.78 | changed: taxable income 7,575.34 → 7,650.00; tax before credits 4,459.62 → 4,257.00; federal liability 1,324.76 → 1,708.17; Colorado 503.90 → 506.80 | same entries, with new arithmetic: 24,150 − 16,100 − 400 = 7,650 (TAXSIM's head-of-household deduction less the $400 minimum); TAXSIM's tax before credits is 52,382.85; Colorado 9,638.91 − 37.43 = 9,601.48 |
| 160988 | 40,448.35 | changed: four rows; the taxable income (−400.00), tax before credits (−148.17) and Colorado (30.84) differences hold; federal liability −968,208.88 → −969,745.84 | same entries; TAXSIM's `niit` rises by 1,536.95, and the Axiom composition strips §1411 |
| 59119 | −9,117.79 | changed: Colorado −98.23 → −99.71 | same entry (`taxsim-co-refundable-credit-vintage`); re-verify at the refresh |

The QBID farm-rent class is the farm-rent sibling of the
`taxsim-qbid-rental-convention-*` classes. The bridge counts a filer's farm
rent as QBI (Decision 1), and TAXSIM's `otherprop` is "rent not eligible for
QBI deduction". On each row the unit's only QBI is that farm rent, and Axiom's
taxable income trails TAXSIM's by 20 percent of it, to within half a cent:
Axiom reports taxable income unrounded and TAXSIM rounds it to the cent. On 136343,
for example, the farm rent is 22,185.71875, 20 percent of it is 4,437.144, and
the difference is 4,437.148.

### Tax-Calculator lane

The 31 units, from a sample of 25 households, carry no farm rent. The two
reports are identical. The lane compares Tax-Calculator with PolicyEngine and
has no Axiom side.

### Landing the dispositions

Each `dispositions/<suite>.yaml` binds its suite's committed full report: the
row digests and counts in `selector_binding`, and `pinned` values. The
committed TAXSIM-lane reports predate farm rent, #664 and #615, so the entries
above land with the next refresh, not in this change. At the refresh, in one
commit with the refreshed report:

1. Re-derive every row on the refreshed report. #664's threshold and QBI
   aggregation can move 58339, 136208 and 160988, and #615 moves any unit with
   dividends or line 7a.
2. Settle #689 before routing 62306, 6565 and 139776 into
   `taxsim-auto-itemized-standard-deduction-zeroed`: that class's mechanism
   says TAXSIM itemizes when its deductions beat the standard deduction, and
   its attribution is `convention`, both of which these rows contradict.
   Rewrite the class (mechanism and attribution) or give the
   below-the-standard-deduction rows their own entry.
3. Make the moves above and add the new entries. Without the moves two entries
   would select the same row, which is a conservation error on a TAXSIM lane.
   Write each entry's `attribution` by hand; a TAXSIM lane requires it
   (`axiom_oracles/comparison/dispositions.py`), and the 111331 entry takes
   `taxsim` (#692).
4. Stamp the bindings with `uv run scripts/bind_dispositions.py <suite>`. It
   writes `pinned`, `selector_binding` and `oracle_binding`, not
   `attribution`.
5. Check: `bind_dispositions.py <suite> --check`, `apply_dispositions.py
   --check` and `unexplained_ratchet.py --check`.

## Verification

- `tests/test_farm_rent_case_surface.py`: the projections, with Hypothesis
  invariants (a filer's farm rent moves exactly its Axiom inputs, the TAXSIM
  `otherprop` column and the Tax-Calculator `e02000`/`e27200` pair, by exactly
  the stated amounts; `e27200` is always inside `e02000`; a dependent's farm
  rent moves only its own input and the filing-status inputs), and the bridge's
  rules on worked returns.
- `tests/test_eitc_investment_income_worksheet1.py`: Worksheet 1 by hand, and
  a differential against the Microcosm bridge's projection.
- `tests/test_populace_us_population.py` and
  `tests/bridges/test_state_tax_populace_runner.py`: the loader and the state
  TAXSIM leg stop on a dataset without the column.
- `tests/test_axiom_farm_rent_engine.py`: worked examples from the forms on
  the pinned Axiom engine, including that a dependent's farm rent changes
  nothing on the filers' return.
- `tests/test_farm_rent_cross_engine.py`: the same households through Axiom,
  PolicyEngine, Tax-Calculator and TAXSIM, plus a seeded differential of
  Axiom against PolicyEngine AGI. Another engine's known gap is a strict xfail
  that names its record, so it flips when the pin takes the fix.

The Axiom engine module and the Axiom and TAXSIM legs of the last one need a
host with the pinned engine checkout and the TAXSIM binary, so they skip on
CI. CI's `investment-income-live` job runs its PolicyEngine and Tax-Calculator
legs.
