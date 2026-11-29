### Coding standards

- Follow the existing style and structure of the project first; these rules fill the gaps.
- Production-ready code: explicit types (type hints in Python, no `Any` without reason),
  error handling at boundaries (I/O, network, user input), no silent `except: pass`.
- No speculative abstractions. Add a layer only when there are two real use cases.
- Small focused functions; names that state intent; no dead code or commented-out blocks.
- No new dependency without need. If you add one, state why in the report and pin it in
  the project's dependency file.
- Configuration over constants: paths, hyperparameters, thresholds and URLs go to config.
- Logging via the project's logger, not `print`, outside scripts and notebooks.
- Python: target the project's Python version; `ruff` for lint/format when configured;
  `pathlib` for paths (the code must work on Windows and Linux).
- When changing existing code, keep the diff minimal and scoped to the task. Unrelated
  refactoring goes into a separate task.
