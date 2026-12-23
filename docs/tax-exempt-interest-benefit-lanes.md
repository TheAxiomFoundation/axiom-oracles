# Tax-exempt interest in the benefit lanes

Household Cases carry `Concepts.TAX_EXEMPT_INTEREST_INCOME` (Form 1040 line 2a, mostly state and municipal bond interest) alongside taxable `Concepts.INTEREST_INCOME` (line 2b). PolicyEngine receives both. The Axiom projection treats the two lines alike within each program when the underlying asset, filing requirement and household inclusion stay the same. For Medicaid a change in taxable income can itself change a dependent's filing requirement.

## Summary

| Program | Suites | Counts interest? | Axiom input projection |
|---|---|---|---|
| SNAP | al, az, ca, ga, ma, nc, ny, sc, tn | Yes | Both interest facts in every SNAP income slot |
| SNAP | fl | No for interest on countable assets (state option) | Both interest facts. Neither engine applies Florida's exclusion yet (rulespec-us#1646, policyengine-us#10080) |
| TANF | al, ca, co, de, mn, ny, wa | Yes | Both interest facts in each state's income slots |
| TANF | az | Yes, when paid out | Both interest facts, as an upper bound |
| TANF | ga | No | Neither interest fact; dividends stay |
| TANF | ks | Yes | No income slot; the suite compares only the maximum benefit |
| SSI | ssi | Depends on the resource | Omits interest and dividends under the countable-resource assumption |
| Medicaid MAGI | medicaid-magi-co | Yes | Both interest facts for tax-unit heads and spouses |

PolicyEngine counts taxable and tax-exempt interest in all four programs (`interest_income` adds the two; Medicaid MAGI adds tax-exempt interest to adjusted gross income). Where the law does not, we filed a PolicyEngine issue: SSI (PolicyEngine/policyengine-us#10079), Florida SNAP and TCA (#10080) and Georgia TANF (#10081).

Household Cases keep one SPM unit across recorded returns. The PolicyEngine
runner supplies rent as SPM `housing_cost` and as `pre_subsidy_rent` on the
same member selected before splitting returns. New York and Arizona TANF
sum that person input. The runner supplies no SPM `childcare_expenses`
input, even on a single return. Household benefits can still be calculated
when an expense cannot be assigned to a return.

## Sources

The original #567 research recorded the quotations on 2026-10-10, using official sources where available and Cornell LII otherwise. The review corrections below link to the relevant provisions, including the complete California qualification. Each edition or revision date comes from the source.

## SNAP

**Federal rule.** 7 CFR 273.9(b)(2)(v) ([eCFR](https://www.ecfr.gov/current/title-7/section-273.9), current 2026-10-01) lists as unearned income:

> Payments from Government-sponsored programs, dividends, interest, royalties, and all other direct money payments from any source which can be construed to be a gain or benefit.

No exclusion in 273.9(c) turns on federal tax treatment. A state may go further under 273.9(c)(19): "At the State agency's option, any types of income that the State agency excludes when determining eligibility or benefits for TANF cash assistance".

**States that follow the federal rule.**

| State | Text | Source |
|---|---|---|
| AL | "dividends, interest, royalties" (unearned income list); the $30-a-quarter irregular-income exclusion begins "Other than interest income" | DHR SNAP Points of Eligibility Manual, ch. 9, §901 B.5 and §902(10) |
| AZ | "For NA, interest payments are countable as unearned income regardless of how the payments are received." | DES CNAP Manual, FAA4, Interest Payments (revised 2025-10-27) |
| CA | "Payments from government-sponsored programs, dividends, interest, royalties" | CDSS MPP 63-502.146 |
| GA | Interest: "UNEARNED-Income received on investments.", treatment I (included) | DFCS SNAP Policy Manual §3420, Chart 3420.2 (effective November 2025) |
| MA | "Interest income is countable unearned income in SNAP"; tax forms are read for "Taxable and Tax-Exempt Interest as Interest Income" | DTA Transitions, February 2014; DTA online guide, "How to Read a 1040" |
| NC | Interest and dividend income: "Interest paid from stocks, bonds, bank accounts and other Investments", counted, unearned | FNS 300.02 (change 01-2022) |
| NY | "Interest, except interest from funeral agreements or accounts." | OTDA SNAP Source Book §13.C (revised July 2025) |
| SC | "interest income of any amount must be verified." | DSS SNAP Manual vol. 69 §11.5(T) (January 2026) |
| TN | "Interest payments, dividends, and royalty's income and all other such direct money payments that can be for gain or benefit" | DHS Policy 24.14 §D.6 (effective 2022-01-04) |

Arizona stops counting interest, dividends and royalties for SNAP and cash assistance "effective the benefit month of 06/2026" (DES urgent bulletin, 2026-05-15). The suites run January 2026.

The sc-snap and tn-snap suites leave out two small-amount rules whose current force we could not settle. South Carolina's SNAP manual adopted its TANF interest treatment in 2016 ("SNAP will follow SC TANF Policy regarding interest income"). The TANF regulation excludes "Up to four hundred dollars of interest and dividends per benefit group" a year (S.C. Code Regs. 114-1140(N)(2)), and we could not confirm that SNAP still follows it. Tennessee's 2017 manual counted interest only "in excess of $60 quarterly", and the current Policy 24.14 does not repeat it.

**Florida.** DCF ESS Program Policy Manual, passage 1810.1000 (FS):

> Payments of dividends and interest on countable assets, including interest on bank accounts, are excluded as unearned income. This includes interest on a trust account when the interest is either paid to the assistance group, or allowed to accrue to the account at the option of the recipient. Royalties are counted as unearned income.

[Florida ESS 1810.1000](https://ffic.myflfamilies.com/manual/1810.pdf#page=25) excludes interest on countable assets. Passage 1820.1000 gives cash assistance the matching rule. Axiom's composed Florida SNAP program does not yet encode the exclusion. Nothing feeds the separate `snap_income_exclusions` input of [7 CFR 273.10](https://www.law.cornell.edu/cfr/text/7/273.10), so Axiom counts both kinds of interest in `snap_total_monthly_unearned_income`. PolicyEngine counts both too.

For Florida SNAP households with interest on countable assets, the engines' agreement reflects a shared error. Do not cite it as agreement with Florida law. [rulespec-us#1646](https://github.com/TheAxiomFoundation/rulespec-us/issues/1646) tracks the missing encoding and [policyengine-us#10080](https://github.com/PolicyEngine/policyengine-us/issues/10080) tracks the PolicyEngine fix.

**Colorado default CLI route.** Outside the 22 generic suites, `snap_co_projection.py` sends the household's monthly total of both lines to Colorado 4.404's `other_gain_or_benefit_payments`. This feeds unearned income. Wages and the earned-income deduction stay unchanged.

## TANF

| State | Rule | Source |
|---|---|---|
| AL | "Only currently available gross income is taken into consideration ... unless specifically excluded according to State and Federal law or as otherwise provided for in program operating manuals."; "Interest is considered available to the account holder" | Ala. Admin. Code r. 660-2-2-.30(1); Public Assistance Payment Manual §3225E |
| AZ | Unearned income counts "Minus those types of income excluded under R6-12-503", which lists "Dividends, interest, and royalty payments left on deposit or converted into additional securities" | A.A.C. R6-12-501(B)(3)–(4), R6-12-503(29) |
| CA | "All interest received is net income, except interest on savings accounts as provided in W&IC 11009." | [CDSS MPP 44-113.1(e), p. 397](https://cdss.ca.gov/ord/entres/getinfo/pdf/10EAS.pdf#page=36) |
| CO | "Unless otherwise specified, any unearned income is countable"; the list includes "Dividends and interest received on savings bonds, leases, etc." | 9 CCR 2503-6 §3.605.3 and §3.605.3.A.15 |
| DE | "Interest or dividends from a potential resource that is not yet available is counted as income." | DSSM (16 Del. Admin. Code 4000) §4002.1 |
| GA | Interest: "UNEARNED – income received on investments.", treatment E, "excluded (E) in determining financial eligibility and benefit amount"; Dividend: treatment I | DFCS TANF Policy Manual (PAMMS) §1530, Chart 1530.1 (effective February 2025) |
| KS | "“Unearned income” means all income not earned." | K.A.R. 30-4-110(a)(2) |
| MN | Unearned income includes "interest and dividends from investments and savings"; "Count interest or dividends as unearned income." | Minn. Stat. 256P.06 subd. 3(2)(i); Combined Manual 0017.15.42 |
| NY | "Normally, accrued interest on an exempt resource is countable unearned income in the month received and countable toward the resource limit in ensuing months." | OTDA 03-INF-25, attachment, Q47; 18 NYCRR 352.22 lists the exemptions and has none for interest |
| WA | "Unearned income is income you get from a source other than employment or self-employment."; "Count interest income as unearned income" | WAC 388-450-0025(1); DSHS EA-Z Manual, Treatment of Income |

**Arizona.** The population carries annual interest totals and does not record whether the holder took the interest or left it on deposit, so the projection counts every dollar, and both engines overstate income wherever interest stayed on deposit.

**California.** MPP 44-113.1(e) still refers to W&IC 11009. The Legislature repealed that section in 1971 Cal. Stat. ch. 578, section 21.5. W&IC 11155.2 provides the current exception for restricted accounts. The savings-account qualification does not apply to the municipal bond interest modeled on line 2a. The population cannot identify qualifying accounts within line 2b, so counting that entire line can overstate income.

**Minnesota.** Rent follows MFIP self-employment rules ([Minn. Stat. §256P.05, subd. 4](https://www.revisor.mn.gov/statutes/cite/256P.05), Combined Manual 0017.15.33.30). The population reports annual net amounts, so we chose the tax-form method and average those amounts monthly. We cannot model the alternative of counting 50% of gross receipts (§256P.05, subds. 2–3). Under the tax-form method, a loss offsets the same person's other self-employment earnings (Combined Manual 0017.15.33.03). For both the monthly amount and the budgeting branches, we count each person's positive wages plus any positive balance after combining business and rental income. Losses cannot reduce wages or unearned income. In particular, a rental loss cannot hide [investment interest](https://www.revisor.mn.gov/statutes/cite/256P.06) (§256P.06, subd. 3(2)(i)).

**Georgia.** Georgia's TANF program reads its own income slot, `assistance_unit_included_income`, so the projection follows the chart: interest out, dividends in. PolicyEngine's Georgia TANF uses the federal source list, which counts interest (PolicyEngine/policyengine-us#10081). rulespec-us does not encode the chart yet (rulespec-us#1648).

**Kansas.** Interest counts, with two conflicting small-amount exemptions (K.A.R. 30-4-113(p): "interest income that does not exceed $50.00 per month per family group"; KEESM 6410(35): interest and dividends "received irregularly", "unpredictable" and "less than $30 in a quarter"). The composed Kansas program compares only the maximum benefit and has no income input.

**Narrow exclusions.** The population cannot identify interest held in individual development accounts, ABLE accounts, specified tribal trust funds, California restricted accounts or New York tuition accounts. Nor can it identify the income a state's small or infrequent-income rule excludes, so none of the suites models these exclusions.

## SSI

42 USC 1382a(b)(23) ([U.S. Code, 2023 edition](https://www.govinfo.gov/content/pkg/USCODE-2023-title42/html/USCODE-2023-title42-chap7-subchapXVI-partA-sec1382a.htm); section 430 of P.L. 108-203, for benefits payable from July 2004) excludes from income:

> (23) interest or dividend income from resources— (A) not excluded under section 1382b(a) of this title, or (B) excluded pursuant to Federal law other than section 1382b(a) of this title;

20 CFR 416.1124(c)(22) ([eCFR](https://www.ecfr.gov/current/title-20/section-416.1124), current 2026-10-01): "We do not count as unearned income— ... (22) Interest and dividend income from a countable resource or from a resource excluded under a Federal statute other than section 1613(a) of the Social Security Act".

20 CFR 416.1201(b) gives stocks, bonds and financial institution accounts as examples of "ordinarily liquid" resources, and POMS SI 01140.250 B counts bonds as resources: "Municipal, corporate, and government bonds are negotiable and transferable. Therefore, their value as a resource is their CMV."

The projection treats all interest and dividends as income from countable resources and omits them from individual and couple unearned income. Resources excluded under 1382b(a) have separate rules the population cannot model. rulespec-us#1645 tracks (b)(23).

[SSA SI 00830.505(B)(2)](https://secure.ssa.gov/poms.nsf/lnx/0500830505) limits excess rental expenses to rental income. Each person's annual net rent has a zero floor before we combine income sources or spouses. The $20 monthly general exclusion reduces unearned income first. Its remainder reduces earnings before the $65 monthly exclusion and halving. A couple shares both exclusions. Annual totals assume steady monthly receipts.

The [#690 A/B runs](https://github.com/TheAxiomFoundation/axiom-oracles/issues/690) supplied stored `ssi` as a PolicyEngine input (#731). Since [#732](https://github.com/TheAxiomFoundation/axiom-oracles/pull/732) the runner removes requested outputs from pinned inputs. PolicyEngine calculates `ssi` for `ssi-ecps` and still receives stored SSI when calculating SNAP. The live test probes `ssi_countable_income` separately (PolicyEngine/policyengine-us#10079).

## Medicaid MAGI

42 CFR 435.603(e) ([eCFR](https://www.ecfr.gov/current/title-42/section-435.603), current 2026-10-01): "MAGI-based income means income calculated using the same financial methodologies used to determine modified adjusted gross income as defined in section 36B(d)(2)(B) of the Code".

26 USC 36B(d)(2)(B) ([U.S. Code, 2023 edition](https://www.govinfo.gov/content/pkg/USCODE-2023-title26/html/USCODE-2023-title26-subtitleA-chap1-subchapA-partIV-subpartC-sec36B.htm)):

> The term "modified adjusted gross income" means adjusted gross income increased by— (i) any amount excluded from gross income under section 911, (ii) any amount of interest received or accrued by the taxpayer during the taxable year which is exempt from tax, and (iii) an amount equal to the portion of the taxpayer's social security benefits (as defined in section 86(d)) which is not included in gross income under section 86 for the taxable year.

Colorado's rule lists "Interest (includes tax exempt interest)" among MAGI income (10 CCR 2505-10 §8.100.4.C.1.b.i).

[42 CFR 435.603(d)(2)(i)](https://www.law.cornell.edu/cfr/text/42/435.603) excludes the MAGI of a child living with a parent when the child has no filing requirement. Paragraph (d)(2)(ii) also excludes the income of other tax dependents covered by (f)(2)(i) who have no filing requirement. Voluntary filing does not change either exclusion.

The population supplies tax roles but lacks parent links and filing requirements. For each person we sum all modeled sources for the head and spouse on that person's return and count everyone on that return for the poverty guideline. People on another return in the same household affect neither amount. Cases without tax-unit IDs use the whole household. Omitting every dependent's income covers both exclusions but misses dependents who must file. With a $28,000 parent and an eight-year-old dependent, $3,000 of exempt interest belonging to the child leaves the ratio at $28,000 / $21,640.

Under (f)(2)(i), a dependent's own Medicaid household can differ from the taxpayer's. Using one size and one income sum per return misses those differences.

## Dashboards and dispositions

The 22 benefit suites run outside CI (`ci: manual`), and their committed dashboard reports predate the projection above. We change a suite's dispositions only together with a refreshed report:

- `scripts/apply_dispositions.py` merges each suite's entries into its report's `summary.dispositioned` block, and `--check` fails when a committed report differs from that merge.
- `conformance/legacy-engine-identity.json` freezes each of these reports byte for byte.
- An edited report must carry a receipt-bound engine identity (`docs/engine-publication-identity.md`).

At the next identity-bound refresh, rerun `ssi-ecps` with the current runner and verify that `ssi` is absent from the PolicyEngine inputs. Investigate the new mismatches before assigning causes or changing dispositions. The stored-value comparison cannot establish current mismatch behavior.

## Historical A/B evidence

The 22 suite rows in [axiom-oracles#690](https://github.com/TheAxiomFoundation/axiom-oracles/issues/690) give these historical mismatch totals. Sum each column by program. In each row, before plus new minus cleared equals after.

| Program | Before | After | New | Cleared |
|---|---:|---:|---:|---:|
| SNAP | 2,810 | 2,788 | 6 | 28 |
| TANF | 431 | 430 | 0 | 1 |
| Medicaid | 43 | 43 | 0 | 0 |
| SSI | 2,981 | 3,108 | 136 | 9 |

The 13,354-person audit of nonzero exempt interest (none negative), dividend overlap, row-level movements, rerun identity and dependency drift analysis are historical observations from those A/B runs. This checkout lacks the paired raw reports, cache harness and receipts needed to reproduce them. The counts predate the review corrections.

The current mapping has 21 entries that count dividends, across 20 `from_facts` lists and one `zero_facts` list; each names `DIVIDEND_INCOME` alone, which already includes the qualified dividends ([axiom-oracles#463](https://github.com/TheAxiomFoundation/axiom-oracles/issues/463)). Count entries after parsing the YAML so shared lists count once per use. This tally says nothing about overlap in the underlying population.

## Tests

- `tests/test_tax_exempt_interest_benefit_inputs.py` checks interchangeability with filing and inclusion held fixed, state exclusions, signed income and SSI pooling. `tests/test_populace_mapping_loader.py` and `tests/test_axiom_adapter.py` cover the review examples and both engines' default Colorado SNAP inputs.
- `tests/test_tax_exempt_interest_policyengine_live.py` (CI's `policyengine-live` job): PolicyEngine gives the two kinds of interest the same weight in SNAP, TANF and Medicaid MAGI, and still counts interest in SSI. When PolicyEngine fixes PolicyEngine/policyengine-us#10079, the SSI test fails. Retire the test then.
