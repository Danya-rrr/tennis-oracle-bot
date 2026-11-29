---
name: aef-new-project
description: Connect a repository to AEF - create the .aef/ project layer, run a full technical audit with specialist agents, and fill the project profile, architecture, context and initial state.
disable-model-invocation: true
argument-hint: "[notes about the project or goals]"
---

# Workflow: New Project

User notes: $ARGUMENTS

Goal: after this workflow AEF knows what the project is, how to build/test/run it, where the
risks are, and has state files to continue work in future sessions.

## Steps

1. **Preconditions.** Confirm the current directory is the repository root and is a git repo
   (`git rev-parse --show-toplevel`). Check `git status`; do not touch uncommitted user changes.
2. **Scaffold.** If `.aef/` does not exist, run:
   `powershell.exe -NoProfile -ExecutionPolicy Bypass -File ".claude/aef/scripts/init-project.ps1" -Path .`
   It creates `.aef/` from templates, pre-fills detected stack and commands, and adds the
   `@.aef/project-context.md` import to the project `CLAUDE.md`. If `.aef/` exists, read it
   and only update what is missing or outdated.
3. **Parallel audit.** In one message launch:
   - `aef-architect`: architecture audit using the aef-project-analysis procedure - structure,
     module responsibilities, data flow, dependency direction, design risks.
   - `aef-qa-engineer`: test infrastructure assessment - how tests are run, run the suite and
     lint once if cheap, coverage shape, missing test categories. No new tests in this step.
   Then, only if useful:
   - `aef-researcher`: if dependencies look outdated, unusual or conflicting - check installed
     versions against current releases and known breaking changes.
   - `aef-code-reviewer`: review the 3-5 riskiest files found by the architect (not the whole repo).
4. **Consolidate.** Merge results yourself. Resolve contradictions by reading the code.
   Mark every command as `verified` (ran) or `found` (not run). Record the measured full-suite
   duration in `testing.full_suite_seconds` and set a working `commands.test_fast` (verify it on
   one test module). If no linter is configured, recommend a dev-only one that does not change
   runtime dependencies.
5. **Write the project layer.**
   - `.aef/project-profile.yaml` - stack, exact `commands`, testing, quality, autonomy, ml.
   - `.aef/architecture.md` - module map, data flow, key decisions observed, risks.
   - `.aef/project-context.md` - 30-60 lines; loaded into every session, so only what is
     needed constantly: purpose, how to run/test, module map, conventions, gotchas.
   - `.aef/state/tasks.json` - add recommended follow-up tasks with status `todo`.
   - `.aef/state/progress.md` - entry for the onboarding.
   - `.aef/reports/<YYYY-MM-DD>-onboarding.md` - full audit report
     (template: `.claude/aef/templates/docs/task-report.md`).
6. **Commit.** On a local branch `aef/T-000-onboarding`: `chore(aef): connect project to AEF`.
   Commit `.aef/` except `.aef/state/` (it is in `.gitignore`), plus `CLAUDE.md` and `.gitignore`.
   Do not push.
7. **Report to the user** (in their language): what the project is, verified commands, top
   risks (max 5), recommended first tasks, and anything you could not determine. Tell them to
   merge `aef/T-000-onboarding` into the main branch before the first task, with the exact
   command (`git switch <main> && git merge aef/T-000-onboarding`).

## Done when
Profile has real commands, context file is within 60 lines, state files exist, report written,
changes committed locally.
