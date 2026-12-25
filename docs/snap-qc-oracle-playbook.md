# SNAP QC administrative data oracle playbook

The SNAP QC oracle checks the benefit arithmetic of Axiom SNAP encodings and
leaves eligibility untested (§3). It replays the USDA SNAP Quality Control
public-use file (PUF) through the Axiom RuleSpec SNAP composition and compares
Axiom's benefit and
stage intermediates with the values Mathematica calculated for USDA from each
edited case record (`FSBEN` and its intermediates, §2).
This playbook is the standing recipe — the one a future contributor follows to add
a fiscal year, add a state, or triage a mismatch class. Seven FY2024 suites are
registered. Six of them run against rulespec-us main: Colorado (the pilot), New
York, California, Arizona, Georgia, and Maryland.

```bash
for suite in co ny ca az ga md; do
  uv run scripts/run_comparison.py "$suite-snap-qc" --summary
done
```

The seventh, `tx-snap-qc`, needs the Texas composition
(`us-tx/policies/hhs/texas-works-handbook/fy-2026-benefit-calculation.yaml`),
which exists only on the unmerged rulespec-us#891 branch. Against main the Texas
replay stops with `FileNotFoundError` on the composition's test template. Its
committed report is the July 2026 run against that branch.

That runs the real replay where the `axiom-rules-engine` binary, a rulespec-us
checkout carrying the `fy-2024-cola` modules, and the downloaded QC file all exist,
and re-emits the committed dashboard report everywhere else (the same graceful-skip
contract the EUROMOD runner honors). A re-emission never replaces a committed
report from a real run. The six suites whose compositions are on rulespec-us
main declare `ci: snap-qc-replay` and run in CI only in the live replay lane
(§10), which the affected rerun calls when rulespec-us moves. `tx-snap-qc`
declares `ci: manual`: a supervised `run_comparison.py tx-snap-qc` run is its
only refresh path. The pins, sha256s, and archive members live in
`axiom_oracles/populations/snap_qc.py::SNAP_QC_PINS`; the loader (`load_qc_units`)
downloads, verifies, caches, and parses them; the replay harness is
`axiom_oracles/bridges/snap_qc_compare.py`. Everything below cites the FY2024 QC
technical documentation by its PDF page in the May 2026 posting
(`2026-05/FY-2024-Tech-Doc.pdf`; the overlay specs' `page-183` source citations
use the same numbering). The August 2026 re-posting
(`2026-08/FY-2024-Tech-Doc.pdf`, 204 pages to the May posting's 200) puts a
note on the corrected weights on its title page and adds four blank pages to
the front matter, so from Chapter I on (May p.11, August p.15) every cited page
is four later there. The one front-matter citation, the disclaimer, is p.2 in
May and p.3 in August. The August posting also revises the weighting material,
reads Food and Nutrition Administration (FNA) for the agency, and adds records
with unknown eligibility status (`STATUS` missing) to the preliminary-processing
drop list (August p.21); the May posting lists that drop only under editing
Step 1 (May p.28).

## 1. What the QC public-use file is

- The file is built from the sample of active (participating) SNAP cases drawn
  each month for the 50 states, DC, Guam, and the Virgin Islands. State QC
  reviewers gather each sampled unit's financial and demographic information from
  its case file, reinterview the participants, and determine whether the unit
  received the correct benefit; FNS regional offices re-review a subsample of each
  state's sample (tech doc PDF p.15). No state's FY 2024 sample was stratified
  (chapter III.A, *Developing the SNAP QC file*, Step 7, PDF p.26). FY2024 pools
  the twelve monthly samples into 44,891
  unit records for sample months October 2023 through September 2024 (`YRMONTH`
  202310–202409) (tech doc PDF p.15, p.64).
- The file is nationally representative when weighted by `HWGT`, the monthly sample
  weight (tech doc PDF p.64). The documentation's state-level cautions are
  variable-specific: it recommends caution or against state-level tabulations of
  `URBRUR` (sample representativeness within a state, PDF p.77), `FSDEPDED` and
  `DPCOSTi` (small samples and inconsistencies, PDF p.84, p.90), and `ABWDSTi`
  (PDF p.89). Benefit parity replays each unit rather than tabulating by state, so
  these cautions do not bite — see §7 on replicate weights.
- `qc_pub_fy2024.csv` (44,891 rows, ~1,177 columns) is the redacted release of the
  restricted file. Colorado contributes 856 reviews. Person-level facts (`AGE1`–
  `AGE16`, per-source monthly income, relations) and unit-level facts (`CERTHHSZ`,
  shelter, `SUA1`/`SUA2`, `FSMEDEXP`, dependent-care and child-support expenses,
  `LIQRESOR`, `CAT_ELIG`, `STATE` FIPS, `HWGT`) are all present.

## 2. The compared benefit: FSBEN is a constructed benefit

- `FSBEN` is not the benefit the household received. The codebook defines it as
  the "FINAL CALCULATED BENEFIT", a constructed variable computed as `BENMAX`
  less 30 percent of `FSNETINC` (rounded), floored at the minimum benefit for
  one- and two-person units and at zero otherwise, with state-specific formulas
  for MFIP units and standard-benefit SSI-CAP units (PDF p.87).
  Mathematica computes it for USDA while editing the file ("Step 12. Calculate the
  benefit", PDF p.32), from the edited case record and the fiscal year's
  parameters. The tech doc says its findings and conclusions are the authors' and
  "should not be construed to represent any official USDA or U.S. Government
  determination or policy" (disclaimer, PDF p.2; p.3 in the August posting). The
  QC Minimodel (chapter IV, PDF p.47) reads FSBEN as an input and
  points to the codebook entry for how it is calculated (PDF p.54, p.61); the
  tech doc notes that the results of the file-editing algorithms match those of
  the Minimodel's FSTAMP algorithms exactly (PDF p.53). `RAWBEN` is the
  "REPORTED SNAP BENEFIT RECEIVED" (PDF p.88); `STATUS` 1/2/3 =
  correct/over/under-issuance and `AMTERR` is the dollar error the reviewer
  recorded. `BENFIX` is the benefit adjusted for that error (PDF p.72); in every
  Colorado row it equals `RAWBEN` less an overissuance or plus an underissuance.
- The editing aims to "ensure that certain relationships hold for all cases"
  (tech doc chapter II, *Data editing*, PDF p.18–19). Those relationships are
  identities among the edited variables: net income equals gross income minus
  the deductions the unit is eligible for; the benefit equals the maximum benefit
  for the unit size minus 30 percent of net income, or the minimum benefit; gross
  income equals the sum of countable person-level income; and the earned-income
  and excess-shelter deductions and total deductions follow their formulas.
  Units with unresolved inconsistencies are dropped (84 in
  FY 2024, Table II.1, PDF p.18). The standard editing procedures (chapter III.B,
  PDF p.27–34) reconcile person-level income against unit-level totals and
  calculate the benefit (Step 12). When the calculated benefit fails the Step 13a
  match test (within $5 of the raw benefit or, when the reviewer recorded a
  payment error, of the error-adjusted raw benefit, under the conditions Step 13a
  lists), the editors try, in order, the dependent-care deduction (when it is
  inconsistent with dependent-care costs), the utility amount in the
  excess-shelter deduction, and, for standard-medical-deduction-demonstration
  participants, the medical deduction, and keep an adjustment only if it meets
  that step's conditions (Steps 13b–13d, PDF p.32–33). Each step accepts a
  benefit match; the utility step (13c) also accepts two cases with no recorded
  payment error: a calculated shelter deduction within $5 of the raw one, and a
  New York unit coded as using the HCSUA whose utilities equal it. Step 14
  drops only units whose calculated benefit is under $1 (PDF p.34), and the
  file keeps units that still do not match (next bullet).
- FSBEN therefore need not equal the benefit on the case record. Recomputed
  from `qc_pub_fy2024.csv` (`FSBEN`, `RAWBEN`, and `BENFIX` are identical in
  the May and August 2026 postings), FSBEN is within $5 of the issued benefit
  `RAWBEN` for 556 of 856 Colorado units and 27,868 of 44,891 nationally, and
  within $5 of `BENFIX`, the issued benefit corrected by the reviewer's error
  amount, for 797 Colorado units (743 to the dollar) and 41,729 nationally. Of
  the 59 Colorado units more than $5 from `BENFIX`, 31 have no recorded error
  (`STATUS` 1). What the editing provides is a benefit computed by formula
  from each edited record, and the replay reproduces FSBEN for all 856 Colorado
  units from the file's own amounts under the conventions in §3 and §7 (track
  record below). Constructed intermediates travel with it
  (the replay compares four of them; §3) — `FSGRINC` (gross), `FSNETINC` (net),
  `FSERNDED`/`FSSTDDED`/`FSMEDDED`/`FSDEPDED`/`FSCSDED`/`FSSLTDED` (deductions;
  `FSSLTDED` is the final calculated excess-shelter deduction — the reported
  `SHELDED` is pre-edit and the codebook redirects to `FSSLTDED`),
  `GROSSCRN`/`NETSCRN` and `FSGRTEST`/`FSNETEST` (screens), and
  `MINIMUM_BEN`/`FSMINBEN` (tech doc chapter V codebook, PDF p.63; constructed-
  variable overview V.1, PDF p.63).

## 3. What the oracle validates — and what it does not

- The replay scores the benefit computation and leaves eligibility untested. The
  public file already dropped every incomplete review and every ineligible unit (§4),
  and the records carry no application dates for initial-month proration, so the
  mapper feeds the composition's passing defaults for the eligibility gates (work
  registration/ABAWD, student, SSN, citizenship). Concretely, the work-requirement
  member age stays pinned at the template's exempting value while the QC member's
  real age drives `snap_member_is_elderly_or_disabled` — the fact the benefit chain
  actually consumes (shelter cap, medical entitlement, gross-test path) — mirroring
  the `snap_populace` work-projection convention.
- The comparison covers six values per review, in stage order (`_LABELS` in
  `bridges/snap_qc_compare.py`): gross income (`FSGRINC`; net of `FSCSDED` in
  Colorado, a child-support exclusion state), the standard deduction
  (`FSSTDDED`), the excess-shelter deduction (`FSSLTDED`), net income
  (`FSNETINC`), the maximum allotment, and the benefit (`FSBEN`). The maximum
  allotment is checked against the oracle's own FY2024 48-state table by
  certified size (`FY2024_MAX_ALLOTMENT_48_STATES`), not against the file's
  `BENMAX`; the two agree for every in-scope FY2024 review in the six states.
  The earned-income, medical, dependent-care, and child-support deductions and
  the gross and net income screens are not compared on their own; a divergence
  there first shows at the standard-deduction, shelter, or net-income stage.
  This mirrors the `snap_populace` convention of comparing the regular monthly
  allotment (not the take-up-adjusted `snap`).
- Several inputs are the file's own amounts rather than values Axiom derives,
  which bounds what a match proves. The replay feeds the calculated medical
  deduction `FSMEDDED` as `FSMEDDED + 35` of expenses, so the engine's $35
  threshold returns exactly `FSMEDDED` (§7). It feeds the dependent-care
  deduction `FSDEPDED` (a reported field the editors reconciled with the
  per-person costs, PDF p.84) rather than the costs, and the calculated
  child-support deduction `FSCSDED` rather than the reported payment `FSCSEXP`.
  It treats the file's utility amount `UTIL` as authoritative: an amount that
  matches an encoded standard raises that tier's flags, and any other amount is
  added to shelter costs (§7). For California,
  Arizona, Georgia, Maryland, and Texas the homeless shelter deduction is the
  file's `HOMELESS_DED`, capped by the engine at the indexed maximum. A match
  therefore shows that Axiom's arithmetic from those amounts onward reproduces
  FSBEN and the compared stages. It does not show that Axiom would derive those
  deductions or that utility allowance from raw expenses.
- An eligibility-side divergence is therefore out of scope *by construction* and is
  dispositioned as such; it does not count as a benefit mismatch. The oracle asks
  one question: given a QC unit's edited inputs, does Axiom reproduce FSBEN, the
  benefit Mathematica calculates for USDA from those inputs (§2)? A match shows
  agreement with that documented calculation over administrative case records.
  It says nothing about agreement with the benefit on the case record: FSBEN
  is more than $5 from the issued benefit for 300 of 856 Colorado units and
  from the reviewer-corrected benefit (`BENFIX`) for 59 (§2), and the
  tech doc disclaims official status for its findings (PDF p.2; p.3 in the August
  posting).

## 4. Exclusions

Two kinds. The upstream drops are already gone from the public file — the loader
must not re-filter them (that would double-count what Mathematica already removed);
it documents them. The loader's own exclusions are each counted by reason in
`QcExclusionLog`, never silent.

| exclusion | flag / field | removed by | why |
|---|---|---|---|
| listed-in-error actives | — | excluded from the active case universe (already absent) | listed in error as active cases, among them cases that did not participate in SNAP for the sample month (tech doc PDF p.16) |
| incomplete or deselected reviews | `REVDISP = 3` or `4` | Mathematica, preliminary processing (already absent) | not a completed benefit computation (PDF p.17–18) |
| not subject to review | `REVDISP = 2` | Mathematica, preliminary processing (already absent) | outside the active QC universe (PDF p.16–17) |
| ineligible, non-compliance, or unknown-eligibility findings | `STATUS = 4` or `5`; `STATUS = 2` with `RAWBEN <= AMTERR`; `STATUS` missing | Mathematica, preliminary processing and editing Step 1 (already absent) | no positive benefit to reproduce (PDF p.17–18, p.27–28) |
| empty or inconsistent records | `CERTHHSZ = 0`; unresolved inconsistencies | Mathematica (already absent) | no case members, or inconsistencies the editing could not resolve (the latter 84 FY2024 units; PDF p.18) |
| MFIP units | `MN_FIP` | loader (counted) | the Minnesota Family Investment Program uses a separate benefit procedure — only a 50% earnings deduction, all other deductions coded missing (Table F.3 note, PDF p.180; MFIP benefits Table F.8, PDF p.186) |
| SSI-CAP units | SSI-CAP participation flag | loader (counted) | Combined Application Projects use separate procedures; standard-benefit units have deductions coded missing (Table F.3 note, PDF p.180; SSI-CAP shelter Table F.23, PDF p.192) |
| missing benefit | `FSBEN` missing or 0 | loader (counted) | no constructed benefit to replay (the file's minimum is $1) |
| missing certified size | `CERTHHSZ` missing or 0 | loader (counted) | no unit size to drive `household_size` |

Of the 52,750 FY2024 cases subject to review, 6,332 were incomplete and 46,418
were completed. Of the completed reviews, 1,037 were not eligible for SNAP, 406
were not eligible for a positive benefit, and 84 were dropped for unresolved
inconsistencies, leaving 44,891 units in the public file (tech doc Table II.1,
PDF p.18). Demonstration-state components
(§7, §9) are transformed rather than excluded.

## 5. Getting the data (pins, caching, the 403)

- `SNAP_QC_PINS` pins each fiscal year to its CSV-zip URL, zip sha256, archive
  member, and `csv_sha256`, the sha256 of the CSV that zip extracts to. FY2024:
  `https://snapqcdata.net/sites/default/files/2026-08/qcfy2024_csv.zip`, zip
  sha256 `b8b29b8593f78aa51c48332c47d2d92fa5bbecf5346570acb45e26f2d9ebd2b5`, member
  `qc_pub_fy2024.csv`, CSV sha256
  `e871a8e9caca0be72e2003b09bdf71e1d020984b52289d2b74c4c6b88c4f793b`. The FY2023
  pin records no CSV hash yet. The loader refuses unpinned fiscal years outright
  and offers no override.
- Postings are replaced, not edited. USDA re-posted the FY2024 files on
  2026-08-18 to correct the `FYWGT` and `HWGT` weighting variables, replacing the
  May 2026 posting (`2026-05/qcfy2024_csv.zip`, sha256
  `0f3230a4318307d3088382546095eebfde03e781da6f65c9eac7f077bd4263f4`) that the
  July 2026 runs used. A cell-by-cell diff of the two CSVs found the same 1,177
  columns and 44,891 rows in the same order, with changes only in `HWGT` and
  `FYWGT` (16,948 rows) and `HWGT_OLD` and `FYWGT_OLD` (10,072 rows); `FSBEN` and
  every input the replay reads are identical, so the re-pin moves only the
  HWGT-weighted totals. Re-pin the same way when a posting is replaced: download
  both, diff every column, and re-pin only if no benefit or input column moved.
  A re-pin records the zip hash and the CSV hash together; `fetch-puf` prints
  both.
- On every load, the loader reads the CSV it found into memory, compares the
  sha256 of those bytes with the pin's `csv_sha256`, and parses the same bytes,
  so a write to the file after the check never reaches the parser. A CSV from
  another posting stops the load with an error that names the file and both
  hashes, and the loader downloads nothing to replace it. To recover, run
  `uv run scripts/snap_qc_replay.py fetch-puf --archive-dir <dir>
  --data-dir=<the directory that holds the file>` from the repository root
  (section 10, Data). It rewrites the file with a verified extraction, reuses
  the zip in the archive directory when that zip's sha256 matches the pin, and
  otherwise downloads the posting. You can also point
  `AXIOM_SNAP_QC_DATA_DIR` at a directory that holds the CSV extracted from the
  pinned zip, from `fetch-puf` or your own unzip, or delete a stale file from
  the default cache so the next `load_qc_units` call downloads the pinned
  posting. The loader neither reads nor downloads a CSV for a year whose pin has
  no `csv_sha256` (FY2023), and the comparison runner checks the year the same
  way before it looks for the file, so a suite set to FY2023 stops with that
  error and re-emits nothing. `uv run scripts/snap_qc_replay.py fetch-puf
  --fiscal-year 2023 --archive-dir <dir> --data-dir=<dir>` checks that year's
  zip and prints its CSV's sha256 for the pin.
- The host has answered HTTP 403 to clients that do not look like a browser.
  The loader's lazily imported `requests` call names itself
  `axiom-oracles-snap-qc/1 (+https://axiom.org)`, sends no referer and does
  not pose as a browser. It follows the host's redirects, as `requests` does
  by default, and sends each hop the same label and no referer. `requests`
  streams every hop but reads the body of each redirect response before it
  sends the next request, so only the final response's body stays unread
  until the loader has its status. When the final response has status 401,
  403 or 429, the download stops with `SnapQcDownloadRefused` before it reads
  that body or keeps or extracts anything, and it retries nothing. The error
  message names the pinned posting and, when `requests` followed a redirect,
  the URL that answered. It prints each URL as its scheme, host, port and
  path, without userinfo, path parameters after `;`, query or fragment, since
  a redirect can carry credentials or a session identifier there. A token
  inside a plain path segment still prints, and the error's `response_url`
  holds the full URL. The remedy is a stored copy of the
  pinned zip: put it at `ARCHIVE/<zip sha256>.zip` and run
  `uv run scripts/snap_qc_replay.py fetch-puf --fiscal-year {YYYY}
  --archive-dir ARCHIVE --data-dir=<dir>`, which checks the zip against the
  pin and downloads nothing. For a year whose pin records `csv_sha256`, it
  also checks the extracted CSV against that hash; pass `<dir>` as `data_dir`
  or set `AXIOM_SNAP_QC_DATA_DIR` to it, and a directory that already holds
  a matching CSV works as well. For FY2023, whose pin records none, it
  prints the extracted CSV's sha256 to record as the pin's `csv_sha256`, and
  the loader reads no FY2023 CSV until someone records it.
- In CI, the replay lane keeps the pinned zip in `puf-archive` and caches
  that directory under `puf_cache_key`. A `fetch-puf` step downloads the
  posting whenever the directory holds no zip that matches the pin: in the
  prepare job when the cache missed, and in any job that runs with a
  restored zip that fails its sha256 check, even on a cache hit, since
  `fetch-puf` deletes that zip and downloads the posting. The replay legs and
  the live-tests job need the prepare job, so they run only after its
  `fetch-puf` step succeeded, and they stop at their restore step on a cache
  miss. While the host refuses the loader, each step that downloads fails
  with `SnapQcDownloadRefused`; when the prepare job's step fails, the replay
  legs and the live-tests job do not run. A later download that succeeds
  fills an empty archive directory, and a prepare job that then succeeds
  after a cache miss saves that directory under the key. A cache hit is
  never saved again, so an entry whose zip fails its check stays until it is
  deleted or evicted, or a re-pin changes the key. Until then, each
  `fetch-puf` step that runs with that entry restored tries the posting. The
  prepare job runs its step only after its earlier steps succeed. The replay
  legs and the live-tests job run theirs only when the whole prepare job
  succeeded, including the engine steps after its download, and the
  live-tests job does not run in a call that publishes.
- When the `data_dir` argument or `AXIOM_SNAP_QC_DATA_DIR` names a
  directory, the loader reads that directory
  and stops with an error when the directory lacks the CSV; it never falls back
  to the default cache or downloads. With neither set, for a year whose pin
  records `csv_sha256`, it reads `~/.cache/axiom-oracles/snap-qc/` and
  downloads into it when the cache lacks the CSV; for FY2023, whose pin
  records none, it stops before it looks in the cache. It looks in that
  cache for the CSV only, never for a zip. It checks
  the zip after a download and the CSV on every load.
  Loaders that start together on an empty default cache take turns on a lock
  file beside the CSV, `.qc_pub_fy{YYYY}.csv.lock`: the first downloads the
  posting, and the others wait and then read the file it wrote. When that
  loader's download, extraction or rename fails, the next loader to take the
  lock tries again. The loader
  opens the lock file write-only with `O_NOFOLLOW` and refuses a lock file
  that is a symlink or anything else but a regular file. On a platform that
  has `fcntl` but no `O_NOFOLLOW`, it stops with an error before it creates
  the cache directory or downloads. On a platform without `fcntl`, such as
  native Windows, the loader takes no lock, so loaders that start together
  there can each download the posting.
  When the CSV name already holds a regular file, an extraction checks the
  member against `csv_sha256` first and writes nothing when the check fails.
  It then rewrites the file in place, so the file keeps its inode, owner,
  group, ordinary permission bits, ACLs and hard links, and the refresh needs
  write permission on the file, not on the directory. The filesystem may
  clear the file's set-user-ID and set-group-ID bits on the write, as it may
  on any in-place write. A rewrite that stops after it
  truncates the file and before it writes every byte leaves an incomplete
  copy, which the loader refuses on its hash check; running `fetch-puf` again
  rewrites it. Otherwise the extraction, lazy or from `fetch-puf`, writes a
  partial file of its own beside the CSV and renames it into place; when a
  step fails, it tries to delete the partial file before the error
  propagates. The rename
  replaces a symlink at the CSV name and leaves the symlink's target as it
  was. A new CSV takes the mode the process gives any new file: 0644 under
  umask 022, unless a default ACL on the directory shapes it. The
  engine-gated live test and a local real run pick up the file through
  `AXIOM_SNAP_QC_DATA_DIR`.
- The fy-2024-cola modules are on rulespec-us main (rulespec-us#760, merged
  2026-07-09), so any current main checkout serves. Point
  `AXIOM_SNAP_QC_RULESPEC_ROOT` at it when it is not the workspace default, and
  `AXIOM_SNAP_QC_AXIOM_BINARY` at a built engine when the default debug-path
  resolution does not apply. The `scripts/run_comparison.py <st>-snap-qc` runner
  honors both alongside the yaml parameters. Absent any of the three
  prerequisites it re-emits the committed dashboard report, and that report's
  provenance carries `reemitted_report: true` and no `rulespecs` entry. A real
  run's provenance lists the rulespec-us SHA it ran against under `rulespecs`.
  The report's `summary.provenance.qc_csv` records the name, sha256 and size of
  the CSV the loader read, and a real run's `provenance.oracle.csv_sha256`
  repeats that hash beside the pinned zip's `url` and `sha256`.
  A re-emission is never published over a committed report from a real run.
  The affected map lists only rulespec-us for these suites, because the overlay
  copies both `us/` and `us-<st>/` out of that one checkout, so staleness is
  judged against the one SHA a real run records.

## 6. The fiscal-year gap and the overlay

The state SNAP compositions import fy-2026 COLA modules. The pinned Axiom engine
checks both inclusive version bounds: `effective_from <= period.start` and, when
an end is set, `period.start <= effective_to`. It selects the latest applicable
`effective_from`; period end is ignored. The federal-regulation (7 CFR 273) and
Colorado-manual (10 CCR 2506-1) chain is snapshot-dated `2025-10-01`, so the chain
has no applicable version at a true FY2024 period. True-period FY2024 evaluation
is impossible today. Broadly re-dating the chain without per-provision legal research
would fabricate legislative history, so it was rejected (filed upstream: snapshot
dating breaks historical-period evaluation).

The pilot mechanism instead evaluates an FY2024-parameter composition at the nominal
period `2026-01`. Its overlay spec enables the window mapping:

```yaml
version_windows:
  source_fiscal_year: 2024
```

The build then applies these changes:

- fy-2024-cola modules (under `us/policies/usda/snap/fy-2024-cola/` —
  `maximum-allotments.yaml`, `deductions.yaml`, `income-eligibility-standards.yaml`)
  are truthfully dated `effective_from 2023-10-01`, with closed versions ending
  `effective_to 2024-09-30`. A closed FY2024 window has no applicable version at
  `2026-01` until the overlay maps it. Their values come from the FNS FY2024 COLA
  memo (corpus
  `us/guidance/usda/fns/snap-fy2024-cola`, re-archived 2026-07-08 from the Wayback
  capture of the official FNS URL after the earlier archive proved to be a 404 page
  — TheAxiomFoundation/axiom-corpus#281) and are cross-checked
  against tech doc Appendix F (max allotments Table F.5 PDF p.182; deductions Table
  F.3 PDF p.180; income screens Tables F.1/F.2 PDF p.179; minimum benefit Table F.6
  PDF p.182).
- `bridges/rulespec_overlay.py` materializes a patched overlay root from the overlay
  spec `bridges/overlays/us-co-snap-fy2024.yaml`: it copies the referenced prefix
  trees (`us/`, `us-co/`) into a temporary root that reuses the monorepo basename,
  rewrites the SNAP COLA module ids from `fy-2026-cola` to `fy-2024-cola` across the
  sixteen federal and Colorado reg/manual files, and applies four structural YAML
  patches to the Colorado standard-utility-allowance amounts in
  `10-ccr-2506-1/4.407.31.yaml` — heating/cooling 594→560, basic 377→356,
  one-utility 71→67, telephone 97→91 (tech doc Table F.7, PDF p.183). Each patch
  asserts its from-value first, so a moved base repo fails loudly instead of silently
  mispatching.
- `build_overlay` receives `nominal_month()` from `snap_qc_compare` and maps every
  version in the COLA rewrite-target modules from the source fiscal year onto the
  fiscal year containing that month. For `2026-01`, a source window of
  `2023-10-01` through `2024-09-30` becomes `2025-10-01` through `2026-09-30`.
  An absent end stays open; formulas and values stay unchanged. The mapping
  rejects top-level formula/window fields on mapped rules and requires exactly
  one version for each mapped rule that has versions, starting on the source
  fiscal year's first day and ending on its last day or remaining open. It raises
  `OverlayDriftError` if the source shape or window moves. The engine then runs
  with `AXIOM_RULESPEC_REPO_ROOTS` set to the overlay root alone: the engine unions
  module ids across roots rather than
  shadowing, so a sparse overlay in front of the real monorepo would compile both
  COLA years and abort on duplicate rules.
- The same failure follows when the base repo gains a module that imports a COLA
  id directly and the spec does not list it in `rewrite_files`. rulespec-us#1176
  (2026-07-30) added California's modified-categorical-eligibility module, which
  imports `fy-2026-cola/income-eligibility-standards`, and the CA replay stopped
  compiling with a duplicate `snap_net_income_limit_*` rule. After rewriting,
  `build_overlay` now walks the program's import closure inside the overlay root
  and raises `OverlayDriftError` naming every module that still imports an id the
  spec rewrites; the fix is to add those files to `rewrite_files`.
- Caveat, carried in the report provenance and here: the rule *structure* is the
  current-manual snapshot, not the FY2024 manual. The benefit-calculation chain is
  structurally stable FY2024→FY2026 (only parameters moved), but genuine FY2024
  structural drift (for example the FRA-2023 ABAWD age phase-in) surfaces as a
  dispositioned mismatch class, never as a silent error.
- This apparatus is temporary. `TheAxiomFoundation/rulespec-us#759` inverts the
  version chain so historical periods resolve correctly; once it lands, a comparison
  sets a true FY2024 period and the overlay is deleted (§8).

Verification anchor: the proven worked example — one person,
`snap_countable_earned_income` 1000, `household_shelter_costs_incurred` 500,
heating/cooling utility flag true — evaluates to allotment 291, net income 0,
excess-shelter deduction 672, standard deduction 198, HCSUA 560, matching the FY2024
Colorado parameters exactly.

## 7. Conventions the comparisons must respect

- **Whole dollars, zero tolerance.** SNAP allotments and the QC amounts are
  whole-dollar. The benefit matches when both sides, rounded to whole dollars,
  differ by no more than `--tolerance` (default 0). A stage matches when the
  unrounded values differ by no more than `--stage-tolerance`; every registered
  suite sets `stage_tolerance: 0`, so each compared stage must match exactly (the
  bridge CLI and the runner fall back to 1 only when a config omits the key).
  The homeless shelter deduction, statutorily $179.66, is recorded as $180 in
  the QC file (whole-dollar rounding; tech doc Table F.3 note, PDF p.180) — the
  encoding applies it at its nearest-dollar value under the 273.10(e)(1)(ii)(A)
  rounding election, reproducing the file exactly.
- **Utility tiers when standard, `UTIL` when not.** The QC `SUA1` code maps to the
  Colorado composition's utility-allowance flags (heating/cooling, limited,
  single-utility, telephone, none) so the awarded allowance exercises the encoded
  FY2024 amounts — the same "type projection" the `snap_populace` bridge uses for
  oracle parity. But `UTIL` (the QC-applied utility amount) is authoritative: the
  codebook notes SUA1 itself was edited for consistency with UTIL, so when UTIL
  differs from the tier's standard amount (an actual-expense claim, SUA1 = 2, or a
  prorated allowance), the mapper drops the flags and carries UTIL as an incurred
  shelter cost instead.
- **Medical expenses: feed the applied deduction, not the reported excess.**
  `FSMEDEXP` (reported, codebook PDF p.85) is the allowable medical expense *in
  excess of $35*, and `FSMEDDED` (constructed, PDF p.84) is the calculated
  medical deduction in the edited file. The two are equal in
  ordinary states, but in standard-medical-deduction demonstration states
  `FSMEDDED` is a flat standard that can differ from the excess (10 FY2024 rows
  nationally, none in Colorado; Table F.4, PDF p.181). The mapper therefore
  feeds `FSMEDDED + 35` into the engine's `total − 35` rule, which reproduces
  the applied deduction in both kinds of state; only units with an elderly or
  disabled member are entitled, which the engine gates itself.
- **The homeless shelter deduction is a flat path.** `HOMEDED = 3` units receive
  the standard homeless shelter deduction; the QC file zeroes `FSSLTDED` for them
  by construction (codebook PDF p.85), so the mapper raises the composition's
  homeless flags, raises no utility flag, and the engine takes the flat-deduction
  path. First-run finding: the federal 273.10 encoding capped that deduction at the
  stale CFR literal $143 where the statute indexes it ($179.66 in FY 2024) —
  TheAxiomFoundation/rulespec-us#761, fixed by rulespec-us#765 (the cap now binds
  from the fiscal-year COLA policy module).
- **Child support: feed the applied deduction, and net gross only for
  exclusion states.** The engine feed is `FSCSDED`, the constructed
  child-support deduction in the edited file (codebook PDF p.84), in place of
  the reported payment `FSCSEXP`. The two match wherever a payment was allowed,
  but the file carries a row whose reported payment was not allowed as a
  deduction (one in-scope FY2024 New York row: `FSCSEXP` 139, `FSCSDED` 0;
  a second New York row with a reported payment is a standard-benefit SSI-CAP
  unit, whose `FSCSDED` is coded missing and which the loader excludes), and
  `FSCSDED` is what enters `FSTOTDED` (the same applied-amount convention the
  medical feed uses). The state's 7 USC 2014(e)(4) election is the
  jurisdiction's `child_support_convention`: Colorado elects the *exclusion*,
  so its composition removes child support paid from countable gross income
  and the gross-income comparison nets `FSCSDED` out of `FSGRINC`; New York
  and California treat it as a *deduction* through the federal 273.10 /
  2014(e)(6) inputs, and their gross comparison is unadjusted. Net income is
  identical either way.
- **NYSCAP is in scope.** New York's SSI-CAP (`SSI_CAP = 4`, 107 FY2024 rows)
  is not excluded with the other CAP codes: NYSCAP units "went through the
  standard editing process that non-SSI-CAP households undergo" and all SNAP
  deductions apply to them (tech doc, SSI-CAP benefit calculations and the
  SSI_CAP codebook note), so their FSBEN follows the regular benefit
  calculation. The loader keeps `SSI_CAP` 0 and 4 and excludes every other
  nonzero code.
- **Regional SUA schedules are inferred from UTIL.** New York publishes three
  schedules (New York City 992/391/31, Nassau/Suffolk 923/363/31, rest of
  state 819/332/31 in FY 2024) and the public file carries no sub-state
  geography, so the mapper matches the QC-applied `UTIL` amount against the
  encoded schedule to set the region facts. An amount matching no schedule —
  including five in-scope FY2024 New York rows whose `UTIL` is one dollar off a
  schedule amount — rides as an incurred shelter cost, which reproduces the
  file's arithmetic exactly. (Tech doc footnote 20, chapter III, PDF p.33, notes
  that New York's system generates an SUA automatically for certain units, so
  the editors relax the matching test for New York units coded as using the
  HCSUA.) A tier the jurisdiction does not encode at all (California's limited
  and telephone allowances; the chain carries only the 596-dollar
  heating/cooling SUA) falls back the same way.
- **New York's headline is the composition's issued benefit.** The New York
  composition's statutory 2014(e)/2017(a) chain carries cents, while the file's
  constructed values are whole dollars (the QC data record only whole-dollar
  amounts, Table F.3 note a, PDF p.180). The encoded 273.10 chain computes in
  whole dollars under the 273.10(e)(1)(ii)(A) election (rulespec-us#826).
  First-run finding: 33 of 847 New York reviews diverged by exactly one
  dollar through the statutory surface (26 low, 7 high —
  half-dollar shelter fractions and earned-income-deduction cents), filed as
  rulespec-us#830 and fixed by rulespec-us#836, which exposes the issued
  benefit (`snap_benefit`, initial-month aware) on the 273.10 chain and binds
  the chain's shelter and claimed-homeless inputs from New York's own rules.
  The `us-ny` jurisdiction's `output_id_overrides` point the compared benefit
  at that composition surface and the net-income and excess-shelter stages at
  the 273.10 rules (whose whole-dollar values the QC constructed
  intermediates carry); the mapper pins only the chain's three genuine inputs
  (initial month off, thirty-percent rounding election, household size).
- **Arizona's brackets ride the region axis.** FAA6.J.09 sizes the SUA and
  LUA by participant bracket (1–3 / 4+); the overlay patches both amounts
  per tier and the mapper identifies the bracket from the QC-applied UTIL,
  exactly as New York's regions are identified. The engine derives the
  bracket from the unit's own size, so a UTIL matching the *other*
  bracket's standard is unreproducible through the tier flags and rides as
  an incurred shelter cost instead (one FY2024 row: a 3-participant unit
  with the 4+ SUA applied). Arizona's budgetary-unit eligibility is an
  input bridge fed true — every retained review is eligible by
  construction.
- **Maryland's mid-year vintages fall out of UTIL matching.** The FY2024
  file carries October–December 2023 amounts (505/309) and January–
  September 2024 amounts (551/337); the overlay patches the latter, and the
  earlier-vintage rows match no encoded standard, riding their applied UTIL
  as an incurred shelter cost — no special-casing required.
- **California's homeless deduction feeds the claimed-amount input.** The
  CalFresh composition consumes the federal
  `snap_claimed_homeless_shelter_deduction` rather than household facts, so
  `HOMEDED = 3` units feed the file's own applied `HOMELESS_DED` and the
  engine's `min(claimed, indexed maximum)` (nearest-dollar per #826)
  reproduces it. Colorado and New York encode the same four household facts,
  so their flat path rides the flags.
- **Whole-dollar rounding is encoded.** The encoded chain originally carried
  cents (20 percent earned-income deduction, half-income shelter subtraction)
  where the file's constructed values are whole dollars at each step (the
  editing rules take the earned-income deduction "rounded down", PDF p.19);
  when the fractional net crossed a dollar boundary the benefit flipped by
  exactly $1.
  TheAxiomFoundation/rulespec-us#762, fixed by rulespec-us#826: the earned-income
  deduction drops cents and the excess-shelter subtraction rounds to the nearest
  whole dollar per the 273.10(e)(1)(ii)(A) election, matching the file's
  constructed FSERNDED/FSSLTDED/FSNETINC.
- **Elderly/disabled status is a unit-level fact.** The medical deduction and the
  excess-shelter cap waiver key off `FSNELDER`/`FSNDIS` (the file's constructed
  unit-level counts), not off member rows: `members` includes non-participants,
  so a disabled non-member can make a member-derived flag true while the QC
  computation treats the unit as not elderly/disabled (observed once in the
  Colorado sample — the unit's shelter deduction stayed capped). The loader
  carries `unit_has_elderly_or_disabled` from the counts and the mapper prefers
  it, falling back to member facts only when the columns are absent.
- **Replicate weights are not needed for parity.** The QC file ships `HWGT` plus
  replicate weights for design-consistent variance estimation. Per-unit benefit
  reproduction uses neither: `HWGT` is applied only to report a caseload-weighted
  match rate alongside the unweighted one, and the replicate weights — for standard
  errors of population estimates — are irrelevant to whether Axiom reproduces a given
  unit's FSBEN.

## 8. Adding a fiscal year

1. **Pin the file.** Add a
   `SnapQcPin(fiscal_year, url, sha256, archive_member)` without `csv_sha256` to
   `SNAP_QC_PINS` from that year's `qcfy{YYYY}_csv.zip` posting, with the sha256
   of the downloaded zip. From the repository root, run `uv run
   scripts/snap_qc_replay.py fetch-puf --fiscal-year {YYYY} --archive-dir <dir>
   --data-dir=<dir>`, which checks the zip against that pin and prints the
   extracted CSV's sha256, and record that
   value as the pin's `csv_sha256`. Until the pin records it, the loader refuses
   the year, and so do `suites` and `fetch-puf` without `--fiscal-year` once a
   registered suite replays it. FY2023 carries such a pin as a second data
   point.
2. **Encode the COLA.** Add the `maximum-allotments.yaml`, `deductions.yaml`, and
   `income-eligibility-standards.yaml` modules under
   `us/policies/usda/snap/fy-{YYYY}-cola/` to rulespec-us, dated `effective_from
   {YYYY-1}-10-01`, valued from that year's FNS COLA memo and cross-checked against
   the year's Appendix F (Tables F.1, F.2, F.3, F.5, F.6). Mirror the fy-2026 module
   structure so the ids line up.
3. **Point the overlay (or invert).** Until rulespec-us#759 lands, add an overlay
   spec whose `module_id_rewrites` map `fy-2026-cola → fy-{YYYY}-cola`, whose
   `version_windows` block sets `source_fiscal_year: {YYYY}` (§6), and whose
   `parameter_patches` carry that year's per-state SUA amounts (Table F.7). After #759
   lands, skip the overlay entirely: set the comparison's period to the true fiscal
   year and let the engine resolve the dated modules directly.

## 9. Adding a state

1. **Jurisdiction config.** Add a `QcJurisdiction` entry in
   `bridges/snap_qc_compare.py` wrapping `snap_populace.JURISDICTION_CONFIGS`
   `["us-<st>"]`, its fy-2024 composition and test template, `state_fips`, and
   `supported_fiscal_years`. `load_qc_units(..., state_fips=…)` filters the national
   file to that state. Set `child_support_convention` to the state's 2014(e)(4)
   election, map the overlay's SUA patch rules to `(tier, region)` pairs in
   `sua_tier_by_patch_rule` (region `STATEWIDE` for single-schedule states), and
   use `output_id_overrides` where the scored chain differs from the
   composition's ecps surface (§7, New York).
2. **Per-state projections.** `map_qc_unit` dispatches income/resource,
   categorical-eligibility, homeless, and utility-flag projections on the
   jurisdiction; a new state adds its branch to `_income_resource_inputs`,
   `_categorical_inputs`, `_homeless_inputs`, and `_utility_flag_inputs`,
   reusing `snap_populace.project_deduction_inputs`' existing per-state
   deduction dictionaries. Pre-flight the state's QC subset first with the
   committed reference script — it replicates the file's benefit arithmetic in
   pandas over the file's own inputs, predicting the replay ceiling and
   profiling `UTIL`/`SUA1`/`HOMEDED`/`CAT_ELIG`/child-support quirks before
   any engine run:

   ```bash
   uv run --with pandas scripts/snap_qc_preflight.py --state-fips 36
   # new states: --sua tier=amount ... straight from Table F.7
   ```
3. **Unbound engine inputs.** A composition that leaves imported-module inputs
   unbound (New York's federal shelter chain) surfaces them as `missing input`
   engine errors on first run; pin each by full legal reference to the value
   the composition's own chain computes, so both chains always agree.
4. **SUA sources.** The state's standard utility allowances come from tech doc
   Appendix F, Table F.7 (PDF p.183) cross-checked against the state's FNS SUA memo or
   state manual; encode them as the overlay's parameter patches (or as fy-{YYYY}-cola
   state modules once #759 lands). Some states publish tiered SUAs by household size
   (Arizona, Hawaii) — encode the tier the composition selects.
5. **Special-program caveats.** Check the state against the demonstration and CAP
   tables before trusting its deduction chain. Standard-medical-deduction-demonstration
   states (Table F.4 / Table III.4, PDF p.181 / printed p.34) need the §7 medical
   transform — the applied-deduction feed already covers them (California).
   SSI-CAP states (Tables F.9–F.23) and MFIP (Minnesota only) are excluded
   per §4 because their benefits bypass the deduction chain — except NYSCAP
   (§7), which follows the regular rules and stays in scope. A state that
   standardizes shelter for SSI-CAP (Table F.23, PDF p.192) has those
   deductions coded missing and must not be scored on them.

## 10. The live CI replay

The weekly matrix (`comparisons.yml`) and the 6-hourly affected rerun
(`affected-rerun.yml`) used to dispatch the snap-qc suites to bare runners.
Those runners have no engine binary and no QC public-use file, so every leg
re-emitted the committed dashboard report (`provenance.reemitted_report:
true`) and passed whether or not the replay still worked. That is how California's replay could
stop compiling after rulespec-us#1176 (2026-07-30) with nothing failing: the
new modified-categorical-eligibility module imports `fy-2026-cola`, which the
CA FY2024 overlay did not rewrite, and the engine rejects the duplicate
derived rule `snap_net_income_limit_100_percent_fpl_48_states_dc`. The
suites now declare `ci: snap-qc-replay` (TX, pending, `ci: manual`), which
keeps them off both bare matrices.

`.github/workflows/snap-qc-replay.yml` actually runs the suites. It fires on
Mondays at 07:17 UTC and on demand (`workflow_dispatch`, with optional
`suites` and `rulespec_us_ref` inputs). A failing leg is the output. The lane
never commits; each report and its replay log are uploaded as workflow
artifacts.

- **Affected rerun.** When rulespec-us moves, `affected-rerun.yml` calls this
  workflow (`workflow_call`) for the stale `ci: snap-qc-replay` suites, with
  `publish: true` and `run_kind: affected-rerun`. Each leg then checks out
  `main` over the published data baseline (`scripts/oracle_data.py
  materialize --baseline`) before it replays. A leg whose report passes
  `check` packs it with `scripts/commit_refreshed_report.sh --pack`, which
  vets it as for any refresh, and uploads the bundle as `refreshed-<suite>`.
  The rerun's single `publish` job applies it to the `oracle-data` branch
  with the bare legs' bundles. A leg that diverges, errors, or re-emits packs
  nothing: its published report stays as it was, and the failed leg is the
  alarm. Live tests are skipped on these calls.
- **Rolling back a bad publish.** A revert on `oracle-data` alone doesn't
  stick: it restores provenance at the old rulespec-us commit, so the next
  6-hourly run selects those suites as stale and republishes them. Stop the
  route first, then revert:
  1. On `main`, disable `affected-rerun.yml`, or set the affected suites back
     to `ci: manual` and regenerate `comparisons/affected_map.json`.
  2. Revert the bad `data: refresh` commit on `oracle-data`. That one commit
     carries the affected reports, CO's case corpus under
     `dashboard/public/data/cases/co-snap-qc/`, and the derived snapshot and
     certificate outputs, so the revert restores them together.
- **Engine.** It builds `axiom-rules-engine` at `axiom_artifact_rules_engine_ref`,
  the pin in rulespec-us `.axiom/workflow-toolchain.toml` that
  `program-artifacts.yml` also builds. The build is
  `cargo build --release --locked --bin axiom-rules-engine`, cached per ref
  and Ubuntu release (`ImageOS`). Every job selects `ubuntu-24.04` rather
  than `ubuntu-latest`, so a binary cached on one Ubuntu release is never
  restored on another.
  The validation pin (`axiom_rules_engine_ref`) cannot load the chain: it
  refuses the `fy-2024-cola` modules' plural `corpus_citation_paths`. The
  artifact pin predates `compile-composed`, so every compile takes the legacy
  `compile --program` fallback in `axiom_oracles/engine_compat.py`.
- **rulespec-us.** The `prepare` job resolves one commit (`main` unless
  dispatched otherwise), and every leg checks it out into a directory named
  `rulespec-us`. The name matters. The overlay copies the tree under the
  checkout's basename, and the engine resolves `us:` imports only from a root
  named `rulespec-us` (or `rulespec-us-<suffix>`). Under another name the
  staged copy cannot serve its own `us:` imports: the compile fails, as it
  did locally with a differently named checkout, or it could resolve against
  some other discoverable rulespec-us tree.
- **Data.** `scripts/snap_qc_replay.py fetch-puf` calls
  `populations/snap_qc.fetch_pinned_puf_extraction`, which keeps the verified
  zip in the archive directory under its pinned sha256 and checks the zip
  against `SNAP_QC_PINS` before every extraction, so it never extracts a
  restored zip it has not verified. The workflow caches that directory under
  `puf_cache_key`, which hashes each pin's `url` and zip `sha256`, so a re-pin
  to another posting changes the key and a change to `csv_sha256` alone keeps
  it. `fetch-puf` checks each extracted CSV against the pin's `csv_sha256` when
  the pin records one and prints the sha256 and size the extraction computed,
  and the replay's loader checks the CSV again before it reads a row.
- **Run.** Each leg runs
  `run_comparison.py <suite> --summary --require-live --output-dir <dir>`
  with `AXIOM_SNAP_QC_RULESPEC_ROOT`, `AXIOM_SNAP_QC_AXIOM_BINARY`, and
  `AXIOM_SNAP_QC_DATA_DIR` set. With `--require-live`, a runner that would
  have re-emitted exits nonzero, and `run_comparison.py` publishes no report
  and no dashboard copy. The skip reason is printed just above the exit.
- **Gate.** `scripts/snap_qc_replay.py check <suite>` then fails the leg
  unless:
  - the report was computed in this run: not re-emitted, and the replay log
    records writing it and records no failure;
  - it has at least one case;
  - benefit mismatches, error cases, and error rows are all zero;
  - the report lists every stage concept the suite's replay compares, the
    benefit included, and repeats none, so an empty, partial, or shadowed
    concept list cannot pass;
  - every stage concept was compared on every case, with no divergence and no
    missing side (a stage can diverge while the benefit still matches);
  - it ran against the resolved rulespec-us SHA and the pinned engine binary.

  A failing leg carries an `::error` annotation that names the suite and
  every failed check. It then adds either the first benefit-mismatch cases
  (case id, first divergent stage, QC versus Axiom values) or the exception
  the replay raised. The report keeps no per-case rows for a stage that
  diverges while the benefit matches, so that failure shows as counts.
- **Suites.** `REQUIRED_SUITES` in `scripts/snap_qc_replay.py` lists the six
  states whose compositions are on rulespec-us main (CO, NY, CA, AZ, GA,
  MD). They run unless a dispatch restricts the selection, and a selected
  suite whose composition moved fails its leg instead of leaving the
  matrix. `PENDING_SUITES` holds TX (rulespec-us#888), which joins
  automatically, with a warning to promote it, once its composition exists in
  the checkout. `tests/test_snap_qc_replay.py` fails CI if a registered
  snap-qc suite appears in neither list.
- **Live tests.** A parallel job runs the PUF row-count test, the engine-backed
  worked example, and `test_live_overlay_closure_resolves_once_at_the_nominal_month`
  for each of the six `REQUIRED_SUITES` states. The closure test uses a real
  rulespec-us checkout and checks version windows and unchanged COLA formulas and
  values. Texas stays out of these closure cases while `tx-snap-qc` is in
  `PENDING_SUITES`. The tests skip unless their inputs are provided; the job
  requires all eight cases to run and fails on any skip.

To reproduce a leg locally, point the three variables at your checkouts.
Start from an empty report directory and pass `check` the replay log.
`check` then requires the log to record writing the report it checks, so a
report left in the directory by an earlier run cannot pass. `run_comparison.py` also rewrites
the working copy of the suite's dashboard report, so restore it afterward.

```bash
uv run scripts/snap_qc_replay.py fetch-puf \
  --archive-dir ~/.cache/axiom-oracles/snap-qc/archives --data-dir /tmp/snap-qc-data
rm -rf /tmp/snap-qc-reports && mkdir -p /tmp/snap-qc-reports
AXIOM_SNAP_QC_RULESPEC_ROOT=~/TheAxiomFoundation/rulespec-us \
AXIOM_SNAP_QC_AXIOM_BINARY=<engine at the artifact pin>/target/release/axiom-rules-engine \
AXIOM_SNAP_QC_DATA_DIR=/tmp/snap-qc-data \
  uv run scripts/run_comparison.py ca-snap-qc --summary --require-live \
    --output-dir /tmp/snap-qc-reports 2>&1 | tee /tmp/snap-qc-reports/replay.log
uv run scripts/snap_qc_replay.py check ca-snap-qc \
  --report-dir /tmp/snap-qc-reports --log /tmp/snap-qc-reports/replay.log
git checkout -- dashboard/
```

## Track record

Colorado FY2024 is the pilot. The overlay compiles the existing
`us-co/policies/cdhs/snap/fy-2026-benefit-calculation.yaml` under the FY2024
parameters and reproduces the worked example above — allotment 291, standard
deduction 198, excess-shelter deduction 672, HCSUA 560 — to the dollar. Running the
full 856-review Colorado subset gives a benefit match rate and a stage-keyed
mismatch taxonomy, so an encoding gap shows up as a dispositioned class against
the file's calculated values. Colorado's first run scored 816/856 and surfaced
two federal encoding findings (the stale homeless-cap literal, rulespec-us#765,
and the whole-dollar computation, #826) plus one mapper fix before reaching
856/856; all six compared values have been scored at zero tolerance since 2026-07-12
(details at the end of this section).

New York, California, Arizona, Georgia, and Maryland joined for FY2024 on
the same arc. California's first committed run (2026-07-12, rulespec-us
`b53ce208`) matched 883/883 benefits, with the other five compared values
within the $1 stage tolerance then in force; the federal chain fixes Colorado surfaced carried
over intact. New York's first run, recorded in the #269 description and not
committed, scored 814/847: all 33 divergences were the one-dollar
whole-dollar class through the composition's statutory-chain surface (§7).
Scoring the 273.10 regulatory chain took the suite to 847/847, including all
107 NYSCAP units, in its first committed run (2026-07-12, rulespec-us
`b53ce208`, also at the $1 stage tolerance). Every committed real run of the
two suites since the 2026-07-12 zero-tolerance run against rulespec-us
`2e3e0821`, through the 2026-09-22 run against `f43dec52`, matched all 5,298
California and 5,082 New York comparisons (six concepts per review) at zero
tolerance.

Arizona, Georgia, and Maryland (rulespec-us#842) each encoded their FY2026
SUA amounts from primary sources and a composition on the 273.10 chain
before their suites ran. Their first committed runs (2026-07-12, rulespec-us
`2e3e0821`) already used zero stage tolerance, and Georgia matched all 945
reviews and Maryland all 722 on every compared value. Arizona's one
divergence on its first run (921/922, described in #273 and not committed)
was a bracket-inconsistent UTIL row (§7), resolved by a mapper convention.
Every committed real Arizona run matched all 5,532 comparisons (922 reviews
× six concepts) at zero tolerance.

The Colorado pilot in detail. The first run (2026-07-08, rulespec-us
`67cd1000`) matched 816 of 856 benefits with every residual
classified; the classifications surfaced two defects in the federal 273.10
encoding — the stale $143 homeless-deduction literal (rulespec-us#761 → #765)
and the missing whole-dollar rounding steps (rulespec-us#762 → #826) — plus
one mapping refinement in this repo (unit-level elderly/disabled status, §7).
With the two upstream fixes merged and the mapper refined, the 2026-07-11 run
against rulespec-us `b53ce208` matched all 856 benefits at zero tolerance and
all 4,280 stage comparisons (five stages × 856) within the $1 stage tolerance
that run used (`tolerance: 1.0` on each stage concept). That report survives in
git history as `git show d34aa6fa0:dashboard/public/data/axiom-snapqc-co-snap.json`;
the `reports/axiom-snapqc-co-snap-0-2026-07-11.json` copy that #268 committed
left `main` in the #325 merge on 2026-07-25 (`reports/*.json` is git-ignored).
#273 set `stage_tolerance: 0` on 2026-07-12. Four committed real runs since
then each matched all 5,136 comparisons (six concepts × 856 reviews) at zero
tolerance: 2026-07-12 against rulespec-us `2e3e0821`, 2026-07-13 against
`04d9d7cc` and `c739eade`, and 2026-09-22 against `f43dec52`, which is the
committed dashboard report today. The committed versions in between are
re-emissions of those runs. The provenance of those reports names
the rulespec-us SHA but records the engine binary and rulespec root only as
absolute paths on the machine that ran it, with no engine commit. A replay
now records the engine's commit and SHA-256 in `provenance.engine` and no
local path (TheAxiomFoundation/axiom-oracles#584). The dispositions ledger
for the suite is empty: every divergence either exposed a real defect (fixed
upstream, in public pull requests) or a documented mapping subtlety (encoded
in §7).
