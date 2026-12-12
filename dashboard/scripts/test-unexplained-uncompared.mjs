// Synthetic SNAP-style reports for #687. Pytest also sends generated pairs.
import assert from "node:assert/strict";
import {
  accumulateExplainedRate,
  reportMetric,
  resolveExplainedRate,
} from "../src/utils/suites.js";
import {
  CONSERVATIVE_UNEXPLAINED_ENABLED,
  publishedUnexplained,
} from "../src/utils/unexplained.js";

const views = ["dashboard", "scoreboard"];
function counts(report, known_causes = []) {
  return views.map(view => publishedUnexplained(report, { view, known_causes }));
}

if (process.argv.includes("--counts")) {
  const reports = await new Response(Bun.stdin.stream()).json();
  console.log(JSON.stringify(reports.map(report => counts(report))));
} else {
  assert.equal(CONSERVATIVE_UNEXPLAINED_ENABLED, false);
  const suite = "al-snap-ecps";
  const difference = { concept: "benefit", kind: "amount_difference" };
  const skipped = { concept: "benefit", uncompared: true };
  for (const [compared, differences, rate] of [[1, 0, 100], [1, 1, 0], [0, 0, null]]) {
    const summary = {
      comparison_count: compared,
      mismatch_count: differences + 1,
      uncompared_mismatches: 1,
    };
    const report = {
      suite, summary,
      aggregates: [{ concept: "benefit", ...summary }],
      mismatches: differences ? [difference, skipped] : [skipped],
    };
    const metric = reportMetric(report);
    assert.equal(metric.rate, rate);
    for (const count of counts(report)) {
      const entry = {};
      accumulateExplainedRate(entry, metric, count);
      assert.equal(resolveExplainedRate(entry), rate);
      assert.equal(count, differences);
    }
  }

  const mismatches = [difference, skipped];
  assert.deepEqual(counts({ mismatches }), [1, 1]);
  assert.deepEqual(counts({ mismatches: [{ ...difference, uncompared: 1 }] }), [1, 1]);
  assert.deepEqual(counts({ mismatches, summary: { uncompared_mismatches: 1 } }), [1, 1]);
  assert.deepEqual(counts({ summary: { mismatch_count: 2 } }), [0, 2]);
  const summary = { mismatch_count: 5, uncompared_mismatches: 2 };
  const report = { suite, summary, mismatches };
  assert.deepEqual(counts(report), [1, 3]);
  const causes = [{ suite, ...difference }];
  assert.deepEqual(counts(report, causes), [0, 3]);
  summary.dispositioned = { unexplained_count: 2 };
  assert.deepEqual(counts(report, causes), [0, 2]);
  summary.dispositioned.dispositions_file = "synthetic.yaml";
  assert.deepEqual(counts(report, causes), [2, 2]);

  for (const view of views) {
    assert.throws(() => publishedUnexplained({
      mismatches, summary: { mismatch_count: 1, uncompared_mismatches: 1 },
    }, { view }), /2 mismatch rows/);
    for (const value of [true, -1, 0.5, "1", null, NaN, Infinity, 6]) {
      summary.uncompared_mismatches = value;
      assert.throws(() => publishedUnexplained(report, { view }), /uncompared_mismatches/);
    }
  }
}
