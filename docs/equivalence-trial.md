# Equivalence check: a ten-rule trial

A solver looks for a household where Axiom and PolicyEngine give different answers for the same rule. It finds one, shows that the two translated formulas agree for every household in scope, or runs out of time.

This page fixes the rules, the scoring and the decision before the first run.

## Rules

| # | Rule | Role |
|---|---|---|
| 1 | SALT deduction | Known answers |
| 2 | Saver's credit before the tax limit | Known answers |
| 3 | Arizona SNAP benefit amount | Known answers |
| 4 | Net investment income tax | New |
| 5 | Self-employment tax | New |
| 6 | Additional Medicare tax | New |
| 7 | Lifetime learning credit | New |
| 8 | Credit for the elderly and disabled before the tax limit | New |
| 9 | Colorado SNAP benefit amount | New |
| 10 | California SNAP benefit amount | New |

Rules 1 to 3 test the tool. It has to find rulespec-us#1655, policyengine-us#9167 and the dependent question in rulespec-us#3991 again, and show the $1 limit for Arizona. Rules 4 to 10 count toward the score.

The seven new rules run in this order: 6, 4, 5, 7, 8, 9, 10. The federal rules under Colorado and California SNAP are due to be encoded again, so those two go last. The order was set on December 29, 2026, before any of the seven ran.

Tax year 2026, and February 2026 for SNAP. If a rule can't be translated, the trial reports it as not done and doesn't replace it.

## What each answer means

- **Same:** the solver showed that no household in scope gets different formula answers, and a second solver agreed.
- **Different:** the solver found a household, and both real programs reproduced the difference.
- **Formula only:** the solver found a household, but the real programs didn't reproduce it. The fault is in the translation or the input matching.
- **Unknown:** the solver ran out of time or gave no answer. It never counts as Same.

## Scoring

A **new error** meets all four conditions:
1. Both real programs reproduce the difference, and it is $1 or more.
2. The law settles which engine is wrong. A choice the law leaves open doesn't count.
3. No open or closed issue in rulespec-us or policyengine-us described it before December 29, 2026, 13:15 UTC, no existing grid or recorded disposition in this repo did, and the rule's maintainers hadn't already recorded it.
4. It isn't an effect of an input we matched wrongly.

Setting up a rule means reading both programs' code, which can show an error before the solver runs. Those are listed before the first run and counted separately, as found by reading. The score counts only what the solver found first. This was added on December 29, 2026, before any of the seven new rules ran.

Report beside the count: errors found by reading, agent time by stage, rules not done, differences already known, and unclear inputs found.

Finds in SNAP go to the rule's maintainers before they appear in this repo.

## Decision

| New errors in rules 4 to 10 | Next step |
|---|---|
| Three or more | Widen to about 50 rules, SNAP and Medicaid first |
| One or two | Run it on rules that change and are heavily used |
| None | Keep it as a merge check for these ten, and put the hours into reading rules against the law |
