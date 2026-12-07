# Difference classification (report only)

The [train comparison](train-comparison.md) counts, for each compared output,
how many cases agree with the reference before and after a train.
`scripts/classify_differences.py` says **why the other cases differ**. It reads
one comparison report, or two reports of the same suite on two `rulespec-us`
commits, and prints a table for each compared output:

| output | cases | agree | differ | error | (a) rule | (b) counterpart | (c) input/mapping | (d) unexplained | weighted agree |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|

The module is `axiom_oracles/difference_classification.py`.

## Buckets

Every differing row goes into one bucket. The causes are the dispositions this
registry already validates (`dispositions/<suite>.yaml`, schema
`axiom_oracles.dispositions.v1`), so selectors, pinned values, row arithmetic
and expiry behave as they do for the published reports. The kinds map to the
cause taxonomy of axiom-mappings:

| bucket | meaning | disposition kind | taxonomy cause |
|---|---|---|---|
| a | Axiom rule wrong | `axiom_encoding_gap` | `axiom-encoding-wrong` |
| b | counterpart wrong or behind | `upstream_engine_gap` | `counterpart-differs-from-law` |
| c | input, mapping or convention | `bridge_artifact`, `explained_residual` | `mapping-wrong`, `convention` |
| d | unexplained | `unexplained`, or no live disposition | `unclassified` |

One rule comes from the oracle mismatch policy: a difference is explained only
when a finding records it. An `axiom_encoding_gap`, `upstream_engine_gap` or
`bridge_artifact` disposition needs `linked_issue` or `evidence.upstream_url`.
Without one the row stays in (d) with the reason `no_finding_link`. An
`explained_residual` is a convention that the disposition itself records.

Unexplained rows are listed with their case ids (`--max-case-ids`, default 5)
so they can be replayed. Engine errors are counted in their own column and
are not compared.

## Use

```bash
# one report; dispositions/<suite>.yaml is used when it exists
uv run scripts/classify_differences.py reports/axiom-policyengine-az-snap-ecps.json

# before and after: the same suite on two rulespec-us commits
uv run scripts/classify_differences.py base.json candidate.json \
  --dispositions dispositions/az-snap-ecps.yaml --markdown out.md --output out.json
```

Exit code: 0 when every difference is explained and no case errors; 1 when a
difference is unexplained or a case errors; 2 when a report could not be
classified (no cases, invalid dispositions, different suites).

## Keep out of git

For a population suite (`*-snap-ecps`) the case ids are household ids of a
pinned microdata file. Keep the Markdown and JSON of such a run out of git and
out of pull request bodies. For a synthetic grid there is no such limit.
