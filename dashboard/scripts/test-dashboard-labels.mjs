// Run from dashboard/ with bun run test:labels.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "bun:test";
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
