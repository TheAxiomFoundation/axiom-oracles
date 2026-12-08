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

The oracle mismatch policy says an unexplained difference may never pass
silently, so every rule fails closed. A row stays in (d), with the reason in
brackets, unless all of these hold:

- Each mismatch row is classified on its own, keyed by case, concept and
  output. A case's cell takes the worst bucket of its rows (d, then a, b, c),
  so an explained row cannot hide an unexplained one of the same case.
- An `axiom_encoding_gap`, `upstream_engine_gap` or `bridge_artifact` names a
  finding: `linked_issue` or `evidence.upstream_url` is a GitHub issue or
  pull request URL (`no_finding_link`, or `link_not_issue` for another URL).
  An `explained_residual` is a convention that the disposition itself records.
- The entry binds the rows it explains, with `selector_binding` or `pinned`
  `left` and `right` values (`unbound`). The join checks both against the live
  rows, so a binding that no longer holds explains nothing. The dispositions
  schema has no field that pins engine versions or the `rulespec-us` commit;
  the value bindings are what make an entry expire when either moves. Entries
  of committed files without a binding classify as `unbound` until they are
  bound (`scripts/bind_dispositions.py`).
- The selector names rows: a `case_id_prefix` that covers every case of the
  report, or a `match` that selects every row of its concept, explains nothing
  (`catch_all_selector`).

A row whose case is not in `cases`, or whose concept is not a compared output,
cannot be put in a cell. It is listed as unclassified and the exit code is 2.
The classified and unclassified rows must add up to `summary.mismatch_count`.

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
difference is unexplained or a case errors; 2 when a mismatch row is
unclassified or a report could not be classified (no cases, no compared
output, a row count that does not match, invalid dispositions, dispositions
of another suite, different suites).

The suite of a report is the one in `provenance.generated_by`
(`scripts/run_comparison.py::<suite>`), else `suite`. A file given with
`--dispositions` must be written for that suite. A local runner can rename the
suite (for example a report stamped `az-snap-ecps-parity-local` with the label
`nyc-synthetic`); give `--suite az-snap-ecps` then. `--suite X` is accepted
only when the report's own suite (the `generated_by` stamp, else `suite`) is
`X` or `X-parity-local`; any other report exits 2. The dispositions file must
be written for `X`, and the output records the override next to the report's
own stamp and label. A wrong `--suite` cannot make a file
explain rows it was not written for: an entry explains a row only while its
`selector_binding` or `pinned` values hold on the live rows.

Some blankets are not caught by `catch_all_selector`: a prefix on a one-case
report, a `match` on a concept with one row, a prefix that covers every case
but one, and an explicit `case_ids` list of every case. Each still needs a
binding that fixes the count and exact values of its rows, so a new row or a
changed value makes the entry expire. What is left is a blanket over the
exact rows of today, which a reviewer sees in the file.

Before and after, the comparison walks the cases of both reports: a case only
in the after report counts as `new after` (and as newly differ when it
differs), a case only in the before report as `missing after`. A case that
differs on both sides but moves from an explained bucket to (d) counts as
`newly unexplained`; one that moves from an error to a difference counts as
`error to differ`.

## Keep out of git

For a population suite (`*-snap-ecps`) the case ids are household ids of a
pinned microdata file. Keep the Markdown and JSON of such a run out of git and
out of pull request bodies. For a synthetic grid there is no such limit.
