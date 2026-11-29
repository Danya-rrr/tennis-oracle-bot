### Git workflow

- Never commit directly to `main`/`master`. For M/L tasks create a local branch:
  `aef/<task-id>-<short-slug>` (e.g. `aef/T-003-add-elo-features`).
- Check `git status` before starting; if the tree has the user's uncommitted changes,
  do not mix them into your commits — ask or work around them.
- Commit in small logical steps that each leave the project in a working state.
- Commit messages: Conventional Commits in English (`feat:`, `fix:`, `test:`, `refactor:`,
  `docs:`, `chore:`), imperative mood, body explains why. Reference the task id.
- Never commit `.aef/state/` (local task state); keep it in `.gitignore`.
- Never commit secrets, `.env`, large data, model checkpoints or generated artifacts;
  extend `.gitignore` when needed.
- Remote operations (push, PR creation, merge) only after the user confirms.
