# Compare two January 2026 Colorado SNAP allotments

Run the offline comparison from the repository root with a local Python 3.14 interpreter.

```sh
python3 scripts/compare_program_output.py examples/co-snap-comparison/history.json
```

Expect exit code **1**. The latest attempt uses different fact intervals, even
though both amounts match. The report keeps the first attempt as `last_success`.
Exit code 0 means that every case in the latest attempt matched exactly. Code 2
indicates a CLI error or an invalid plan or history document.

## What the engine returned

The [public companion examples](https://github.com/TheAxiomFoundation/rulespec-us/blob/02556c1fa300a30118a91f7e8e648421414ba002/us-co/policies/cdhs/snap/fy-2026-benefit-calculation.test.yaml#L1-L544)
give the expected USD amounts of 298 for an ongoing month and 153 for a January
16 application. A local Axiom WASM execution used the same artifact, executor
and output for all three pairs. Each period starts January 1.

| Attempt | Query end | Fact and relation ends | Ongoing USD | Application USD | Comparison |
| --- | --- | --- | ---: | ---: | --- |
| January calendar | Jan 31 | Jan 31 | 298 | 153 | 2 raw matches |
| Request helper | Feb 1 | Feb 1 | 298 | 158 | Reject query period |
| Helper with only the query end changed | Jan 31 | Feb 1 | 298 | 153 | Reject request digest |

The last two runs isolate the query end. The engine took the proration branch
for the application case and skipped it for the ongoing case. The script
reads the captured outputs offline.
It neither runs the engine nor checks any deployment.

Both companion examples assume eligible cases for this comparison. The adapter
omitted four member inputs from the requests.

- `member_is_california_indian`
- `member_is_indian_or_urban_indian`
- `member_is_parent_or_household_member_responsible_for_dependent_child`
- `member_youngest_dependent_child_age`

Use this regression for allotment arithmetic. It establishes no eligibility
result, independent oracle agreement, legal conclusion or certification.

The [input inventory](https://github.com/TheAxiomFoundation/rulespec-us/pull/3627)
binds the direct artifact and contract to separate source candidates.
The recorded SHA-256 covers the inventory file, including its final newline.
The compiler supplied for comparison has no established link to the original
build. The [core example](https://github.com/TheAxiomFoundation/axiom-core/pull/6)
uses two source modules from that inventory for the earned income deduction.
Its Rust executor and derived scenario ID stay separate from the measured
WASM executable and direct artifact digests here.

## Reuse the comparison

1. Prepare a plan for the same January output and scope. Pin the companion
   revision and file digest, case IDs, expected decimal amounts, proration,
   mapped output, USD unit and both zero tolerances. Include the program
   inventory, registry entry, effective artifact, WASM executor and binding
   digests. List the five adapters in order of package configuration, request
   builder, fixture projection, WASM invocation and observation collector.
2. For each case, hash the entire request including fact and relation intervals.
   Use SHA-256 over Python's
   `json.dumps(request, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()`
   for `request_sha256`. Hash the exact UTF-8 bytes of `JSON.stringify(request)`
   sent to the engine for `wire_sha256`.
3. Commit the plan before running the candidate. Supply its exact file SHA-256
   independently with `--plan-sha256` and its path with `--plan`. Start a new
   history for each plan. This example follows an exploratory run. The plan
   commit predates the replay here. `source_plan_sha256` identifies the earlier
   local plan.
4. Retain each observation alongside the history. Append its filename and exact
   file SHA-256 to `history.json` in run order. For a failed or skipped run,
   record only `plan_sha256` and `status` (`failed` or `skipped`). Each replay
   recomputes the latest status and last full success from those files.

Every observed case needs one typed decimal output, even for exclusions. A plan
may reference an existing exclusion by `exclude_sha256` or a classification by
`classification` with `actual` and `evidence_sha256`. Only that exact differing
amount counts as a classified difference. Other differences count as open
errors. Neither exclusions nor classifications increase the raw match count.

The script trusts the publisher's history order, execution records and evidence
references. It checks consistency against the plan. It cannot authenticate the
producer, validate the underlying disposition or reconstruct build lineage from
digests. This repository contains only the comparison inputs and observations
needed to replay the report.
