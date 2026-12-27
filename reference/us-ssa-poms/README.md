# Saved pages of SSA's operations manual

These are twelve pages of the Social Security Administration's Program Operations Manual System (POMS). The text is SSA's own, and each file is the page as SSA served it on the day it was captured.

`known-source-conflicts.yaml` in rulespec-us quotes them. The pages are here for its check, which fetches a page at a fixed commit, compares the SHA-256 and looks for the quote word for word. Worked cases for eight of its entries are in `tests/test_source_conflict_worked_cases.py`.

Don't edit a page: the check compares every byte. A newer version of a page gets a file of its own.

| Section | Title | Transmittal | Effective from | Captured | File | SHA-256 |
| --- | --- | --- | --- | --- | --- | --- |
| [GN 02603.045](https://secure.ssa.gov/poms.nsf/lnx/0202603045) | Deductions Because of Dual Entitlement | TN 15 (09-25) | 2024-03-05 | 2026-10-12 | `poms_gn_02603_045.html` | `99d515b4e1e635e91c489bb65f4d59f15c2d8e2a6935275f83b4b3030681549e` |
| [GN 02603.050](https://secure.ssa.gov/poms.nsf/lnx/0202603050) | Computing Deductions Before Reduction | TN 15 (09-25) | 2023-07-11 | 2026-10-12 | `poms_gn_02603_050.html` | `4b151ca0a071fb5cb42393b541d1e0bb0459e5734923988e132efa43f6c322d0` |
| [RS 00209.001](https://secure.ssa.gov/poms.nsf/lnx/0300209001) | Entitlement and Non-Entitlement Provisions for Parent’s Benefits | TN 8 (06-21) | 2021-06-22 | 2026-10-12 | `poms_rs_00209_001.html` | `1655746c729459a578d09e2653ce2b5b58069119fa5efd9fdbf2e6437d024bb7` |
| [RS 00209.015](https://secure.ssa.gov/poms.nsf/lnx/0300209015) | Payment Provisions for Parent's Benefits | TN 5 (08-11) | 2012-11-08 | 2026-10-12 | `poms_rs_00209_015.html` | `f2892dcc142f79e773d701b5c10b0583cf05990cbd391e12a0e57c1c06855c07` |
| [RS 00615.003](https://secure.ssa.gov/poms.nsf/lnx/0300615003) | Full Retirement Age | TN 24 (09-02) | 2004-05-21 | 2026-10-12 | `poms_rs_00615_003.html` | `935b391658a9f94117fde850fa4eb88293eb9ac5f19e05a5b9f946c4e15e6c2d` |
| [RS 00615.201](https://secure.ssa.gov/poms.nsf/lnx/0300615201) | Reduced Spouse's Benefits | TN 53 (12-23) | 2023-12-07 | 2026-10-12 | `poms_rs_00615_201.html` | `d2a38cb3b36bc3f1637106805a6c39037b7e421f2b434364dbcf207eeaa5bc92` |
| [RS 00615.482](https://secure.ssa.gov/poms.nsf/lnx/0300615482) | Requirements for Adjustment of Reduction Factor (ARF) — Crediting Months | TN 76 (08-24) | 2024-08-06 | 2026-10-12 | `poms_rs_00615_482.html` | `8b579019f4e8d0111175b9756ddaa688317026c7db68faefbdf7b322571cdad0` |
| [RS 00615.491](https://secure.ssa.gov/poms.nsf/lnx/0300615491) | ARF Processing After 1977 for a Reentitled Actuarially Reduced Spouse | TN 49 (12-23) | 2023-12-06 | 2026-10-12 | `poms_rs_00615_491.html` | `6bccc5680188c727cf68914ecc907b6c41d58b97aab62e2f26d1798ea735de5b` |
| [RS 00630.400](https://secure.ssa.gov/poms.nsf/lnx/0300630400) | Summary of Saving Clauses | TN 5 (12-23) | 2012-06-28 | 2026-10-12 | `poms_rs_00630_400.html` | `e6242ec12c64aafba782e5c37a8cfea09f65820ef05b30b8a3bf2a50ecc03d61` |
| [RS 02501.030](https://secure.ssa.gov/poms.nsf/lnx/0302501030) | Applying the Monthly Earnings Test (MET) | TN 37 (11-23) | 2012-07-03 | 2026-10-12 | `poms_rs_02501_030.html` | `92fe687bc11c8ff8d66f5779a5f0c88298f1f1d6684baf85d10b0c8c1c5760ec` |
| [RS 02501.080](https://secure.ssa.gov/poms.nsf/lnx/0302501080) | Calculating Excess Earnings | TN 39 (11-23) | 2023-11-08 | 2026-10-12 | `poms_rs_02501_080.html` | `cedc11dfbf44d23bea4f4f0974ee35caef4fef602d38dfcb3e2c479ec87ab962` |
| [RS 02501.140](https://secure.ssa.gov/poms.nsf/lnx/0302501140) | Spouse or Child Entitled to Childhood Disability Benefits (CDB) or Mother's/Father's Benefit on Another Earnings Record (ER) | TN 41 (11-23) | 2023-11-09 | 2026-10-12 | `poms_rs_02501_140.html` | `57435f8afe81ca71757bc8d29e2885c73d83ed554dbcd095579f1e2e1c3c7e80` |
