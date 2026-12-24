// Run from dashboard/ with bun run test:labels.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "bun:test";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import * as suites from "../src/utils/suites.js";
import * as format from "../src/utils/format.js";
import { countUnexplained } from "../src/utils/programs.js";
import { reportHouseholds } from "../src/utils/roster.js";

const page = readFileSync("src/components/OraclesV2.jsx", "utf8");

// Exercise both memo callbacks, including the final labels and sorting.
function rows(name, slugs) {
  const reports = slugs.map((suite) => ({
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
  ]) {
    const p = { households: 100000, total: 100000, mismatches: 1000, rate: 99,
      explainedRate, unexplained };
    const html = renderToStaticMarkup(React.createElement(Row, { p }));
    assert.ok(html.includes(">" + expected + "</span>"), expected);
  }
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
