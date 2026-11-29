---
name: aef-bugfix
description: Bug fixing workflow - reproduce with a failing test, find the root cause, minimal fix, regression test, side-effect check, documented cause. Use when the user reports a bug, error, wrong output or failing test that is not a one-line obvious fix.
argument-hint: "<bug description or error>"
---

# Workflow: Bug Fixing

Report: $ARGUMENTS

Follow the aef-debugging procedure. Steps:

1. **Intake.** Collect: symptom, expected vs actual, error text, reproduction steps,
   environment, when it started. Register the task in `.aef/state/tasks.json` (if `.aef/`
   exists; state is untracked, do not commit it) and create branch `aef/<task-id>-fix-<slug>`
   from the main branch.
   If the bug affects stored data or metrics, measure the impact first (how many records,
   which ones) so the fix has a before/after number.
2. **Reproduce.** Write a failing test that captures the bug (delegate to `aef-qa-engineer` if
   the reproduction is non-trivial). Run it and show it fails for the right reason.
   If you cannot reproduce, stop and report what you tried and what data you need.
3. **Root cause.** Localize and test hypotheses one at a time. Use `git log`/`git bisect` for
   regressions. Write down the cause and why existing tests missed it.
4. **Fix.** Minimal change at the cause. Grep for the same pattern elsewhere and list hits.
5. **Verify.** Regression test passes (`commands.test_fast`), then the full suite
   (`commands.test`) and lint pass. If the bug corrupted stored data, report how to repair it
   (or write a repair command) - do not rewrite user data without confirmation.
6. **Side effects.** For non-trivial fixes or sensitive code, delegate to `aef-code-reviewer`
   with the bug description, root cause and diff.
7. **Document.** `progress.md` entry; add a lesson to `.aef/knowledge/lessons.md` if the cause
   was non-obvious; commit `fix: <what> (<task-id>)` with the cause in the body.
8. **Report.** Symptom -> root cause -> fix -> evidence (commands and results) -> similar risks
   found -> next steps.
