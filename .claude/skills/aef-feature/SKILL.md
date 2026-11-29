---
name: aef-feature
description: Feature development workflow for M/L tasks - requirements, design, plan, implementation, tests, independent review, fixes, final verification, state and report. Use when the user asks to implement new functionality that touches more than a couple of files or needs design decisions.
argument-hint: "<feature description>"
---

# Workflow: Feature Development

Request: $ARGUMENTS

## 1. Understand
- Read `.aef/project-context.md`, `.aef/project-profile.yaml`, open tasks in `.aef/state/tasks.json`.
- Restate the feature as acceptance criteria (testable statements). Choose size S/M/L.
- If a wrong guess about requirements means rework, ask the user now - all questions at once.
  Otherwise list your assumptions and continue.

## 2. Register
- Check that `.aef/` exists on the main branch. If it is only on an unmerged onboarding branch,
  stop and ask the user to merge it first.
- Add or update the task in `.aef/state/tasks.json` (`in_progress`, acceptance criteria, branch).
  State is untracked: do not `git add` it.
- Create branch `aef/<task-id>-<slug>` from the main branch.

## 3. Explore and design
- M: read the affected code yourself.
- L: delegate to `aef-architect` with requirements, constraints and relevant paths. Use
  `aef-researcher` in parallel if a decision depends on external facts.
- Review the design critically before accepting it. Record costly-to-reverse decisions in
  `.aef/decisions/`.

## 4. Plan
Ordered small steps, each with a verification command. For L tasks write the plan into the task
entry (`plan` field) and append to `progress.md`.

## 5. Implement
Step by step. After each step run targeted tests (`commands.test_fast` with the test modules for
the code you touched) and lint on changed files. Commit each working step.
Update `progress.md` at milestones.

## 6. Test
- Write tests for the new behavior yourself for M tasks.
- For L tasks delegate to `aef-qa-engineer` (acceptance criteria, changed files, commands)
  for an independent test pass and edge cases.

## 7. Review
Run the full suite (`commands.test`) first; review a green build.
For M/L: delegate to `aef-code-reviewer` with the acceptance criteria, base branch and check
results. Do not review your own work as a substitute.

## 8. Fix
Address every critical/major finding. For minor ones, fix or justify. Re-run checks. If the
reviewer requested changes on logic, request a second review of the changed parts only.

## 9. Final verification
Full relevant test suite, lint, type check (if configured), each acceptance criterion checked
explicitly. Record results in the task's `checks`.

## 10. Persist and report
- Task status `done` (or `done-unverified` with reason); `progress.md` entry; lessons with
  correct `status`.
- L tasks: `.aef/reports/<date>-<task-id>.md` from `.claude/aef/templates/docs/task-report.md`.
- Final message to the user: result, checks with actual outcomes, files changed, open issues,
  next steps. Do not push; offer it.
