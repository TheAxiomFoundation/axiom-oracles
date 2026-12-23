// Synthetic SNAP-style reports for #687. Pytest also sends parity cases.
import assert from "node:assert/strict";
import {
  CONSERVATIVE_UNEXPLAINED_ENABLED,
  publishedUnexplained,
} from "../src/utils/unexplained.js";

const views = ["dashboard", "scoreboard"];
function counts(report, known_causes = []) {
  return views.map(view => publishedUnexplained(report, { view, known_causes }));
}

if (process.argv.includes("--outcomes")) {
  const reports = await new Response(Bun.stdin.stream()).json();
  const outcomes = reports.map(report => views.map(view => {
    try {
      return publishedUnexplained(report, { view });
    } catch (error) {
      return { error: error.message };
    }
  }));
  console.log(JSON.stringify(outcomes));
} else {
  assert.equal(CONSERVATIVE_UNEXPLAINED_ENABLED, false);
  const suite = "al-snap-ecps";
  const difference = { concept: "benefit", kind: "amount_difference" };
  const error = { case_id: 7, concept: "benefit" };
  const errors = [error];
  const skipped = { ...error, uncompared: true };
  const unsupported = { ...skipped, case_id: 8 };

  const errorCases = [
    [[], 1],
    [[{ case_id: 7, concept: "tax" }], 1],
    [errors, 0],
    [[{ case_id: "7", concept: "benefit" }], 0],
    [[{ id: 7, concept: "benefit" }], 1],
    [[{ case_id: 8, concept: "benefit" }], 1],
    [[null, { case_id: 7, concept: ["benefit"] }], 1],
    [error, 1],
  ];
  assert.deepEqual(
    errorCases.map(([errors]) => counts({ mismatches: [skipped], errors })),
    errorCases.map(([, expected]) => [expected, expected]),
  );
  for (const case_id of [null, "", true, 1.5]) {
    const invalid = { ...error, case_id };
    assert.deepEqual(counts({
      mismatches: [{ ...invalid, uncompared: true }], errors: [invalid],
    }), [1, 1]);
  }
  assert.deepEqual(counts({
    mismatches: [unsupported], errors, summary: { mismatch_count: 1, uncompared_mismatches: 0 },
  }), [1, 1]);

  const mismatches = [difference, skipped];
  assert.deepEqual(counts({ mismatches, errors }), [1, 1]);
  assert.deepEqual(counts({ mismatches: [skipped] }), [1, 1]);
  assert.deepEqual(counts({ mismatches: [{ ...error, uncompared: 1 }], errors }), [1, 1]);
  assert.deepEqual(counts({ mismatches, errors, summary: { uncompared_mismatches: 1 } }), [1, 1]);
  assert.deepEqual(counts({
    mismatches: [difference], summary: { uncompared_mismatches: 1 },
  }), [1, 1]);
  assert.deepEqual(counts({
    mismatches: [skipped, difference], errors, summary: { uncompared_mismatches: 3 },
  }), [1, 1]);
  assert.deepEqual(counts({ mismatches, errors, summary: { mismatch_count: 2 } }), [1, 1]);
  assert.deepEqual(counts({
    mismatches: [skipped, difference], errors, summary: { mismatch_count: 5 },
  }), [1, 4]);
  assert.deepEqual(counts({ summary: { mismatch_count: 2 } }), [0, 2]);
  const summary = { mismatch_count: 5, uncompared_mismatches: 2 };
  const report = { suite, summary, mismatches, errors };
  assert.deepEqual(counts(report), [1, 3]);
  const causes = [{ suite, ...difference }];
  assert.deepEqual(counts(report, causes), [0, 3]);
  summary.dispositioned = { unexplained_count: 2 };
  assert.deepEqual(counts(report, causes), [0, 2]);
  summary.dispositioned.dispositions_file = "synthetic.yaml";
  assert.deepEqual(counts(report, causes), [2, 2]);

  const inconsistent = [
    [
      { mismatch_count: 1, uncompared_mismatches: 1 }, [unsupported],
      "listed compared rows (1) exceed compared mismatches (0)",
    ],
    [
      { mismatch_count: 2, uncompared_mismatches: 1 }, [difference, difference],
      "listed compared rows (2) exceed compared mismatches (1)",
    ],
    [
      { mismatch_count: 2, uncompared_mismatches: 0 }, mismatches,
      "listed uncompared rows (1) exceed uncompared_mismatches (0)",
    ],
    [
      { mismatch_count: 3, uncompared_mismatches: 1 }, [difference, skipped, skipped],
      "listed uncompared rows (2) exceed uncompared_mismatches (1)",
    ],
    [
      { uncompared_mismatches: 0 }, [skipped],
      "listed uncompared rows (1) exceed uncompared_mismatches (0)",
    ],
  ];
  for (const view of views) {
    for (const [summary, mismatches, diagnostic] of inconsistent) {
      assert.throws(() => publishedUnexplained({ summary, mismatches, errors }, { view }), {
        message: `<unknown>: ${diagnostic}`,
      });
    }
    assert.throws(() => publishedUnexplained({
      mismatches, summary: { mismatch_count: 1, uncompared_mismatches: 1 },
    }, { view }), /2 mismatch rows/);
    for (const value of [true, -1, 0.5, "1", null, NaN, Infinity, 6]) {
      summary.uncompared_mismatches = value;
      assert.throws(() => publishedUnexplained(report, { view }), /uncompared_mismatches/);
    }
  }

  if (!process.argv.includes("--counts-only")) {
    const {
      accumulateExplainedRate,
      reportMetric,
      resolveExplainedRate,
    } = await import("../src/utils/suites.js");
    for (const [compared, differences, rate] of [[1, 0, 100], [1, 1, 0], [0, 0, null]]) {
      const summary = {
        comparison_count: compared,
        mismatch_count: differences + 1,
        uncompared_mismatches: 1,
      };
      const report = {
        suite, summary, errors,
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
  }
}
