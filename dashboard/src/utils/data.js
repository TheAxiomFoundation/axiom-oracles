/**
 * Load and combine pairwise axiom.comparison_report.v1 JSON files
 * into an N-way oracle comparison structure.
 *
 * Data files are expected at /data/<left>-<right>.json
 * (e.g., policyengine-taxsim.json).
 */

import { topLevelAggregates } from "./suites";
import { comparedMismatchCount, normalizeSnapConcepts, uncomparedCount } from "./caseMismatches.mjs";

/**
 * @typedef {Object} OracleData
 * @property {string[]} oracles - Unique oracle names
 * @property {Object[]} reports - Raw report objects
 * @property {Object} matrix - { [concept]: { [left]: { [right]: matchRate } } }
 * @property {Object[]} concepts - Unique concept definitions
 * @property {Object[]} allCases - Merged case list with per-oracle values
 */

export async function loadOracleData(basePath = "") {
  // Load manifest to discover report files
  let reportFiles = ["policyengine-taxsim.json"];
  try {
    const manifestResp = await fetch(`${basePath}/data/manifest.json`);
    if (manifestResp.ok) {
      const manifest = await manifestResp.json();
      reportFiles = manifest.reports || reportFiles;
    }
  } catch {
    // fall back to default
  }

  // Fast path: the precomputed overview bundle carries every report minus
  // its per-case rows (which no overview surface reads — the household
  // drill lazy-loads /data/cases/<suite>/ chunks) in a single fetch.
  // Falls back to per-file loading when the bundle is absent.
  let reports = [];
  try {
    const overviewResp = await fetch(`${basePath}/data/overview.json`);
    if (overviewResp.ok) {
      const overview = await overviewResp.json();
      reports = overview.reports || [];
    }
  } catch {
    // fall through to per-file loading
  }

  if (reports.length === 0) {
    const settled = await Promise.all(
      reportFiles.map(async (file) => {
        try {
          const resp = await fetch(`${basePath}/data/${file}`);
          if (!resp.ok) return null;
          const report = await resp.json();
          report.file = file;
          return report;
        } catch {
          return null;
        }
      }),
    );
    reports = settled.filter(Boolean);
  }

  for (const report of reports) {
    normalizeSnapConcepts(report.concepts, "id");
    normalizeSnapConcepts(report.concepts, "parent");
    normalizeSnapConcepts(report.aggregates);
    normalizeSnapConcepts(report.aggregates, "parent");
    normalizeSnapConcepts(report.mismatches);
    normalizeSnapConcepts(report.errors);
    normalizeSnapConcepts(report.summary?.mismatches_by_concept);
    normalizeSnapConcepts(report.summary?.mismatches_by_concept, "value");
    for (const row of report.cases || []) {
      normalizeSnapConcepts(row?.mismatches);
      normalizeSnapConcepts(row?.matches);
    }

    // Older generator runs wrote state SNAP reports with the legacy
    // "nyc-synthetic" default suite even though the file is named for its
    // real suite. Trust the filename for that one known-stale case so the
    // report groups and labels correctly (e.g. fl-snap-ecps).
    const fromFile = (report.file || "").match(
      /^axiom-policyengine-([a-z]{2}-snap-ecps)\.json$/,
    );
    if (
      fromFile &&
      (!report.suite || report.suite === "nyc-synthetic") &&
      report.suite !== fromFile[1]
    ) {
      report.suite = fromFile[1];
    }
  }

  // Load Axiom corpus program manifest
  let allPrograms = [];
  try {
    const programsResp = await fetch(`${basePath}/data/programs.json`);
    if (programsResp.ok) {
      const payload = await programsResp.json();
      allPrograms = payload.programs || [];
      normalizeSnapConcepts(allPrograms, "id");
    }
  } catch {
    // continue without programs filter
  }

  // Load the known-causes registry — a static catalogue that labels
  // recurring (suite, concept, kind) mismatch buckets with their
  // structural explanation + an issue link when applicable. Optional;
  // the dashboard renders fine without it.
  let knownCauses = [];
  try {
    const causesResp = await fetch(`${basePath}/data/known_causes.json`);
    if (causesResp.ok) {
      const payload = await causesResp.json();
      knownCauses = payload.entries || [];
      normalizeSnapConcepts(knownCauses);
    }
  } catch {
    // continue without cause attribution
  }

  // Load coverage context from the local PolicyEngine tracker and the
  // executable Axiom program specs. Alignment percentages are still computed
  // from the comparison reports; this file only tells the UI what coverage
  // each engine claims for those compared programs.
  let coverageOverview = null;
  try {
    const coverageResp = await fetch(`${basePath}/data/coverage_overview.json`);
    if (coverageResp.ok) {
      coverageOverview = await coverageResp.json();
    }
  } catch {
    // continue without coverage context
  }

  // Load country-model coverage inventories that are not comparison reports.
  // These drive dashboard surfaces for oracle readiness even before every
  // target has a pairwise case-comparison report.
  let euromodCoverage = null;
  try {
    const euromodResp = await fetch(`${basePath}/data/euromod-be-coverage.json`);
    if (euromodResp.ok) {
      euromodCoverage = await euromodResp.json();
    }
  } catch {
    // continue without EUROMOD coverage context
  }

  let euromodIssues = null;
  try {
    const euromodIssuesResp = await fetch(`${basePath}/data/euromod-issues.json`);
    if (euromodIssuesResp.ok) {
      euromodIssues = await euromodIssuesResp.json();
    }
  } catch {
    // continue without EUROMOD issue context
  }

  // Report freshness: per-suite report age vs its affected rulespec repos, plus
  // executable-surface staleness alarms. Generated by
  // scripts/check_vacuous_gate.py. Optional — the dashboard renders without it.
  let freshness = null;
  try {
    const freshnessResp = await fetch(`${basePath}/data/freshness.json`);
    if (freshnessResp.ok) {
      freshness = await freshnessResp.json();
    }
  } catch {
    // continue without freshness context
  }

  // Drop aspirational / missing programs — the dashboard reflects only what
  // is actually encoded in the Axiom corpus today.
  const programs = allPrograms.filter(
    (p) => p.encoding_status !== "missing",
  );

  // Filter reports to concepts encoded in the Axiom corpus, plus concepts
  // with live comparison data. The latter matters for generated bridge and
  // parameter-oracle reports whose executable surface is real but not a
  // top-level RuleSpec corpus rule discoverable by sync_programs.py.
  const allowedConcepts = new Set(programs.map((p) => p.id));
  for (const report of reports) {
    for (const aggregate of report.aggregates || []) {
      if (
        (aggregate.comparison_count || 0) > 0 ||
        (aggregate.quality_flags || []).length > 0 ||
        (report.summary?.alarms || []).length > 0
      ) {
        allowedConcepts.add(aggregate.concept);
      }
    }
  }
  for (const report of reports) {
    for (const concept of report.concepts || []) {
      if (allowedConcepts.has(concept.id)) {
        allowedConcepts.add(concept.id);
      } else if (concept.parent && allowedConcepts.has(concept.parent)) {
        allowedConcepts.add(concept.id);
      }
    }
  }
  const filteredReports = reports.map((report) =>
    filterReportToConcepts(report, allowedConcepts),
  );

  // Each report declares its own suite (a (population, case-selection) pair).
  // Surfacing the list lets the UI offer a selector; "all" means no filter.
  const suites = [
    ...new Set(filteredReports.map((r) => r.suite).filter(Boolean)),
  ].sort();

  const data = buildNWayData(filteredReports);
  return {
    ...data,
    programs,
    reports: filteredReports,
    suites,
    knownCauses,
    coverageOverview,
    euromodCoverage,
    euromodIssues,
    freshness,
  };
}

export function filterReportsBySuite(reports, suite) {
  if (!suite || suite === "all") return reports;
  return reports.filter((r) => r.suite === suite);
}

function filterReportToConcepts(report, allowed) {
  if (allowed.size === 0) return report;
  return {
    ...report,
    concepts: (report.concepts || []).filter((c) => allowed.has(c.id)),
    aggregates: (report.aggregates || []).filter((a) =>
      allowed.has(a.concept)
    ),
    mismatches: (report.mismatches || []).filter((m) =>
      allowed.has(m.concept)
    ),
    cases: (report.cases || []).map((c) => ({
      ...c,
      mismatches: (c.mismatches || []).filter((m) => allowed.has(m.concept)),
    })),
  };
}

export function buildNWayData(reports) {
  const oracleSet = new Set();
  const conceptMap = new Map();

  for (const report of reports) {
    const left = report.engines?.left;
    const right = report.engines?.right;
    if (left) oracleSet.add(left);
    if (right) oracleSet.add(right);

    for (const concept of report.concepts || []) {
      if (!conceptMap.has(concept.id)) {
        conceptMap.set(concept.id, concept);
      }
    }
  }

  const oracles = [...oracleSet].sort();
  const concepts = [...conceptMap.values()];

  // Build per-concept pairwise agreement matrix
  const matrix = {};
  for (const concept of concepts) {
    matrix[concept.id] = {};
    for (const left of oracles) {
      matrix[concept.id][left] = {};
      for (const right of oracles) {
        if (left === right) {
          matrix[concept.id][left][right] = 100;
        } else {
          matrix[concept.id][left][right] = null;
        }
      }
    }
  }

  for (const report of reports) {
    const left = report.engines?.left;
    const right = report.engines?.right;
    if (!left || !right) continue;

    for (const agg of report.aggregates || []) {
      const rate = agg.match_rate;
      if (rate != null && matrix[agg.concept]) {
        matrix[agg.concept][left][right] = rate;
        matrix[agg.concept][right][left] = rate;
      }
    }
  }

  // Compute overall pairwise rates (average across concepts)
  const overallMatrix = {};
  for (const left of oracles) {
    overallMatrix[left] = {};
    for (const right of oracles) {
      if (left === right) {
        overallMatrix[left][right] = 100;
        continue;
      }
      const rates = concepts
        .map((c) => matrix[c.id]?.[left]?.[right])
        .filter((r) => r != null);
      overallMatrix[left][right] =
        rates.length > 0
          ? rates.reduce((a, b) => a + b, 0) / rates.length
          : null;
    }
  }

  // Merge cases across reports — index by case_id
  const caseIndex = new Map();
  for (const report of reports) {
    const left = report.engines?.left;
    const right = report.engines?.right;

    for (const c of report.cases || []) {
      if (!caseIndex.has(c.case_id)) {
        caseIndex.set(c.case_id, {
          case_id: c.case_id,
          metadata: c.metadata || {},
          values: {},
          mismatches: [],
          match_rate: c.match_rate,
        });
      }
      const entry = caseIndex.get(c.case_id);

      // Extract per-oracle values from mismatches and matches
      for (const m of c.mismatches || []) {
        if (!entry.values[m.concept]) entry.values[m.concept] = {};
        entry.values[m.concept][left] = m.left;
        entry.values[m.concept][right] = m.right;
        entry.mismatches.push({
          ...m,
          pair: `${left} vs ${right}`,
        });
      }
    }
  }

  const allCases = [...caseIndex.values()];
  const reportCaseCount = reports.reduce(
    (acc, r) =>
      acc + (Number.isFinite(r.case_count) ? r.case_count : (r.cases || []).length),
    0,
  );

  // Summary stats — recomputed from filtered aggregates so dropped concepts
  // (e.g., state income tax that isn't in the Axiom corpus) don't inflate
  // numbers.
  const aggregateTotals = reports.reduce(
    (acc, r) => {
      for (const agg of topLevelAggregates(r.aggregates)) {
        // mismatch_count includes uncompared pairs (engine errors), which
        // comparison_count excludes; count them apart.
        const mismatches = comparedMismatchCount(agg);
        acc.matches += (agg.comparison_count - mismatches) || 0;
        acc.mismatches += mismatches;
        acc.uncompared += uncomparedCount(agg);
        acc.comparisons += agg.comparison_count || 0;
      }
      return acc;
    },
    { matches: 0, mismatches: 0, uncompared: 0, comparisons: 0 },
  );

  const summary = {
    totalCases: reportCaseCount,
    totalOracles: oracles.length,
    totalConcepts: concepts.length,
    totalReports: reports.length,
    overallMatchRate:
      aggregateTotals.comparisons > 0
        ? (aggregateTotals.matches / aggregateTotals.comparisons) * 100
        : 0,
    mismatchCount: aggregateTotals.mismatches,
    uncomparedCount: aggregateTotals.uncompared,
  };

  return { oracles, reports, matrix, overallMatrix, concepts, allCases, summary };
}
