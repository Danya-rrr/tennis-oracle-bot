---
name: aef-testing
description: Test strategy and implementation - choosing what to test at which level, writing deterministic pytest tests, regression tests, edge cases, fixtures, and running the suite with accurate reporting. Use when writing or updating tests, assessing test coverage, or validating a change.
---

# Testing

## Purpose
Give fast, reliable evidence that the code meets its requirements and keeps doing so.

## When to use
After or alongside implementation; for every bug fix (regression test); when assessing a
project's test infrastructure.

## Inputs
Requirements/acceptance criteria, the diff or module under test, test commands from
`.aef/project-profile.yaml`, existing test conventions (fixtures, markers, layout).

## Procedure
1. **Learn the conventions.** Test layout, `conftest.py` fixtures, markers (slow, gpu,
   integration), how the suite is run in CI.
2. **Plan cases.** From the acceptance criteria: happy path, boundaries (empty, single, max),
   invalid input and error paths, None/NaN, types, ordering, idempotency. For bugs: the exact
   failing scenario first.
3. **Choose the level.** Unit for pure logic; integration for I/O, DB, file formats, module
   boundaries; acceptance for user-visible behavior. Mock only external systems (network,
   paid APIs, clock), not our own logic.
4. **Write tests.** Arrange-Act-Assert, one behavior per test, descriptive names
   (`test_<unit>_<condition>_<expected>`), `pytest.mark.parametrize` for tables of cases,
   `tmp_path` for files, fixed seeds.
5. **Prove they can fail.** Run the new test against the unfixed code or a deliberately broken
   expectation when cheap.
6. **Run.** New tests, then the full relevant suite, then lint on test files.
7. **Report.** Exact commands, pass/fail counts, failing ids with short error excerpts,
   coverage gaps that remain.
8. **Never** weaken, skip or delete an existing test to get a green run.

## ML-specific tests
- Data: schema, dtypes, value ranges, no duplicates across splits, no future information in
  features for time series, class distribution report.
- Model: output shapes/dtypes, forward pass on a tiny batch, loss decreases when overfitting one
  batch, save/load round-trip gives identical outputs, determinism with fixed seed (CPU).
- Evaluation: metric function tested against hand-computed values; baseline comparison.
- Keep GPU and long tests behind markers; the default suite must run on CPU in minutes.

## Tools
pytest (and the project's test runner), Bash, Read/Grep, Edit/Write for test files.

## Quality criteria
Deterministic, isolated, fast by default, test behavior rather than implementation details,
each acceptance criterion maps to at least one check.

## Output
Test files, the command log with results, list of uncovered risks.

## Typical mistakes
- Tests that mirror the implementation and cannot fail.
- Asserting only "no exception was raised".
- Shared mutable state between tests; order dependence.
- Network or real paid API calls in the default suite.
