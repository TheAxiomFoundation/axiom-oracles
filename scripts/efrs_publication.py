"""Suite identities for the licensed eFRS publication guards."""

WITHDRAWN_EFRS_SUITES = frozenset({"uk-tax-benefits-efrs"})
# The UC aggregate remains public, while its case rows stay private.
LICENSED_EFRS_SUITES = WITHDRAWN_EFRS_SUITES | {"uk-universal-credit-efrs"}
EFRS_POPULATIONS = ("enhanced-frs", "enhanced_frs_2023_24")
