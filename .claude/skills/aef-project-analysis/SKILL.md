---
name: aef-project-analysis
description: Systematic analysis of an unfamiliar repository - stack, structure, entry points, build/test/lint commands, data flow, quality and risks. Use when onboarding a new project, before a large change in code you have not seen, or when asked for a technical audit.
---

# Project analysis

## Purpose
Build an accurate, evidence-based picture of a repository that is good enough to plan work
in it without re-reading the whole codebase every session.

## When to use
- Connecting a repository to AEF (`/aef-new-project`).
- Technical audit requests.
- Before an L-size change in an area you have not read.

## Inputs
Repository root. Optional: the user's goals for the project, known pain points.

## Procedure
1. **Inventory.** List top-level structure (skip `.git`, venvs, `node_modules`, build dirs).
   Read README, dependency files (`pyproject.toml`, `requirements*.txt`, lock files,
   `CMakeLists.txt`, `package.json`), CI configs, Dockerfiles, existing `CLAUDE.md`.
2. **Stack.** Languages, frameworks, Python version, package manager, key libraries with
   versions from lock/requirement files.
3. **Commands.** Find the real install/test/lint/typecheck/run commands (CI config, Makefile,
   pyproject scripts, README). Run the test and lint commands once if they are cheap
   (< ~2 min) and report the actual result. Do not install anything globally.
4. **Structure.** Entry points, main modules and their responsibilities, dependency direction
   between modules, configuration handling, data and model artifacts locations.
5. **Data flow.** For the main use case, trace input to output through the code (with file refs).
6. **Quality.** Test coverage shape (what is tested, what is not), lint state, type hints,
   error handling, logging, duplicated code, dead code, TODO/FIXME hot spots.
7. **Risks.** Secrets in repo, missing reproducibility (seeds, versions), fragile scripts,
   large files in git, single points of failure. For ML: leakage risks, evaluation setup.
8. **Gaps.** List what you could not determine and how to find it.

## Tools
Glob/Grep/Read for code; Bash for `git log --oneline -20`, `git ls-files | wc -l`, running the
test/lint commands. For very large repositories, script the inventory (AST, grep) first.

## Quality criteria
- Every non-obvious claim has a file reference.
- Commands are ones you found or ran, marked `verified` (ran) or `found` (not run).
- Unknowns are listed, not filled with guesses.

## Output
Markdown report with sections 2-8 above, followed by a filled `project-profile.yaml`
(`commands`, `technology`, `testing`, `ml`) and a 30-60 line `project-context.md` draft:
what the project is, how to run it, module map, conventions, gotchas.

## Typical mistakes
- Describing the intended architecture from the README instead of the actual code.
- Listing every file instead of explaining responsibilities.
- Running expensive commands (full training, large downloads) during analysis.
