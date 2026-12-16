# SNAP State Encoding Inventory

Current as of 2026-06-02. This is an implementation inventory. It does not claim
that the listed rules are fully comparable to PolicyEngine.

Disclosure: Max Ghenis is CEO of both the Axiom Foundation and PolicyEngine.

## Dashboard / Program Coverage

We checked the five program paths and the Colorado runner against the comparison
configurations. We did not rerun the June 2 comparisons or assess current readiness.

| State | Status | Notes |
| --- | --- | --- |
| CA | Dashboard SNAP clean | Direct encoder comparison path; 0 current mismatches. |
| NY | Dashboard SNAP clean | Direct encoder comparison path; 0 current mismatches. |
| CO | Dashboard SNAP clean | `comparisons/co-snap-ecps.yaml` specifies `axiom-encode-snap-ecps-compare` without an `axiom_program` parameter. In the historical comparison, the `axiom-programs/us-co/snap/fy-2026.yaml` wrapper compiled and the generic adapter ran without engine errors, but the full generic household-level run had 276 mismatches across 1,388 comparisons for 694 CO households. The direct encoder comparison was clean. The dashboard used the encoder-backed SPM/SNAP-unit projection, with no mismatches over 730 units. |
| NC | Promoted SNAP | `axiom_program` points to `rulespec-us/programs/us-nc/snap/fy-2026.yaml`. Remaining non-TANF issue is annual-FPG vs FY2026 monthly SNAP table treatment. |
| SC | Promoted SNAP | `axiom_program` points to `rulespec-us/programs/us-sc/snap/fy-2026.yaml`. Remaining residuals include PE categorical treatment and TANF income. |
| AL | Merged SNAP | `axiom_program` points to `rulespec-us/programs/us-al/snap/fy-2026.yaml`. Current residuals are 21 PE TANF-in-SNAP-income cases, 1 PE-only income/categorical case, 1 Axiom-only threshold/disqualification case, and 1 PE-greater amount edge. |
| TN | Merged SNAP | `axiom_program` points to `rulespec-us/programs/us-tn/snap/fy-2026.yaml`. Current residuals are 30 PE Families First/TANF-in-SNAP-income cases and 1 PE-greater amount edge; five eligibility residuals also include PE Families First/TANF. |
| MA | Merged SNAP | `axiom_program` points to `rulespec-us/programs/us-ma/snap/fy-2026.yaml`. HCSUA and categorical/standard income rollup are wired; remaining gaps are TAFDC/TANF and missing categorical service/source facts in ECPS. |

## Other Local State RuleSpec Repos

| State | Local SNAP signal | Readiness |
| --- | --- | --- |
| AZ | SNAP deduction and utility eligibility surfaces, including utility allowance eligibility and dependent-care deductions. | Useful for targeted shelter/utility work; not a full SNAP program yet. |
| FL | Substantial human-services corpus with food assistance / TCA technical pages, including categorical eligibility. | Promising next first-pass composition candidate, but needs program assembly and source-input alias review. |
| ID | Mostly definitions and administrative food stamp material. | Low immediate comparison value. |
| NH | Administrative SNAP notice delivery rule. | Low immediate comparison value. |
| OK | No usable local SNAP YAML found. | Not ready. |
| DE | No usable local SNAP YAML found. | Not ready. |

## Next Practical Moves

1. For CO, add source-backed mappings from the generic composed program outputs
   to the federal SNAP dashboard concept IDs before switching the dashboard off
   the current clean encoder-backed comparison path.
2. For FL, build a first-pass composed SNAP program from the existing categorical
   and food-assistance corpus, then run full ECPS before attempting fixes.
3. For AZ, use the encoded utility/deduction surfaces to improve shelter-cost
   modeling only after a state amount source is available.
4. Continue avoiding TANF/Families First/TAFDC synthetic projection. Those gaps
   should remain visible until the relevant cash-assistance programs are modeled
   or an explicit source-backed input is available.
