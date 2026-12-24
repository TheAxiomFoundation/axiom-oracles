// Run from dashboard/ with bun run test:labels. CI runs these through
// test-uncompared-rollups.mjs.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "bun:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ProgramPage from "../src/components/ProgramPage.jsx";
import * as suites from "../src/utils/suites.js";
import * as format from "../src/utils/format.js";
import { countUnexplained } from "../src/utils/programs.js";
import { reportHouseholds } from "../src/utils/roster.js";

const page = readFileSync("src/components/OraclesV2.jsx", "utf8");

// Exercise both memo callbacks, including the final labels and sorting.
function rows(name, slugs) {
  const reports = slugs.map((suite) => typeof suite === "object" ? suite : ({
    suite, engines: { left: "axiom", right: "policyengine" }, aggregates: [],
  }));
  const deps = {
    ...suites, ...format, countUnexplained, reportHouseholds,
    model: { verification: reports }, regionScoped: { reports }, knownCauses: [], data: {},
  };
  const marker = "const " + name + " = useMemo(() => {";
  const start = page.indexOf(marker);
  assert.ok(start >= 0);
  const body = page.slice(start + marker.length, page.indexOf("\n  }, [", start));
  return new Function(...Object.keys(deps), body)(...Object.values(deps));
}

for (const name of ["programRows", "allPrograms"]) {
  test(name + " names grouped programs independently of report order", () => {
    const suites = ["ssi-parameters", "ssi-ecps", "ca-snap-qc", "ca-snap-ecps"];
    for (const order of [suites, [...suites].reverse()]) {
      const labels = Object.fromEntries(rows(name, order).map((p) => [p.key, p.label]));
      assert.deepEqual(labels, {
        ssi__US: "SSI (Supplemental Security Income)",
        snap__CA: "California SNAP food assistance",
      });
      const tax = ["co-state-income-tax-ecps", "co-state-income-tax-taxsim"];
      assert.equal(rows(name, tax)[0].label, "Colorado state income tax");
    }
    assert.equal(rows(name, ["ssi-parameters"])[0].label, "SSI income exclusions");
  });
}

test("explained percentages reserve 100% for fully explained rows", () => {
  const jsx = page.slice(page.indexOf("function ProgRow("), page.indexOf("\nconst programKeyOf"));
  const compiled = new Bun.Transpiler({
    loader: "jsx", tsconfig: { compilerOptions: { jsx: "react" } },
  }).transformSync(jsx);
  const Row = new Function("React", "REGION_LABELS", ...Object.keys(format),
    compiled + "; return ProgRow;")(React, {}, ...Object.values(format));
  for (const [explainedRate, unexplained, expected] of [
    [99.96, 40, "99.96%"], [99.999, 1, "&gt;99.99%"], [100, 0, "100%"],
    // A rounded published rate, and a count that misses unlisted rows.
    [100, 1, "&gt;99.99%"], [99.99, 0, "99.99%"],
  ]) {
    const p = { households: 100000, total: 100000, mismatches: 1000, rate: 99,
      explainedRate, explainedOpen: unexplained };
    const html = renderToStaticMarkup(React.createElement(Row, { p }));
    assert.ok(html.includes(">" + expected + "</span>"), expected);
  }
});

const canada = JSON.parse(
  readFileSync("public/data/axiom-spsm-ca-federal-schedule-tax.json", "utf8"),
);
const openProgram = (reports) => renderToStaticMarkup(React.createElement(ProgramPage, {
  programId: suites.programKey(suites.suiteMeta(reports[0].suite)), reports, knownCauses: [],
}));

test("Canada's schedule never reads as fully explained while 97 rows are open", () => {
  assert.equal(canada.summary.dispositioned.unexplained_count, 97);
  for (const name of ["programRows", "allPrograms"]) {
    const [row] = rows(name, [canada]);
    assert.equal(row.explainedOpen, 97);
    assert.equal(format.formatExplainedRate(row.explainedRate, row.explainedOpen), "99.99%");
  }
  assert.ok(openProgram([canada]).includes(">99.99%<span class=\"pp-verdict-rate-label\">explained"));
});

test("a raw report's open rows stay behind a grouped explained rate", () => {
  const entry = {};
  suites.accumulateExplainedRate(entry, { total: 9, explainedRate: 100, unexplainedCount: 0 }, 5);
  suites.accumulateExplainedRate(entry, { total: 9, explainedRate: null }, 2);
  assert.equal(entry.explainedOpen, 2);
});

test("a program page names the whole program and never rounds a concept up to 100%", () => {
  const report = (suite, mismatches) => ({
    suite, engines: { left: "axiom", right: "policyengine" }, case_count: 100000,
    summary: { mismatch_count: mismatches },
    mismatches: Array.from({ length: mismatches }, (_, i) => ({
      case_id: i, concept: "c", kind: "amount_difference", difference: 1000 })),
    aggregates: [{ concept: "c", comparison_count: 100000, mismatch_count: mismatches,
      match_rate: 100 - mismatches / 1000 }],
  });
  for (const order of [["ssi-parameters", "ssi-ecps"], ["ssi-ecps", "ssi-parameters"]]) {
    const html = openProgram(order.map((suite) => report(suite, 5)));
    assert.ok(html.includes("<h1 class=\"pp-title\">SSI (Supplemental Security Income)<"));
    assert.ok(!html.includes("100.0%") && !html.includes(">100%"), html);
  }
  // 1,500 rows differ: 1,499 by a dollar, one by more; the weights hide them.
  const close = report("ssi-ecps", 1500);
  close.mismatches.forEach((row, i) => { if (i) row.difference = 1; });
  close.aggregates[0].weighted_match_rate = 99.999;
  const html = openProgram([close]);
  assert.ok(html.includes("&gt;99.99% within $") && html.includes("&gt;99.99% weighted"), html);
  assert.ok(openProgram([report("ssi-ecps", 0)]).includes(">100%<"));
  // Every mismatch is an uncompared pair: no disagreement, but not 100% either.
  const uncompared = report("ssi-ecps", 5);
  uncompared.aggregates[0].uncompared_mismatches = 5;
  const figures = openProgram([uncompared]).split("pp-concepts")[1];
  assert.ok(figures.includes("5 not compared") && figures.includes("&gt;99.99%"), figures);
  assert.ok(!figures.includes(">100%<"), figures);
});

test("the household browser uses the selected program's group label", () => {
  const start = page.indexOf("const householdTitle =");
  const end = page.indexOf(";", start);
  const title = new Function("route", "householdReports", "allPrograms", "suiteMeta",
    page.slice(start, end) + "; return householdTitle;");
  const program = "ssi__US";
  const label = "SSI (Supplemental Security Income)";
  const reports = [{ suite: "ssi-parameters" }, { suite: "ssi-ecps" }];
  for (const order of [reports, [...reports].reverse()]) {
    assert.equal(title({ program }, order, [{ key: program, label }], suites.suiteMeta), label);
  }
});
