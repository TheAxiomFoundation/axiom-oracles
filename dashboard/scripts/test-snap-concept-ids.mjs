// Exercise both report loaders and the household drill without published data.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

// As in test-loader-equivalence.mjs, load the dashboard's JS as ESM in Node.
function moduleURL(file, imports = {}) {
  let source = readFileSync(new URL(`../src/utils/${file}`, import.meta.url), "utf8");
  for (const [path, url] of Object.entries(imports)) {
    source = source.replace(JSON.stringify(path), JSON.stringify(url));
  }
  return `data:text/javascript;base64,${Buffer.from(source).toString("base64")}`;
}
const shared = { "./caseMismatches.mjs": moduleURL("caseMismatches.mjs") };
const { loadOracleData } = await import(moduleURL("data.js", {
  ...shared, "./suites": moduleURL("suites.js", shared),
}));
const { loadSuiteCases, loadSuiteDispositions } = await import(moduleURL("caseData.js", {
  ...shared, "./basePath": moduleURL("basePath.js"),
}));

const oldBenefit = "us:statutes/7/2014/u#snap_benefit";
const oldEligible = "us:statutes/7/2014/o#snap_eligible";
const benefit = "us:programs/snap#benefit";
const eligible = "us:programs/snap#eligible";
const suite = "co-snap-ecps";
const report = {
  suite,
  engines: { left: "axiom", right: "policyengine" },
  concepts: [{ id: oldBenefit }, { id: eligible }],
  aggregates: [
    { concept: benefit, comparison_count: 2, mismatch_count: 1, match_rate: 50 },
    { concept: oldEligible, comparison_count: 2, mismatch_count: 0, match_rate: 100 },
  ],
  mismatches: [{ concept: oldBenefit }],
  errors: [{ concept: oldEligible }],
  cases: [{ case_id: "a", mismatches: [{ concept: oldBenefit, left: 10, right: 11 }] }],
};
const payloads = {
  "/data/manifest.json": { reports: ["fixture.json"] },
  "/data/fixture.json": report,
  "/data/programs.json": { programs: [{ id: oldBenefit }, { id: "other" }] },
  "/data/known_causes.json": { entries: [{ concept: oldBenefit }] },
  [`/data/dispositions/${suite}.json`]: { entries: [{ concept: oldBenefit }] },
  [`/data/cases/${suite}/index.json`]: { chunks: 1 },
  [`/data/cases/${suite}/chunk-0.json`]: [{ m: [{ c: oldBenefit }], v: [{ c: oldEligible }] }],
};
globalThis.fetch = async url => {
  const path = url.replace(/^\/oracles/, "");
  return { ok: Object.hasOwn(payloads, path), json: async () => structuredClone(payloads[path]) };
};
for (const overview of [false, true]) {
  if (overview) {
    payloads["/data/overview.json"] = { reports: [{ ...report, file: "bundled.json" }] };
  }
  const data = await loadOracleData();
  assert.equal(data.reports[0].file, overview ? "bundled.json" : "fixture.json");
  assert.deepEqual(data.concepts.map(c => c.id), [benefit, eligible]);
  assert.deepEqual(data.programs.map(p => p.id), [benefit, "other"]);
  assert.equal(data.matrix[benefit].axiom.policyengine, 50);
  assert.equal(data.matrix[eligible].axiom.policyengine, 100);
  assert.equal(data.reports[0].mismatches[0].concept, benefit);
  assert.equal(data.reports[0].errors[0].concept, eligible);
  assert.equal(data.allCases[0].values[benefit].policyengine, 11);
  assert.equal(data.knownCauses[0].concept, benefit);
}
assert.equal((await loadSuiteDispositions(suite)).entries[0].concept, benefit);
const { cases } = await loadSuiteCases(suite);
assert.equal(cases[0].m[0].c, benefit);
assert.equal(cases[0].v[0].c, eligible);

const { topLevelAggregates } = await import(moduleURL("suites.js", shared));
for (const [concept, parent] of [[oldBenefit, benefit], [benefit, oldBenefit]]) {
  const root = { concept };
  assert.deepEqual(topLevelAggregates([root, { concept: "child", parent }]), [root]);
}

const unexplained = moduleURL("unexplained.js", shared);
const { publishedUnexplained } = await import(unexplained);
const { causeFor } = await import(moduleURL("programs.js", {
  ...shared, "./suites.js": moduleURL("suites.js", shared), "./unexplained.js": unexplained,
}));
for (const [a, b] of [[oldBenefit, benefit], [eligible, oldEligible]]) {
  const cause = { suite, concept: a, kind: "difference" };
  const row = { case_id: 1, concept: b, kind: cause.kind };
  const raw = { suite, mismatches: [row] };
  assert.equal(publishedUnexplained(raw, { known_causes: [cause] }), 0);
  assert.equal(causeFor([cause], raw, b, cause.kind), cause);
  row.uncompared = true;
  raw.errors = [{ case_id: 1, concept: a }];
  assert.equal(publishedUnexplained(raw), 0);
}
console.log("SNAP CONCEPT IDS: true");
