# Running the equivalence trial

[The trial](equivalence-trial.md) defines the population of rules and scoring.
The first three are controls. They do not count as new findings.

Run these commands separately in an environment with the `solver` extra and
PolicyEngine-US 2.276.19. The existing `policyengine` extra pins the older
stack used by other suites. Leave that environment separate.

```sh
axiom-oracles equivalence run salt
axiom-oracles equivalence run savers
axiom-oracles equivalence run az-snap
```

Set `AXIOM_EQUIVALENCE_ENGINE` to the executable and
`AXIOM_EQUIVALENCE_ARTIFACTS` to the directory of compiled JSON programs,
or use `--engine` and `--artifacts`. The defaults point at the local trial
inputs. The control run used rulespec-us 8150309e and engine 98af0dce.
The report records hashes of the actual binary and artifact.

Each run writes `reports/equivalence-<rule>.json` or the file selected with
`-o`. It invalidates any old success before starting. A new difference, a
missing known difference, a replay failure, incomplete checks or Unknown
give a nonzero exit. The `comparison` field records the replay outcome
separately so an interrupted mutation audit cannot turn it into a passing run.
The timeout applies per solver query. A timeout never supplies evidence of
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
* Give every fixed value a reason. Use `members` for repeated relation
  rows, or `empty` with a reason for each empty relation.
* List intermediate PolicyEngine variable names and parameter files or
  subtrees, omitting input and output variables from `variables`. The loader
  uses the installed US model API, variable files and parameter loaders with
  PolicyEngine Core's Simulation. It skips country-wide initialization and
  unrelated reforms. The test is conditional on the supplied input boundaries.
* Put each known issue in `known`. Use a prefix expression in `when`
  over the named inputs and answers, or `max_gap` for an absolute rounding
  bound. Use the same expression syntax in `constraints`. Neither field
  defines either engine's formula. Unsupported operators require extending
  the readers and their regression tests.

## What is checked

The graph uses exact rational arithmetic. Money inputs are integer cents
throughout the search, so every witness can be replayed without losing
fractional cents. Every claimed status or size gets a satisfiability check.
The search asks for a witness in each known region and looks outside their
union. Z3 and cvc5 parse the same SMT-LIB for every negative answer.

For whole-dollar outputs a difference above an integral bound of one dollar
is at least two dollars. For the bound query we first widen the domain by
allowing real inputs and replacing each floor with a shared real value in
the interval `(x - 1, x]`. Every exact evaluation is admitted. Only a
negative answer transfers from this larger search. A possible difference
requires a fresh exact query. The resulting proof concerns the translations.
Floating-point behavior of the executable programs is sampled.

Each engine gets 500 seeded random households and 500 verified crossings
from its own graph, plus the other graph's 500 crossings and all witnesses.
The probes use a threshold itself or a cent on either side, checking the
actual node at the proposed crossing. The runner validates identities, counts,
roles, finite answers, tolerances and any declared audit outputs.

For each specialized graph, change each numeric literal independently,
including parameter values, and exchange each minimum and maximum. Numeric
changes add one, except that negative one moves away from zero and a positive
rounding precision loses one decimal. Fixed household facts are inputs.
A mutation is detected if it changes the original graph's answer anywhere
in scope. The report lists surviving sites by engine, case, variable and node.
This checks solver sensitivity after translation. Real-engine replay tests
the translations independently.

## Stage 1 observations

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
