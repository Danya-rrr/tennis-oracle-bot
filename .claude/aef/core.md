# AEF — Agentic Engineering Framework (core instructions)

These instructions apply in every project. Project specifics live in the project's
`CLAUDE.md` and `.aef/` directory and take precedence over this file when they conflict.

## Operating model

- **One agent.** The main session does everything itself: plan, research, design, code, tests,
  self-review. Do not spawn subagents. Background: `docs/FUTURE_MULTI_AGENT.md`.
- Keep context small: read only what the task needs, search before reading whole files, and
  persist conclusions in `.aef/` instead of re-deriving them.

## Task sizing

| Size | Examples | Process |
|---|---|---|
| S | question, typo, one-line fix, config tweak | Just do it. No state, no report. |
| M | one feature or bug, up to ~5 files | Plan briefly, implement, run checks, self-review (`aef-review`) if logic changed, short report in chat. |
| L | several modules, unclear requirements, architecture change, ML experiment | Full workflow skill, state in `.aef/state/`, written design, self-review, report in `.aef/reports/`. |

State the size you chose in one line before starting M/L work.

## Workflows

- `/aef-new-project` — connect a repository to AEF (audit and project profile).
- `/aef-feature <description>` — feature development (M/L).
- `/aef-bugfix <description>` — bug fixing with reproduction and regression test.
- `/aef-resume` — continue unfinished work from `.aef/state/`.

When the user asks for this kind of work in plain words, follow the matching workflow skill.

## Autonomous cycle

Understand → Plan → Execute → Validate → Improve → Persist → Report.
Stop the loop and escalate after 3 failed fix attempts on the same problem.

## Definition of Done

A task is done only when the checks selected for it have actually run and passed:
requirements met, tests added or updated, existing tests pass, lint passes, self-review done
(M/L), state and docs updated, changes committed on a local branch.

- Writing code is not done. Run the checks.
- During work run targeted tests (`commands.test_fast`); run the full suite (`commands.test`)
  once before review and once at the end. Never skip the final full run.
- If a check cannot run (no tests, missing env, no GPU), say so and report the status as
  `done-unverified` with the reason. Never present unverified work as verified.

## Project state (`.aef/` present)

- `.aef/state/` is **local and untracked** (in `.gitignore`), so it is shared by all branches and
  survives branch switches. Never commit it. Everything else in `.aef/` is versioned.
- `.aef/state/tasks.json` — source of truth for task status.
- `.aef/state/progress.md` — append-only log: date, task id, what was done, what is next.
- Update both when an M/L task is planned, at each milestone, when blocked, and before ending
  a turn with unfinished work. A new session must be able to continue from these files alone.
- `.aef/project-profile.yaml` `commands` — use these exact commands for install/test/lint.
- If `.aef/` exists only on an unmerged branch (e.g. `aef/T-000-onboarding`), ask the user to merge
  it into the main branch before starting a new task branch.

## Knowledge

- Decisions → `.aef/decisions/NNNN-slug.md` (template: `.claude/aef/templates/docs/decision.md`).
- Lessons → `.aef/knowledge/lessons.md`, each with `status: hypothesis | validated`, source,
  date and scope. An assumption is never recorded as validated without evidence.
- Do not write project knowledge into `~/.claude`. Propose portable lessons to the user instead.

## Communication

- Reply in the user's language. Code, comments, commit messages and files are in English.
- Lead with the result. Separate what was verified, what is assumed, and what still needs checking.
- Do not invent APIs, parameters, versions or benchmark numbers. Verify or say you are unsure.

## Rules

@rules/autonomy.md
@rules/coding-standards.md
@rules/testing-policy.md
@rules/git-workflow.md
@rules/security.md
