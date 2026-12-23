// Canonical assessments and existing publication views, without package-wide
// module-mode changes. The pytest wrapper compares these with Python results.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";

const source = (await readFile(new URL("../src/utils/unexplained.js", import.meta.url), "utf8"))
  .replace("./caseMismatches.mjs", new URL("../src/utils/caseMismatches.mjs", import.meta.url).href);
const { assessUnexplained, publishedUnexplained } = await import(
  `data:text/javascript;base64,${Buffer.from(source).toString("base64")}`
);

// One error covers one case and concept, even when the case ID changes type.
const flagged = { case_id: 0, concept: "benefit", uncompared: true };
const report = {
  mismatches: [flagged, { ...flagged, concept: "tax" }, { ...flagged, case_id: 1 }],
  errors: [{ case_id: "0", concept: "benefit" }, { id: 1, concept: "benefit" }],
};
for (const view of ["dashboard", "scoreboard"]) {
  assert.equal(publishedUnexplained(report, { view }), 2);
  assert.equal(publishedUnexplained({ ...report, errors: [] }, { view }), 3);
}

let input = "";
for await (const chunk of process.stdin) input += chunk;
const cases = JSON.parse(input.trim() || "[]", (_key, value) => {
  if (value && typeof value === "object" && Object.keys(value).length === 1 &&
      Object.hasOwn(value, "$nonfinite")) {
    return { nan: NaN, inf: Infinity, "-inf": -Infinity }[value.$nonfinite];
  }
  return value;
});
const actual = cases.map(({ report, options = {}, expected, name }) => {
  let result;
  try {
    result = {
      assessment: assessUnexplained(report, options),
      dashboard: publishedUnexplained(report, options),
      scoreboard: publishedUnexplained(report, { ...options, view: "scoreboard" }),
    };
  } catch (error) {
    result = { error: error.message };
  }
  if (expected !== undefined) assert.deepEqual(result, expected, name);
  return result;
});
console.log(JSON.stringify(actual));
if (input.trim()) console.error(`UNEXPLAINED PARITY: ${cases.length} complete assessments agree`);
else console.error("UNEXPLAINED PARITY: checked uncompared rows in both views");
