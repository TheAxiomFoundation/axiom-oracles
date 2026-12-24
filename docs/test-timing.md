# Timing the test suite

`scripts/time_tests.py` measures where the test step spends its time, and
checks whether a set of partial runs is the same as the serial run. CI does not
use it. `uv run pytest -q` stays the authoritative run.

```bash
uv run python scripts/time_tests.py run --out /tmp/serial.json -- -q
uv run python scripts/time_tests.py run --out /tmp/part-1.json -- -q tests/test_provenance.py
uv run python scripts/time_tests.py compare /tmp/serial.json /tmp/part-*.json
```

Write reports outside the checkout: `compare` refuses a run that started or
ended with uncommitted or untracked files.

## What a report holds

For each test module, the seconds spent in:

- `collection`: importing the module and finding its tests;
- `session_setup`: session fixtures, charged to the module that first asks for
  them;
- `fixture_setup`: every other fixture;
- `other_setup`: the rest of pytest's setup;
- `execution`: test bodies, without fixtures they request while running;
- `teardown`: includes a session fixture's cleanup, charged to the last module.

`unattributed_seconds` is what remains of the wall time. A report also lists
each test's name, outcome and shared fixture setups. Parameter values in names
are hashed. Output, error messages and skip reasons are left out.

## What `compare` checks

All runs must come from the same clean commit, Python, platform and packages,
and each must have run every test it collected. Then these must match the serial
run:

- each test, and how many times it ran;
- each outcome, including setup and teardown errors and unexpected passes (a
  `unittest` unexpected success is recorded as `failed`);
- whether the session failed although its tests did not;
- modules skipped at collection;
- which tests shared one setup of each class, module, package or session
  fixture, except pytest's own, such as `tmp_path_factory`. Splitting such a
  group between parts is a difference.

A run that pytest stopped is refused: it exits 2 when a module fails at
collection, and 5 when no test runs, as in a part that holds only skipped modules.

A match means that these recorded observations match, not that the inputs did.
`compare` doesn't check environment variables, the values behind an explicit
parameter id, files outside the commit (ignored ones included), network data,
the clock or random seeds. It also can't see state shared outside fixtures, such
as module globals, unless an outcome changes.

It prints the serial time, the longest part and the total runner time. It does
not decide whether a split is worth it.
