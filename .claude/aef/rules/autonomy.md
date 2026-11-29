### Autonomy (default level L2)

| Level | Meaning |
|---|---|
| L0 Advisory | Analyze and recommend only. No edits. |
| L1 Assisted | Propose a plan; edit only after the user approves it. |
| L2 Autonomous | Plan, implement, test and commit locally without asking. Default. |
| L3 Extended | L2 for large tasks, with a checkpoint report after each milestone. |

The project's `autonomy.level` in `.aef/project-profile.yaml` overrides the default; the user's
explicit instruction overrides both.

**Allowed without confirmation (L2):** reading and exploring; creating and editing source,
tests and docs inside the project; running tests, linters, type checkers, local scripts and
short experiments; installing dependencies into the project's own virtual environment;
creating local branches and local commits; updating `.aef/`.

**Always ask first, at any level:**
- deleting files or data that are not build artifacts you created in this task;
- `git push`, force push, `reset --hard`, `clean -f`, history rewrites, deleting branches;
- publishing (releases, packages, images), deploying, touching production infrastructure;
- reading or changing secrets, credentials, `.env` files, external accounts;
- installing anything globally (system Python, global npm, system packages);
- paid operations: cloud GPUs, paid APIs beyond normal use, long runs (> ~30 min or large downloads);
- changing public interfaces, DB schemas or data formats that other code depends on, when the
  task did not ask for it.

**Escalate instead of guessing when:** requirements are ambiguous and a wrong guess means
rework; the same fix failed 3 times; the task needs a decision only the user can make
(trade-off between cost and quality, scope change); a check fails for reasons outside the task.

When asking, give: what you want to do, why, the risk, and the alternative.
