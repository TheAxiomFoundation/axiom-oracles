# Running the equivalence trial

[The trial](equivalence-trial.md) defines the population of rules and scoring.
The first three are controls. They do not count as new findings.

Run each command separately in an environment with the `solver` extra and
PolicyEngine-US 2.276.19. The `policyengine` extra pins the older stack used
by other suites. Leave that environment separate. Set the three
variables below or pass `--engine`, `--artifacts` and `--rulespec` on each run.
None has a default.

```sh
export AXIOM_EQUIVALENCE_ENGINE=/path/to/axiom-rules-engine
export AXIOM_EQUIVALENCE_ARTIFACTS=/path/to/compiled-programs
export AXIOM_EQUIVALENCE_RULESPEC=<full rulespec-us commit of those programs>
axiom-oracles equivalence run salt
axiom-oracles equivalence run savers
axiom-oracles equivalence run elderly-disabled
axiom-oracles equivalence run lifetime-learning
axiom-oracles equivalence run az-snap -o "$(mktemp -d)/report.json"
```

The directory must contain the compiled JSON files with top-level
`artifact_format_version` 2. Compile each one from a rulespec-us checkout:

```sh
axiom-rules-engine compile --program <source file> --output <directory>/<output file>
```

| Rule | Source file in rulespec-us | Output file |
|---|---|---|
| `salt` | `us/policies/income_tax/salt_deduction_pipeline.yaml` | `policies_income_tax_salt_deduction_pipeline.json` |
| `savers` | `us/policies/income_tax/savers_credit_pipeline.yaml` | `policies_income_tax_savers_credit_pipeline.json` |
| `additional-medicare` | `us/policies/income_tax/additional_medicare_tax_pipeline.yaml` | `policies_income_tax_additional_medicare_tax_pipeline.json` |
| `self-employment` | `us/policies/income_tax/self_employment_tax_pipeline.yaml` | `policies_income_tax_self_employment_tax_pipeline.json` |
| `niit` | `us/policies/income_tax/net_investment_income_tax_pipeline.yaml` | `policies_income_tax_net_investment_income_tax_pipeline.json` |
| `lifetime-learning` | `us/policies/income_tax/lifetime_learning_credit_pipeline.yaml` | `policies_income_tax_lifetime_learning_credit_pipeline.json` |
| `elderly-disabled` | `us/policies/income_tax/elderly_disabled_credit_pipeline.yaml` | `policies_income_tax_elderly_disabled_credit_pipeline.json` |
| `az-snap` | `us-az/policies/des/faa5/na-eligibility-and-benefit-determination/fy-2026-benefit-calculation.yaml` | `az_snap.json` |
| `co-snap` | `us-co/policies/cdhs/snap/fy-2026-benefit-calculation.yaml` | `co_snap.json` |
| `ca-snap` | `us-ca/policies/cdss/snap/fy-2026-benefit-calculation.yaml` | `ca_snap.json` |

The SNAP rows use each state's benefit calculation alone. They aren't the
programs in `programs/us-*/snap`, which bring in more eligibility rules.

The control run used rulespec-us 8150309e and
engine 98af0dce. The report records the commit you pass and the hashes
of the binary and artifact. It can't check that the artifact was compiled from
that commit, so compile and run together. A result holds for that commit only.
Keep SNAP reports outside the repository for the maintainers.

For `elderly-disabled`, the comparison stops at section 22 potential, before the section 26 tax limit.
Only filers enter the member list. Disability facts describe retirement.
The pipeline and statute use separate names for the same empty service-injury
payment list. Supply completed AGI and taxable Social Security. Include only
fully excluded workers' compensation offsets and count each offset once.
Include railroad, VA and other excluded annuities in gross pensions. Track
private cost recovery separately from those benefits. Separately coded benefits,
dependent income and eligibility, and changes in disability after retirement
remain outside this comparison.

`--scoped` stops before the whole PolicyEngine program, for work on a new rule
or a slow computer. A run stopped there never passes. The Equivalence workflow,
started by hand, runs the federal rules in full on GitHub with `--counts-only`,
so its public log shows counts, issue names and, after a failure, only the
stage and the kind of error. Its `readers` job runs the equivalence tests
with PolicyEngine and the compiled programs, which the ordinary suites lack.
It prints test names and no failure details, and it fails if a test is
skipped. Add a new federal rule to its two lists. SNAP rules stay out.

Each run writes `reports/equivalence-<rule>.json` or the file selected with
`-o`. It invalidates any old success before starting. A new difference, a
missing known difference, a replay failure, incomplete checks or Unknown
give a nonzero exit. The `comparison` field records the replay outcome
separately so an interrupted mutation audit cannot turn it into a passing run.
The timeout applies per solver query. The mutation audit first tries each query
with up to twelve solver seeds for two seconds each, then with the full limit
and last with four times the limit. A timeout never supplies evidence of
agreement.

## Adding a rule

Copy the closest file in [equivalence/us](../equivalence/us). Set the artifact
stem, both output names, period, scope, dollar gap and both translation limits.
Use the following conventions.

* Choose the tax axis by including `filing_status`, or declare an inclusive
  `sizes` range and include `size`. The tax axis uses the repository's
  five filing status codes. Set `integer_inputs` for fixed integer observations
  in Axiom's wire format.
* Name each free input under `inputs`. Give the target lists `axiom` and
  `pe` and explain the match under `meaning`. The default is nonnegative
  money in cents. `sample` is a random-test ceiling in dollars. Only
  `min`, `max` and `constraints` bound the search. For a filer-specific
  field set `person: true`, use `{role}` in Axiom names and document
  absent-spouse values. An `enum` pair maps false and true to category names.
  A bare Axiom input name supplies the same value to every module that
  references it. Use this only when all those inputs mean the same thing.
* If an input has `person: true`, give `absent_spouse` the value for a return
  without a spouse, with one reason for the block.
* `title`, `grid`, `roles` and `related` are notes for the reader. The
  program doesn't use them. A test checks that `grid` names an existing
  comparison of the same rule.
* `audit` names other PolicyEngine results that must equal the compared one
  in every replay.
* Use `sampling` if random households almost never meet the constraints.
  `often_zero` sets an input to zero half the time. `not_both` zeroes the second
  input of a pair if the first isn't zero. `share` gives the spouse part of a
  joint pool. `flags` sometimes makes all the facts behind a flag true, and
  zeroes the amount that the flag allows when it's false. The
  constraints still decide which households count.
* Give every fixed value a reason. Use `members` for repeated relation
  rows, or `empty` with a reason for each empty relation. Member facts
  can refer to a shared input, a `{role}_` input or the corresponding
  `{role}_is_tax_unit_head` and `{role}_is_tax_unit_spouse` flags.
* List intermediate PolicyEngine variable names and parameter files or
  subtrees, omitting input and output variables from `variables`. Omit
  `tax_unit_role_input`, `is_tax_unit_head` and `is_tax_unit_spouse` too,
  which are always added. Any repeat is refused. The loader
  builds the scoped translation from these files. The independent replay
  uses the entire installed country package.
* Put each known issue in `known` with a `reason`. Use a prefix expression in `when`
  over the named inputs and answers. `region_variables` can name recorded
  PolicyEngine tax-unit results or filer flags for these predicates. An
  absent spouse has false flags. Use `max_gap` for an absolute rounding
  bound. Use the same expression syntax in `constraints`. Neither field
  defines either engine's formula. Unsupported operators require extending
  the readers and their regression tests.
  To check for another gap inside a region, describe a single change under
  `isolate`. Use `parameters` to change a setting or `person_inputs` to align
  a person input with the other program. The recorder runs the installed
  formula again for this question only.

## Lifetime learning credit

The comparison uses the allowed credit after phaseout and earlier credits. It keeps the
two joint filers' expenses and elections separate. Axiom takes tuition
before aid and PolicyEngine takes the linked net amount. Both filers must
meet the ID test in this comparison. That convention leaves the mixed-ID
legal question open.

The search covers filer students only. It assumes eligible schools,
expenses already cleared of duplicate deductions, and assistance allocated
to the appropriate tuition. It cannot check dependent students, term
allocation, separate course materials, SSN timing or the underlying
determinations of MAGI, section 1(g) status and available tax. Check the
feasibility of those completed facts before interpreting a witness.
A separate return still has internal threshold probes even though the
eligibility gate prevents a positive final credit.

The known regions distinguish an actual dependency claim, an eligible
student choosing lifetime learning when PolicyEngine assumes AOTC, and
tax already used by Schedule R. The choice belongs to the taxpayer under
[26 CFR 1.25A-1(b) and (d)](https://www.ecfr.gov/current/title-26/section-1.25A-1).
PolicyEngine takes the American opportunity credit unless the user enters
otherwise. This comparison covers one credit, not
the larger of the two.

## What is checked

**The proof covers only the translated formulas for the inputs in scope,
in exact arithmetic.** Replay tests the real programs. A negative search
excludes gaps at or above the rule's threshold, subject to the regions below.
Money inputs are integer cents throughout the search, so every witness can
be replayed without losing fractional cents. Every claimed status or size
gets a satisfiability check.
Among the households that answer a question, the search prefers one whose gap
exceeds the threshold by the replay limits, so rounding can't erase it.
The search looks outside the union of known regions for every status or
size and keeps every such witness. Z3 and cvc5 parse the same SMT-LIB for
every negative answer.

`known` gives each region's reason, exact predicate and per-case answers.
`match` asks whether a gap can occur in the region. The report keeps one
example per known issue in `witnesses`, preferring a failed replay, and
records `reproduced` for each case with a match.
After finding a rounding example, the search
marks additional example queries `not asked`. It still checks the bound
for every size. For the tax controls, `excess` asks whether a gap at least
as large as the reporting threshold remains in that region after the
specified change. A residual witness fails the check. Live replay tests
the original gap. This diagnostic cannot establish causation or exclude
another effect that cancels out or falls below the threshold.

For products with a variable phaseout, the search first tries a fixed
input for an exact witness. To prove absence it can replace products with
free values subject to zero, sign and shared-factor ordering constraints.
Every exact product satisfies those constraints. Both solvers must reject
the wider domain or the search returns to the exact query. A candidate
from the wider domain never counts as a witness.

For whole-dollar outputs a difference above an integral bound of one dollar
is at least two dollars. For the bound query we first widen the domain by
allowing real inputs and replacing each floor with a shared real value in
the interval `(x - 1, x]`. Every exact evaluation is admitted. Only a
negative answer transfers from this larger search. A possible difference
requires a fresh exact query. The resulting proof concerns the translations.
Floating-point behavior of the executable programs is sampled.
In a region for whole-dollar outputs, write a limit of at most N dollars as
less than N + 1. The wider search admits fractions between the two.

The Axiom engine and scoped Core simulation each get 500 seeded random
households, 500 verified crossings from each graph and all solver examples.
The probes use a threshold itself or a cent on either side, checking the
actual node at the proposed crossing. The runner validates identities, counts,
roles, finite answers, tolerances and any declared audit outputs.

A fresh worker imports PolicyEngine-US once. Allow a minute or two for
initialization, after the search. It uses `policyengine_us.Simulation`
with its own system. For each batch it checks the selected formula's file
and code, declarative sums, and each parameter value the recorder read at
the rule's period, including list and scale contents. It reruns all solver
households and a seeded subset of 100 random households and 50 exact
threshold hits from each graph, with the same checks and limits.

Only Axiom and the full US simulation determine `reproduced`. They must
show a gap in the same direction that reaches the rule's threshold. A
witness reproduced only by the scoped simulation is **Formula only**.
A missing full replay or a parameter or formula mismatch means **Unknown**.

For each specialized graph, change each numeric literal independently,
including parameter values, and exchange each minimum and maximum. Numeric
changes add one, except that negative one moves away from zero and a positive
rounding precision loses one decimal. Fixed household facts are inputs.
A mutation is detected if it changes the original graph's answer anywhere
in scope. The report lists surviving sites by engine, case, variable and node.
This checks solver sensitivity after translation. Real-engine replay tests
the translations independently.

## Stage 1 observations before full replay

These historical observations used the scoped simulation. They do not
establish a verdict under the full replay requirement.
The search and engine checks ran in separate batches on the trial host.
Each amount in the last two columns is a replayed dollar answer.

| Known issue | Household | Axiom | PolicyEngine |
|---|---|---:|---:|
| policyengine-us#9167 | Single, AGI 10, real estate tax 10, personal property tax 40,400, no sales or income tax | 40,400 | 10 |
| rulespec-us#1655 | Separate, AGI 252,570, elected tax 20,140, real estate tax 10, personal property tax 30 | 20,179 | 20,180 |
| rulespec-us#3991 | Single, age 18, nonstudent, AGI 24,260, qualifying contributions 2,010, claimable but unclaimed | 0 | 400 |

For the SALT deduction and the saver's credit, both solvers excluded further
gaps of at least one dollar outside the listed regions.

Axiom matched its translation exactly on every replayed household. The largest
PolicyEngine gap from its translation was $0.03 or less for SALT and $0.01 or
less for the credit, which are the declared limits.

Mutation checks detected 155 of 202 SALT changes and 148 of 148 credit
changes. The host paused solver and PolicyEngine runs before the end-to-end
command could be run again.

Arizona SNAP is not finished, so this page lists no result for it.
