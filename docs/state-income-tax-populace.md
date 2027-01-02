# State income tax over the full US Microcosm

This campaign extends current-law individual-income-tax pilot pipelines for 42
states plus the District of Columbia from their six-case verification grids to
the complete, sha256-pinned US Microcosm validation population. The historical
`ecps` command name is retained for compatibility, but the dataset is the certified
`populace-us` artifact rather than Enhanced CPS.

Disclosure: Max Ghenis is CEO of both the Axiom Foundation and PolicyEngine.

## Why the grid runner cannot simply use a larger sample

The current-law campaign exercises 42 RuleSpec modules with 252 hand-computed
cases. New Hampshire's separate repeal-result module is documentary rather than
a current-law tax instrument and is outside this campaign. The initial pilots exposed 255
explicit caller-supplied inputs; reviewed promotions for Georgia, Iowa, Illinois,
Indiana, Kansas, Louisiana, Michigan, North Carolina, Pennsylvania, South
Carolina, Utah, Virginia, Arizona, Arkansas, Oklahoma, Alabama, Connecticut,
Colorado, Delaware, Hawaii, Mississippi, New Mexico, New York, West Virginia,
Montana, Ohio, New Jersey, and Vermont reduce the current contract to 162 inputs
and two explicit relations.

Most remaining inputs are completed-return boundaries or schedule values,
including adjusted or taxable income, deductions, exemptions, credits, bracket
selection, recapture, and state-specific capital-gain facts.

Using PolicyEngine's target liability, or a downstream value derived from that
target, to fill those inputs would turn the comparison into an output-alignment
test. The population runner therefore requires a declarative projection contract
for every compiled input and rejects incomplete or circular contracts before an
engine runs.

## Projection contract

Every state contract records:

- the RuleSpec program and output;
- the PolicyEngine comparison target and tolerances;
- the state/FIPS routing key;
- every required input and imported dependency;
- the source kind and evidence for each boundary; and
- whether the state is ready for the declared campaign scope or blocked.

Permitted source kinds are raw Microcosm leaves, independently derived
transformations, source-backed statutory constants or schedules, RuleSpec
imports, and explicitly disclosed upstream PolicyEngine boundaries. An upstream
PolicyEngine boundary is permitted only when it is legally upstream of the
output under test and no independent encoded chain exists yet. The target itself,
post-target variables, residual-driven adjustments, candidate min/max selection,
and silent zero defaults are forbidden.

## Population routing

The pinned artifact contains 87,519 tax units, 160,858 people, and 75,112
households. Tax units do not carry geography directly. The runner assigns a tax
unit to a state by joining `person_tax_unit_id` to `person_household_id` and then
to household `state_fips`. Conflicting household assignments are errors; they
are never resolved by picking one state.

Sampling occurs after state routing and readiness filtering. `sample_size: 0`
means every eligible positive-weight unit. Reports retain total, eligible,
excluded, compared, errored, and weighted counts by state, plus the pinned
dataset revision, checksum, build model, RuleSpec commit, Axiom engine commit,
and PolicyEngine package versions.

Canonical execution also requires clean RuleSpec and Axiom engine checkouts
with the expected upstream remotes. The report records the SHA-256 of the exact
`axiom-rules-engine` executable, so a stale or substituted binary cannot be
mistaken for an unidentified build of the recorded source commit.

A successful canonical report has `errored_count: 0`. Dataset, compilation, or
engine failures abort the command without publishing a canonical report; they
are operational failures, not case exclusions or parity results.

The campaign's [role bridge](../axiom_oracles/bridges/tax_unit_roles.py)
takes the constructor's `tax_unit_role_input` before calculating state taxes.
PolicyEngine-US 2.34.0 and later reads it directly in the data year.
The bridge sets `is_tax_unit_head` and `is_tax_unit_spouse` in every other
year, and in the data year on older versions. It verifies all three flags,
including dependent status, from two years before the earlier of the data
and comparison years through one year after the later year. This covers
2022 through 2027 for 2024 data compared in 2026, including the lookback
for Indiana's over-65 property credit. A mismatch stops the campaign.

The [PolicyEngine Case runner](../axiom_oracles/adapters/policyengine/runner.py)
also keeps recorded returns separate within a household. The counts above
bound such households at 12,407 (87,519 − 75,112). Each additional return
uses up one of those 12,407, so the actual count can be lower. Household
rent stays on the same person and SPM unit. A listed state tax request
that needs rent, care, or itemized-deduction costs assigned to a
particular return gets a counted error when only a positive household
total is available across several returns.

Current household state is not proof of full-year residency. This campaign
therefore discloses one uniform modeling assumption:
`household_state_as_full_year_residence`. It includes every positive-weight
routed tax unit. Filtered slices are forbidden by the v1 contract until stable,
source-backed exclusion predicates and per-reason ledgers are implemented and
independently reviewed.

Arkansas, Delaware, Hawaii, Mississippi, and Montana are the current
ready-state projections
that cross a PolicyEngine entity boundary. Arkansas remains a deliberately
narrow Person-grain Act 2 schedule component: the runner validates certified
Person identity, ordering, cardinality, and every TaxUnit link; evaluates both
`ar_pit_pilot_income_tax_before_non_refundable_credits_indiv` and
`ar_income_tax_before_non_refundable_credits_indiv` at Person grain; then sums
each side to TaxUnit only for comparison and population accounting. This does
not relabel the component as broad final Arkansas liability, and the exact
aggregation mode, Axiom output, and PolicyEngine target are state-allowlisted.
Delaware now follows the same narrow Person-schedule pattern: the runner
validates certified Person identity, ordering, cardinality, and every TaxUnit
link; projects only completed `de_taxable_income_indv`; evaluates the distinct
`de_pit_pilot_separate_schedule_tax` and
`de_income_tax_before_non_refundable_credits_indv` outputs at Person grain; and
sums both sides to TaxUnit only for comparison and population accounting. It
does not consume `de_files_separately`, compute the combined-return candidate,
or claim filing-method selection, credits, payments, or final TaxUnit
liability. Montana's projector is likewise state- and variable-specific:
it verifies the certified Person IDs and order, rejects duplicate or missing
members and unknown tax-unit links, and only then sums the allowlisted Montana
taxable income, long-term and short-term gains, and capital gain distributions
to TaxUnit. Schedule D line 15 includes both `long_term_capital_gains` and
`non_sch_d_capital_gains`. Line 16 adds the short-term sum. Montana uses
`max(0, min(line_15, line_16))`.
Mississippi projects the completed-return joint/default taxable-income boundary
at Person grain after the same fail-closed identity and membership checks. It
applies section 27-7-5's zero band and rate to every Person and sums both Axiom
and PolicyEngine Person results to TaxUnit only for comparison and population
accounting. It does not reconstruct or consume `ms_files_separately`, choose
between joint and separate filing methods, or claim final-return liability.
Hawaii uses the same Person identity and membership checks to sum the two
sources of long-term gain on line 15. Taxable income, net
capital gain, and filing status remain TaxUnit-grain upstream boundaries. The
RuleSpec accepts completed Form N-11 capital-gains worksheet line 10 after
Hawaii adjustments and any Form N-158 subtraction. PolicyEngine does not model
those intervening amounts, so the reviewed oracle proxy supplies
`max(0, min(net_capital_gain, line_15))`. The upstream net capital gain
already includes the distributions in PolicyEngine-US 1.764.6.

Colorado validates the narrow C.R.S. section 39-22-104(1.7)(c) base tax. Its
sole input is completed-return Colorado taxable income, projected from the
distinct upstream `co_taxable_income` boundary. The compared output stops
before the separate section 39-22-627 temporary rate adjustment and all
credits; it is not a claim of complete final Colorado liability.

## National denominator

The 43 current-law pilot jurisdictions cover broad individual income taxes,
including DC and Washington's capital-gains tax. A national router must also
account for the eight states without a broad current PIT: Alaska, Florida, New
Hampshire, Nevada, South Dakota, Tennessee, Texas, and Wyoming. They are
represented by explicit non-applicability records; absence is not treated as
zero. New Hampshire's documentary RuleSpec module grounds Chapter 77's repeal,
but its constant repeal result is not executed or counted as tax coverage.

## Delivery sequence

1. Land the projection-contract schema, validator, geography join, batching,
   provenance, and exclusion accounting without claiming parity.
2. Expand reusable RuleSpec groups from simple flat/taxable-income schedules to
   complete filing-status, exemption, dependent, deduction, high-bracket, and
   credit scope.
3. Handle special systems separately: California high brackets and surcharge,
   Massachusetts Parts A/B/C and surtax, Vermont's completed indexed-normal-tax
   boundary, and Washington sourcing/loss/deduction rules.
4. Run the entire pinned population, triage every residual, and fix source-backed
   Axiom gaps before recording any genuine oracle or bridge divergence.
5. Publish the canonical v2.1 report only after every residual is dispositioned,
   independent review is clean, and current CI is green.

Population readiness is a projection-contract status. The contract validator
accepts a state as `ready` only when none of its input or relation slots is
`blocked` (`axiom_oracles/bridges/state_tax_populace.py`); every slot must carry
evidence, and a PolicyEngine boundary may not reuse the comparison target. The
runner records a fixed disposition for each tax unit it does not compare, such
as `excluded_unknown_geography`. Neither checks that the RuleSpec branches in
the comparison scope are encoded or tested.

Validate the current contract with:

```bash
uv run scripts/check_state_tax_populace_contract.py
uv run scripts/check_state_tax_populace_contract.py --json
```

Audit all 87,519 tax units without executing blocked state programs:

```bash
uv run --extra policyengine scripts/audit_state_tax_populace.py \
  --sample-size-per-state 0 --output /tmp/state-tax-microcosm-routing.json
```

Execute all currently ready states (Alabama, Arizona, Arkansas, Colorado, Connecticut,
Delaware, Georgia, Hawaii, Iowa, Illinois, Indiana, Kansas, Louisiana, Michigan,
Mississippi, Montana, New Mexico, New York, North Carolina, New
Jersey, Ohio, Oklahoma, Pennsylvania, South Carolina, Utah, Virginia, Vermont,
and West Virginia; later states remain blocked until their source-backed
projection contracts land):

```bash
uv run --extra policyengine scripts/run_state_tax_populace.py \
  --sample-size-per-state 0 \
  --rulespec-root /path/to/rulespec-us \
  --axiom-rules-path /path/to/axiom-rules-engine \
  --output /tmp/state-tax-microcosm-report.json
```

North Carolina needs a newer policyengine-us than this extra installs, so this
command stops before loading the dataset until it runs in an environment that
meets every ready state's floor (see [PolicyEngine version](#policyengine-version)).

For a bounded execution, repeat the case-insensitive `--state` option. Unknown
or currently blocked jurisdictions fail before the dataset is loaded:

```bash
uv run --extra policyengine scripts/run_state_tax_populace.py \
  --state NJ --state NM \
  --sample-size-per-state 0 \
  --rulespec-root /path/to/rulespec-us \
  --axiom-rules-path /path/to/axiom-rules-engine \
  --output /tmp/nj-nm-state-tax-microcosm-report.json
```

The report records normalized requested abbreviations in `requested_states`.
Its routing section always retains the full certified national denominator;
only target calculation, input projection, and comparison are restricted to
the requested ready jurisdictions. This selects whole jurisdictions, not a
filtered population slice: every eligible unit in each selected state remains
in scope.

## PolicyEngine version

The runner pins no PolicyEngine release for the whole campaign. It runs on the
installed `policyengine` and `policyengine-us` and records both in each
report's `runtime_provenance.packages`, so a committed report names the oracle
it was graded against. The `policyengine` extra in `pyproject.toml` resolves
to `policyengine[us]==5.0.0` (policyengine-us 1.764.6 in `uv.lock`); most
committed state reports instead record policyengine 4.18.9 with
policyengine-us 1.752.2.

A state whose projection depends on a PolicyEngine fix that the runtime
proofs cannot see sets a floor in `MINIMUM_POLICYENGINE_US_BY_STATE`
(`axiom_oracles/bridges/state_tax_populace_runner.py`). The campaign checks
every requested state, or every ready state when none is requested, after the
TAXSIM host check and before loading the dataset. It exits if policyengine-us
is missing, older than the floor, or not a plain release. North Carolina
requires 2.60.4 or later. Earlier releases counted federally non-deductible
mortgage interest in the North Carolina itemized deduction
(PolicyEngine/policyengine-us#10468), and that is a formula change, not a
parameter or schema change the runner can pin. The extra's
1.764.6 is below that floor, so run North Carolina in its own environment.
These pins resolve to the versions the committed report records:

```bash
uv venv --python 3.13 .venv-nc
uv pip install --python .venv-nc -e . \
  policyengine==6.11.1 policyengine-us==2.68.0 policyengine-taxsim==2.30.0
.venv-nc/bin/python scripts/run_state_tax_populace.py --state NC \
  --sample-size-per-state 0 \
  --rulespec-root /path/to/rulespec-us \
  --axiom-rules-path /path/to/axiom-rules-engine \
  --output /tmp/nc-state-tax-microcosm-report.json
```

The engine rejects a RuleSpec root whose folder name is not
`rulespec-<country code>`, so check a pinned RuleSpec revision out into a
folder named `rulespec-us`.
