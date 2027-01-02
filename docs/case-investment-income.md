# Dividends and capital gain distributions on the Case

How the cross-engine `Case` carries Form 1040 lines 3a, 3b and 7a, and how
each engine projection reads them. `axiom_oracles/core/investment_income.py`
holds the code; `tests/test_investment_income_case_surface.py` tests the
projections and their properties, and
`tests/test_investment_income_live_engines.py` runs the four engines live on
worked returns.

## What the concepts mean

| Concept | Form 1040 (2025) | Relation |
|---|---|---|
| `Concepts.DIVIDEND_INCOME` | Line 3b, ordinary dividends (Form 1099-DIV box 1a) | Includes the qualified dividends |
| `Concepts.QUALIFIED_DIVIDEND_INCOME` | Line 3a, qualified dividends (box 1b) | Part of line 3b; adding the two counts it twice |
| `Concepts.NON_SCHEDULE_D_CAPITAL_GAIN_DISTRIBUTIONS` | Line 7a with the line 7b box "Schedule D not required" checked (box 2a) | Long-term gain; disjoint from the Schedule D concepts |
| `Concepts.SCHEDULE_D_CAPITAL_GAIN_DISTRIBUTIONS` | Schedule D line 13 (box 2a) | Already included in line 15. The fold retains this amount when a long-term loss offsets distributions. |
| `Concepts.SHORT_TERM_CAPITAL_GAINS`, `Concepts.LONG_TERM_CAPITAL_GAINS` | Schedule D net short- and long-term gain or loss | |

The quotes come from the 2025 instructions (i1040gi.pdf, which the IRS
posted on 2026-02-27):

- Line 3a: "Enter your total qualified dividends on line 3a. Qualified
  dividends are also included in the ordinary dividend total required to be
  shown on line 3b."
- Line 3b: "Enter your total ordinary dividends on line 3b. This amount
  should be shown in box 1a of Form(s) 1099-DIV."
- Line 7a: "Exception 1. You don't have to file Form 8949 or Schedule D if
  you aren't deferring any capital gain by investing in a qualified
  opportunity fund and both of the following apply. 1. You have no capital
  losses, and your only capital gains are capital gain distributions from
  Form(s) 1099-DIV, box 2a (or substitute statements); and 2. None of the
  Form(s) 1099-DIV (or substitute statements) have an amount in box 2b
  (unrecaptured section 1250 gain), box 2c (section 1202 gain), or box 2d
  (collectibles (28%) gain)." And: "If Exception 1 applies, enter your total
  capital gain distributions (from box 2a of Form(s) 1099-DIV) on line 7a and
  check the box 'Schedule D not required' on line 7b."

Where the lines go on the return:

| Use | Source text | Lines |
|---|---|---|
| Total income, AGI | Social Security Benefits Worksheet line 3: "Combine the amounts from Form 1040 or 1040-SR, lines 1z, 2b, 3b, 4b, 5b, 7a, and 8" | 3b and 7a (3b already holds 3a) |
| Preferential rates, 26 USC 1(h) | Qualified Dividends and Capital Gain Tax Worksheet: line 2 "line 3a"; line 3 "Are you filing Schedule D? ... No. Enter the amount from Form 1040 or 1040-SR, line 7a" | 3a and 7a |
| EITC investment income, 26 USC 32(i) | Pub. 596 (2025) Worksheet 1: line 3 "line 3b"; line 5 "line 7a. If the amount on that line is a loss, enter -0-" | 3b and 7a |
| Net investment income, 26 USC 1411 | Instructions for Form 8960 (2024), line 5a: combine "Form 1040 or 1040-SR, line 7, and Schedule 1 (Form 1040), line 4" | 3b (line 2) and 7a |

26 USC 852(b)(3)(B): "A capital gain dividend shall be treated by the
shareholders as a gain from the sale or exchange of a capital asset held for
more than 1 year."

## One normalization that every projection reads

`person_dividends` floors qualified dividends at zero and never lets ordinary
dividends fall below the qualified part; `person_non_schedule_d_capital_gain_distributions`
floors line 7a at zero. So every engine prices a Case that breaks the line
3a/3b relation the same way; some hand-built and legacy rows carry qualified
dividends above ordinary dividends.

| Projection | Line 3b | Line 3a | Line 7a |
|---|---|---|---|
| PolicyEngine (`adapters/policyengine/runner.py`) | `dividend_income`, with `non_qualified_dividend_income` = 3b - 3a | `qualified_dividend_income` | `non_sch_d_capital_gains` |
| Axiom tax bridge (`adapters/axiom/tax_projection.py`) | `person_dividend_income` (AGI leaf), `dividend_income` | `capital_gains_tax_qualified_dividend_income`, 1(h) `qualified_dividend_income` | `person_non_sch_d_capital_gains` (AGI leaf), `non_sch_d_capital_gains` (worksheet rules and the 1411 net-gain rule), 1(h) `long_term_capital_gains` (199A reads the resulting `net_capital_gain`), Worksheet 1 capital basket |
| TAXSIM (`adapters/taxsim/projection.py`) | `dividends` + the non-qualified part in `otherprop` | `dividends` | added to `ltcg` |
| Tax-Calculator (`adapters/taxcalc/projection.py`) | `e00600` | `e00650` | `e01100` |
| Axiom benefit mapping (`adapters/axiom/generic_inputs.py`) | `DIVIDEND_INCOME`, once | not in the lists | none (see below) |

Whose amounts each engine sums:

- TAXSIM, Tax-Calculator and the Axiom tax bridge sum the filers (head and
  spouse): line 3b, line 3a, line 7a and the Schedule D amounts, in AGI, the
  1(h) base and the 1411 inputs alike. A dependent's amounts belong to the
  dependent's own return.
- PolicyEngine takes each person's amounts and sums them itself.
  PolicyEngine-US 1.764.6 sums qualified dividends, line 7a and Schedule D
  gains over every member of the tax unit for the 1(h) worksheet.
  PolicyEngine/policyengine-us#9869 reported that sum as wrong for the
  filers' 1(h) base, and PolicyEngine-US 2.35.2 moved its worksheet to the
  head and spouse.
- The filers are the head and spouse the Case records for the tax unit
  (`Concepts.TAX_UNIT_RELATION`, `core/filing.py`). A Case without recorded
  roles gives them by household relation. When such a Case also names no
  spouse, PolicyEngine and the Axiom bridge fall back to the two oldest
  adults, leaving out relations that each lists as a dependent's, such as
  "Child". TAXSIM and Tax-Calculator take only named relations. So "the same
  filers" holds for Cases that record roles or name the head and spouse. The
  Schedule D fold below never uses that fallback.

No projection models Exception 1's second condition: Form 1099-DIV boxes
2b, 2c and 2d have no Case concept, so every projection treats a return as
meeting it.

## What the Microcosm producer loads

`populations/populace_us.py` builds line 3b as `qualified_dividend_income +
non_qualified_dividend_income` and line 3a as `qualified_dividend_income`.
PolicyEngine returns zeros, not an error, for an input that the dataset does
not store, so the loader first checks that the dataset stores both columns,
line 7a's `non_sch_d_capital_gains` and `tax_exempt_interest_income`, and
stops if one is missing. A tax-unit load also needs `farm_rent_income`
(`docs/case-farm-rent-income.md`). The loader also stops if PolicyEngine cannot
calculate one of them.

It does not read the artifact's stored `dividend_income` column.
PolicyEngine-US defines `dividend_income` as an alias of
`ordinary_dividend_income`, the sum above. The pinned Microcosm US 2024
artifact also stores a legacy column under that name, and a stored value
overrides the alias; PolicyEngine/microcosm#24 lists it among the
formula-owned columns the artifact should not store. In the pinned artifact
(sha256 `16be6338f9d0...`, raw 2024 values, unweighted;
`scripts/probe_case_investment_income.py` prints every artifact figure on
this page):

| Column | Nonzero persons | Sum |
|---|---|---|
| `dividend_income` (stored legacy) | 16,090 | $85.7M |
| `qualified_dividend_income` | 29,206 | $28.64B |
| `non_qualified_dividend_income` | 24,426 | $6.42B |
| `non_sch_d_capital_gains` | 3,086 | $25.1M |

The legacy column can't serve as line 3b: it falls short of the qualified
amount on 2,631 of the 4,103 persons that carry both. Nor does it add to the
split. Every amount in the split sits on a tax-unit head row, while the
legacy column also has amounts on 4,969 spouse rows and 142 dependent rows,
and 11,760 persons carry it with no split at all ($59.0M); the Case carries
no dividends for them.

The loader reads line 7a on both case units, like the Schedule D gains: both
report one kind of income, and the fold below must give a person the same
dividend and capital-gain facts on a household Case and on a tax-unit Case.

The Axiom benefit income lists
(`axiom_oracles/data/populace_input_mapping.yaml`) that count dividends count
line 3b once. The SSI lists count none: 42 USC 1382a(b)(23) excludes dividend
income from countable resources. No list reads capital gains of either kind,
while PolicyEngine's `medicaid_magi` starts from AGI, so the two engines'
benefit inputs differ on Schedule D gains and line 7a alike.

## Schedule D fold

Exception 1 sets a condition on a return, so a return never has both line 7a
and Schedule D amounts. When the people on one return carry a Schedule D
amount (a nonzero short- or long-term gain or loss), the fold adds each
one's capital gain distributions to that person's long-term gain and drops
the line 7a fact. A tax unit's filers (head and spouse) make one return; a
dependent's gains belong to the dependent's own return, so a child's capital
loss never moves the parents' line 7a.

The head and spouse the Case records for a tax unit file one return, and
everyone else files alone. The producer records tax units and roles on
household Cases too, so an adult child who heads their own tax unit keeps
their capital loss on their own return. A Case without recorded roles gives
its one return by household relation: the head and a named spouse. An adult it
calls neither files alone, even where PolicyEngine and the Axiom bridge then
price the two oldest adults as a couple.

The same function applies the fold twice:

- The producer folds each tax unit (`fold_tax_unit_returns`), on either case
  unit, and records how many people it folded in
  `metadata["capital_gain_distributions_folded_into_schedule_d"]`, so the
  Case itself holds coherent returns. In the pinned artifact 3,086 persons
  carry line 7a, one per tax unit; 23 of them also carry a Schedule D
  amount on the same row (14 a capital loss), and the fold moves their
  line 7a, which leaves 3,063 tax units with line 7a.
- Every projection that has a line 7a input folds the people it prices
  (`with_schedule_d_fold`), so they all fold a hand-built Case that carries
  both paths the same way. On a Case the producer built it moves nothing,
  since it folds the returns the producer recorded. PolicyEngine
  prices every recorded tax unit of a household Case, and its projection folds
  each one; the other engines price one return and refuse a Case that records
  several heads. TAXSIM needs no fold: its `ltcg` column takes Schedule D
  long-term gain plus line 7a on either path.

The state-tax campaign's TAXSIM leg (`bridges/state_tax_populace_runner.py`)
reads the same dividend and line 7a sources as the loader and stops on the
same missing columns.

## A joint return nets both spouses

A couple files one Schedule D. 26 CFR 1.1211-1(b)(6)(iii): "In the case of a
joint return, the limitation under section 1211(b) and this paragraph,
relating to the allowance of losses from sales or exchanges of capital assets,
is to be computed and the net capital loss determined with respect to the
combined taxable income and the combined capital gains and losses of the
spouses."

The Axiom bridge puts each filer's net gain and line 7a in gross income. Its
`limited_capital_loss` then deducts the filers' net losses up to those gains
plus the 26 USC 1211(b) limit ($3,000, or $1,500 if married filing
separately). Together they come to Form 1040 line 7a: Schedule D line 16, or
line 21 when line 16 is a loss. The preferential rates start from the filers'
sums of short- and long-term amounts, so they net the same way.
`tests/test_axiom_joint_capital_netting.py` checks both against the form.

The bridge nets whoever it prices as a couple. That includes two adults whom
it pairs because a Case records no roles, names no spouse and calls the second
one "Other", "Parent" or the like. The law lets only "A husband and wife" make
a joint return (26 USC 6013(a)). So for two adults who aren't married, record
the roles if one is the other's dependent; otherwise give each a Case.

## Other uses of the gain

For the QBI deduction's income limit under 26 USC 199A(a)(2)(B), Form 8995
line 12 uses section 1(h)'s `net_capital_gain`. Add qualified dividends to
the smaller of Schedule D lines 15 and 16, treating a negative result on
either line as zero. A short-term loss reduces the long-term gain under
26 USC 1222(11). A capital loss cannot reduce qualified dividends.
Form 8960 line 5a instead takes the signed, loss-limited Form 1040 line 7a.

For a qualifying relative's gross income under 26 USC 152(d)(1)(B), Axiom
and Tax-Calculator count each positive holding-period amount and the
distributions before folding them into long-term gain. If the producer has
already folded the return, line 13 sets a floor on the long-term amount for
this test. A child with $4,000 of wages, $2,000 of distributions and a $3,000
long-term loss has $6,000 of gross income even though line 15 is −$1,000.
Gains and losses already netted within a holding period in the original
data cannot be separated.

## Engine differences to expect

- **Federal population.** `fiit-ecps` pins PolicyEngine-US 1.729.0, which
  omits distributions from taxable income. The `tax-before-credits` request
  includes them in the preferential gain starting with 1.756.2, the first
  release to include them in taxable income. The separate
  `capital-gain-definitions` request always includes them, so
  `net_capital_gain` and `adjusted_net_capital_gain` can differ from the pin.
- **Montana.** PolicyEngine-US 1.764.6 leaves distributions out of Montana's
  gain. For a single filer with $65,000 of taxable income and $5,000 of
  distributions, Axiom gives $3,143.75 and PolicyEngine gives $3,221.25.
- **Hawaii.** PolicyEngine-US 1.764.6 counts qualified dividends toward the
  gain when a short-term loss reduces Schedule D line 16. With $10,000 of
  long-term gain, an $8,000 short-term loss and $5,000 of qualified dividends,
  PolicyEngine uses $7,000. The N-11 worksheet and Axiom use $2,000.
- **One spouse's loss against the other's gain.** PolicyEngine-US before
  PolicyEngine/policyengine-us#9788 (2026-10-06), 1.752.2 and 1.764.6
  included, adds each person's net gain to gross income and caps the sum of
  the net losses at the limit. So on a joint return the part of one spouse's
  loss above $3,000 never meets the other's gain. The Axiom bridge,
  Tax-Calculator and TAXSIM net the two. With wages of 60,000, one spouse's
  long-term gain of 10,000 and the other's long-term loss of 8,000, AGI is
  67,000 in both of those PolicyEngine versions and 62,000 on the form.
  `tests/test_investment_income_live_engines.py` pins the locked version's
  amounts, so it fails when that version has the fix. In the pinned artifact
  every Schedule D and line 7a amount sits on a tax-unit head row, so no Case
  the producer builds reaches this.
- **PolicyEngine-US 1.752.2** predates PolicyEngine/policyengine-us#8839
  (issue #8828): `non_sch_d_capital_gains` enters its capital gains worksheet
  but not gross income or net investment income, so on a unit with line 7a its
  AGI falls short by that amount. `scripts/run_comparison.py` installs that
  version for a Case suite that names none, such as `taxcalc-fiit-ecps`. The
  issue closed on 2026-07-05; 1.764.6 has the fix and reproduces the worked
  returns with one filer in `tests/test_investment_income_live_engines.py` to
  the cent.
- **Tax-Calculator 6.7.1** counts `e01100` in AGI and in the capital gains
  worksheet, but leaves it out of its EITC investment income, its net
  investment income and its QBI income limit. PSLmodels/Tax-Calculator#3181
  reported the last two, and Tax-Calculator 6.8.5 counts `e01100` in all
  three.
- **TAXSIM-35** has no line 7a column; the amount rides in `ltcg`, as the
  long-term gain 852(b)(3)(B) makes it. Two behaviors of the pinned binary
  show up in the live tests:
  - On the worked 2026 return whose preferential income straddles the
    $49,450 zero-rate amount, its tax falls $67.40 short of the worksheet,
    by the same amount whether the return enters the gain as line 7a or as
    Schedule D long-term gain.
  - Its EITC investment-income test (which the live tests run at law year
    2024, since the binary has no child EITC at 2026) counts `intrec`,
    `dividends`, `otherprop` and `ltcg` alike, so it covers every Case line; but it
    reduces the credit dollar for dollar above the limit instead of
    disallowing it.
- **Schedule D worksheet line 9, qualified dividends.** Line 9 is line 7 less
  line 8, and the qualified dividends enter on line 10. The Axiom bridge's
  `capital_gains_worksheet_line_9` follows that, and so does PolicyEngine's
  `dwks09` since PolicyEngine/policyengine-us#9573 (2026-09-23). Older
  versions, 1.752.2 and 1.764.6 included, add the qualified dividends to the
  long-term gain before the cap at the net gain. On a return with a net
  short-term gain and qualified dividends, their line 9 is too high by up to
  the smaller of the two, and line 10 counts that amount again.
- **Schedule D worksheet line 9, line 7a.** PolicyEngine-US 1.764.6's `dwks09`
  takes `non_sch_d_capital_gains` in place of the Schedule D term whenever it
  exceeds zero. Tax-Calculator 6.7.1's `dwks9` adds `e01100` to the Schedule D
  term ("The two cases are mutually exclusive, so the sum captures both"). The
  Axiom bridge's `capital_gains_worksheet_line_9` counts line 7a as Schedule D
  line 13 does, so a loss nets against it. All three count line 7a alike on a
  return without both, which the fold leaves on every return. They differ where
  an engine prices two returns as one: PolicyEngine-US 1.764.6's sum over every
  member, which puts a dependent's gain beside the filers' line 7a, and a Case
  that records no roles and names no spouse, where PolicyEngine and the bridge
  pair two adults. There the bridge nets both amounts, as its 26 USC 1(h)
  long-term gain input does. In the pinned artifact every line 7a and Schedule
  D amount sits on a tax-unit head row, so no Case the producer builds reaches
  either difference. Within the bridge, line 9 reaches only worksheet lines 10,
  13, 14 and 19 and the Form 6251 Part III capital gain lines.
- **Axiom** leaves 26 USC 1411 out of the composed program
  (axiom-encode#1213). The bridge's 1411 net-gain rule includes line 7a
  (Form 8960 line 5a) but stays inert while the composed program leaves
  1411 out, so the Axiom side computes no net investment income tax on
  dividends, line 7a or any other investment income.
