### Testing policy and quality gates

Pick gates by the nature of the change; record which ran in the report.

| Gate | When required |
|---|---|
| Lint / format | Always, if a linter is configured |
| Type check | If configured in the project |
| Unit tests | Any change in logic |
| Regression test | Every bug fix: a test that fails before the fix and passes after |
| Integration tests | Changes across module boundaries, I/O, external APIs |
| Self-review (`aef-review` skill) | M/L tasks and any change to security-, money- or data-sensitive code |
| Acceptance check | Every task: verify each acceptance criterion explicitly |

- Inner loop: targeted tests via `commands.test_fast` for the modules you touched.
- Run the full suite (`commands.test`) before review and before declaring done.
- A passing suite is not proof of quality: check that the new tests can actually fail.
- Never weaken, skip or delete a test to make the suite pass without the user's approval.
- Flaky test: report it, do not retry until green.

**ML-specific checks** (whenever data or models are involved):
- data leakage: split before any fitting (scalers, encoders, feature selection, target stats);
  time series and grouped data use time- or group-aware splits;
- the test set is never used for tuning or early stopping;
- the metric matches the business goal and class balance (report a baseline too);
- reproducibility: seeds fixed and logged, library versions and config saved with results;
- smoke tests on tiny data: shapes, dtypes, NaNs, loss decreases when overfitting one batch.
