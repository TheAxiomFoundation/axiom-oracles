import { FAMILY_LABELS, US_STATE_NAMES, suiteMeta } from "./suites.js";

export function formatProgramLabel(suites) {
  const meta = suiteMeta(suites.values().next().value);
  if (suites.size === 1) return meta.label;

  const family = FAMILY_LABELS[meta.family] || meta.family.replaceAll("_", " ");
  const state = meta.region === "us" && US_STATE_NAMES[meta.jurisdiction];
  return state ? `${state} ${family.replace(/^State /, "state ")}` : family;
}

export function formatCurrency(value) {
  if (value == null) return "—";
  return value.toLocaleString("en-US", {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
}

/** Age in fractional days of an ISO timestamp, or null when unparsable. */
export function ageDays(generatedAt) {
  if (!generatedAt) return null;
  const when = Date.parse(generatedAt);
  if (Number.isNaN(when)) return null;
  return (Date.now() - when) / 86400000;
}

export function formatPct(value, decimals = 1) {
  if (value == null) return "—";
  return `${Number(value).toFixed(decimals)}%`;
}

/**
 * Format a measured agreement rate without rounding up to a false "100%".
 * A run with open mismatches never displays as 100, no matter how small the
 * residual is relative to the total.
 */
export function formatAgreementRate(rate, mismatches = 0) {
  if (rate == null) return "—";
  if (mismatches === 0 || rate === 100) return "100%";
  const oneDecimal = rate.toFixed(1);
  if (oneDecimal !== "100.0") return `${oneDecimal}%`;
  const twoDecimals = rate.toFixed(2);
  return twoDecimals !== "100.00" ? `${twoDecimals}%` : ">99.99%";
}

/**
 * Format an explained rate. Published rates are already rounded, so the rate
 * alone cannot show that every mismatch is explained: 100% also needs an
 * unexplained count of zero, and a rate below 100 never reads as 100%.
 */
export function formatExplainedRate(rate, unexplained) {
  if (rate == null) return "—";
  if (rate < 100) return formatAgreementRate(rate, 1);
  return unexplained > 0 ? ">99.99%" : "100%";
}

export function formatDiff(value) {
  if (value == null) return "—";
  const sign = value >= 0 ? "+" : "";
  return `${sign}${formatCurrency(value)}`;
}

/**
 * Mismatch kinds are left/right-relative, so labels must name the actual
 * engine pair of the report they came from — "TAXSIM eligible, Axiom not"
 * for a taxsim run, not a hard-coded PolicyEngine.
 */
export function mismatchKindLabel(kind, engines) {
  const left = engineLabel(engines?.left || "axiom");
  const right = engineLabel(engines?.right || "policyengine");
  const labels = {
    eligibility_right_only: `${right} eligible, ${left} not`,
    eligibility_left_only: `${left} eligible, ${right} not`,
    amount_difference: "Amount differs",
    missing_left: `${left} returned no value`,
    missing_right: `${right} returned no value`,
    missing_both: "Both engines missing",
  };
  return labels[kind] || kind;
}

export function engineLabel(name) {
  const labels = {
    policyengine: "PolicyEngine",
    taxsim: "TAXSIM",
    axiom: "Axiom",
    accessnyc: "ACCESS NYC",
    prd: "PRD",
    euromod: "EUROMOD",
    ukmod: "UKMOD",
    southmod: "SOUTHMOD",
    taxcalc: "Tax-Calculator",
    gettsim: "GETTSIM",
    "treasury-incomeexplorer": "New Zealand Treasury Income Explorer",
  };
  return labels[name] || name;
}
