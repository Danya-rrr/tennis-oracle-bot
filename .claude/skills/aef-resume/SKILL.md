---
name: aef-resume
description: Continue unfinished AEF work in this project from saved state - reads .aef/state, git status and the latest report, summarizes where things stand and resumes the in-progress task. Use when the user says continue, resume, where were we, or returns to a project after a break.
argument-hint: "[task id]"
---

# Workflow: Resume

Requested task: $ARGUMENTS

1. Read `.aef/state/tasks.json` and the last ~50 lines of `.aef/state/progress.md`.
2. Check the repository: `git status`, current branch, `git log --oneline -10`. Compare with
   the state files and note any drift (uncommitted changes, branch mismatch, commits not in
   the log). State is local and shared by all branches; the task's `branch` field says where
   its code lives - switch to it if needed.
3. Pick the task: the one given in the arguments, otherwise the single `in_progress` task.
   If there are several or none, list them with their next steps and ask which to continue.
4. Re-establish context cheaply: read the task's plan and the files it lists. Do not re-run the
   whole analysis.
5. Run the project's test command once to confirm the starting point is green (or record
   what is red).
6. Tell the user in 3-6 lines: task, what is done, what is next, any drift found. Then continue
   with the next step of the task's workflow (`aef-feature` or `aef-bugfix`), keeping state
   files updated.
