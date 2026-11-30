# Train comparison (report only)

`scripts/train_comparison.py` is for the person who builds a `rulespec-us`
merge train. For one train it says:

1. which composed programs the files of the train reach, and which comparison
   suites can observe them (taken from the [alignment report](alignment-report.md));
2. for each suite that ran on both commits, **how many cases agree with the
   reference before and after the train, for each compared output**.

It prints a Markdown section for the train pull request body and writes a JSON
summary (`axiom_oracles.train_comparison.v1`). It gates nothing. No workflow
calls it. The exit code is 0 for every completed summary, also when agreement
is lower, and 2 when the summary could not be built.

The module is `axiom_oracles/train_comparison.py`.

## Why the alignment status is not enough for a train

The alignment report compares the two runs of a suite case by case. The SNAP
QC replay marks a case `matched` when its **benefit** agrees. A train that
moves an intermediate output and leaves every benefit in place gives equal
case rows on both sides, and the alignment status is `aligned`.

This happened in a local experiment on the Georgia replay (`ga-snap-qc`, 945
cases). A copy of the composition took the excess shelter deduction from the
manual section module instead of the federal chain. Every case still matched
on the benefit. The compared output "shelter deduction" agreed on 705 of 945
cases instead of 945. The per-output counts of the suite report (`aggregates`)
show that, so the train comparison reads those counts.

## What a result means

| result | meaning |
| --- | --- |
| `agreement_unchanged` | No compared count moved: every executed suite has the same matched, compared and missing count for every compared output, the same matched cases, no new error case, and the alignment report's case-by-case status is `aligned`. |
| `agreement_lowered` | In at least one executed suite an output has fewer matched cases, is compared on fewer cases, is missing on more cases or is no longer compared; or fewer cases are compared or matched; or there is a new error case; or the alignment report's case-by-case status for the suite is `regressed` (one case newly mismatches and another newly matches: the counts are equal, the result is still lower). |
| `agreement_raised` | No output is lower and at least one has more matched cases. |
| `not_compared` | The alignment tool ran no suite: no program with a suite reaches the train (`no_reference`), only manual suites can observe it (`reference_not_runnable`), a run was not asked for, or the reports were supplied and not run. This is not agreement. |
| `error` | The alignment report failed or has an unknown status, a suite report is missing or unreadable, compared no case, was not stamped for its suite by `run_comparison.py`, or does not name the commit of its side as a clean tree. |

`agreement_unchanged` says that no compared count moved. It does not say that
a new module is correct. A module that no compared output depends on cannot
move a count. For a train of manual blocks that no composed program imports,
the result is `not_compared`.

A per-output table is built only for a suite that the alignment tool itself
ran on both commits (`aligned` or `regressed` with `evidence: live_run`), and
only from reports that name those two commits with `dirty: false`.

## Which suites run

The alignment report decides, from `axiom_oracles/config/alignment_coverage.yaml`.
No state is named in this tool. Today the runnable suites that read a candidate
tree are the six SNAP QC replays (`az`, `ca`, `co`, `ga`, `md`, `ny`; the Texas
replay is `ci: manual`) and the ABAWD boundary grid.

- A train that changes a file in the closure of the Georgia SNAP composition
  runs `ga-snap-qc`.
- A train that changes the federal SNAP chain runs all six replays.
- A new state follows when its replay suite and its coverage declaration land.

The PolicyEngine suites (`*-snap-ecps`) are `ci: manual`. They are listed in
the output and never run here.

## Manual run

The run needs three things that the SNAP QC replay lane also provisions
(`.github/workflows/snap-qc-replay.yml`): `axiom-compose` at the
`axiom_compose_ref` pin and `axiom-rules-engine` built at the
`axiom_artifact_rules_engine_ref` pin of `rulespec-us`'s
`.axiom/workflow-toolchain.toml`, and the pinned SNAP QC public-use file. The
public-use file is public and needs no credential.

```bash
# once: the pinned public-use file (about 6 MB zipped, 92 MB extracted)
uv run scripts/snap_qc_replay.py fetch-puf --archive-dir <archive-dir> --data-dir <data-dir>

# run clones this registry at HEAD into the work directory and runs from the clone;
# uncommitted changes of this checkout (an overlay, a disposition) are NOT part of the run
uv run scripts/train_comparison.py run \
  --rulespec-repo <rulespec-us clone> \
  --base <main before the train> --candidate <train head> \
  --compose-binary <axiom-compose> --engine-binary <axiom-rules-engine> \
  --snap-qc-data-dir <data-dir> \
  --work-dir <new directory> --cache-dir <private cache directory> \
  --markdown train-oracle.md --output train-oracle.json
```

Paste `train-oracle.md` into the train pull request body. Keep the work
directory out of git: the suite reports in it hold case rows of the
public-use file. The summary and the Markdown hold counts only.

`render` builds the same summary from an alignment run that already exists:

```bash
uv run scripts/train_comparison.py render \
  --alignment-report <work-dir>/alignment.json \
  --suite-runs <work-dir>/alignment/suite-runs
```

Time, measured on one developer machine under load (4 compile jobs): the first
alignment run compiled all 146 program files in about 28 minutes. With
`--cache-dir`, a later run for another train took 30 to 35 seconds in all,
including the Georgia replay on both commits (about 10 seconds a side).

One limit of the counts: for an intermediate output the replay writes counts
and no case rows. One case that newly agrees and one that newly differs on
that output leave its count equal, and nothing here can see that.

`render` binds each report to its suite, its commit and a clean tree. It does
not check that the two sides used one registry commit and one concept table;
`run` gives that by construction. Do not mix the reports of two runs.

The "cases matched" line reads `summary.comparison_count`, which is a case
count in the SNAP QC replay. In the population comparison shape it is not; no
suite of that shape is runnable today.

## One change to the alignment executor

`RunComparisonExecutor` gave each side its own `HOME`. The SNAP QC replay does
not read its tree from `HOME`; it reads `AXIOM_SNAP_QC_RULESPEC_ROOT`, or a
`rulespec-us` directory near the working directory. So a run with `--execute`
could not point the replay at the exported tree of each side. The executor now
sets `AXIOM_SNAP_QC_RULESPEC_ROOT` to the side's exported tree, and
`scripts/train_comparison.py` drops an inherited value of that variable.

## What must hold before a rule on this may enforce

This tool reports. A later rule could read: *a train may not lower the matched
count of any compared output of a reached program, in any runnable suite,
unless a recorded disposition names the suite, the output and the count.* None
of the following holds yet:

| requirement | state |
| --- | --- |
| The nine items of the alignment report (`docs/alignment-report.md`) | Open; that report is not merged. |
| A disposition format for an output-level drop | Not built. `dispositions/<suite>.yaml` selects mismatch rows of cases; a stage that diverges while the benefit matches writes no case row. |
| The replay records the cases of a diverging stage | Not built. The report holds counts for such a stage and no rows, so a drop cannot be traced to cases from the report. |
| The reference data is pinned | Holds for the SNAP QC file (`SNAP_QC_PINS`, zip and CSV sha256). |
| The suite is stable on main | Holds for the six replays: the weekly lane requires an exact match. |
| The run is short enough for a merge group | The replay is; the compile of every program is not, without a shared cache. |
| The engine and compose binaries are built from the pins by the run | Not in this tool: the caller passes binaries. The replay lane does build the engine. |
| Each state's overlay keeps working when a state module changes | No. The overlay pins the current value of each patched amount (`from:`). A train that changes such an amount stops the replay with an error until the overlay is updated in this repository. That is an error, not a lower agreement, and it needs a pull request here before the train can be compared. |
