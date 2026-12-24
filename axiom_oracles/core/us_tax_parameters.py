"""Published 2026 federal amounts that more than one tax projection reads.

An amount lives here when two projections, or two slots of the Axiom oracle
bridge, read it, so the legs of one Case cannot disagree about it. Each
constant cites the source that sets it.
"""

from __future__ import annotations

#: SSA, "Cost-of-Living Increase and Other Determinations for 2026",
#: 90 FR 49047 (Nov. 3, 2025), FR Doc. 2025-19763: "The OASDI contribution and
#: benefit base is $184,500 for remuneration paid in 2026 and self-employment
#: income earned in tax years beginning in 2026."
OASDI_CONTRIBUTION_AND_BENEFIT_BASE_2026 = 184_500

# 26 USC 1402(b)(2), 1401(a) and (b)(1). The composed program imports the
# rates from section 1401. The Case projection also needs them for section 32.
SELF_EMPLOYMENT_NET_EARNINGS_EXEMPTION = 400
SELF_EMPLOYMENT_OASDI_RATE = 0.124
SELF_EMPLOYMENT_MEDICARE_RATE = 0.029

#: Rev. Proc. 2025-32, section 4.31: "For taxable years beginning in 2026, in
#: determining a taxpayer's excess business loss, the amount under
#: § 461(l)(3)(A)(ii)(II) is $256,000 ($512,000 for joint returns)."
EXCESS_BUSINESS_LOSS_THRESHOLD_2026 = 256_000
EXCESS_BUSINESS_LOSS_THRESHOLD_JOINT_2026 = 512_000

#: Rev. Proc. 2025-32, section 4.23: "For taxable years beginning in 2026, the
#: exemption amount referred to in § 152(d)(1)(B) is $5,300." Section
#: 152(d)(1)(B) is the qualifying-relative test: gross income "less than the
#: exemption amount".
QUALIFYING_RELATIVE_GROSS_INCOME_LIMIT_2026 = 5_300


def self_employment_income_after_section_164_f(
    profit: float, wages: float, *, contribution_base: float
) -> float:
    """One filer's 26 USC 32(c)(2)(A)(ii) amount, signed.

    Section 164(f) deducts one-half of the section 1401 tax imposed on that
    filer. Section 1402(b) sets that tax: none on net earnings under $400, and
    the OASDI part only up to the contribution base less the filer's wages.
    """
    if not contribution_base > 0:  # NaN too: it would silently drop the OASDI part
        raise ValueError(f"invalid contribution base {contribution_base!r}")
    net = profit * (
        1 - 0.5 * (SELF_EMPLOYMENT_OASDI_RATE + SELF_EMPLOYMENT_MEDICARE_RATE)
    )
    if net < SELF_EMPLOYMENT_NET_EARNINGS_EXEMPTION:
        return profit
    remaining = max(0, contribution_base - max(0, wages))
    return profit - 0.5 * (
        SELF_EMPLOYMENT_OASDI_RATE * min(net, remaining)
        + SELF_EMPLOYMENT_MEDICARE_RATE * net
    )
