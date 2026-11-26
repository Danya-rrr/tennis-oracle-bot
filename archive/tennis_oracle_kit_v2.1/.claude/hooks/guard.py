#!/usr/bin/env python3
"""PreToolUse guard for the Tennis Oracle multi-agent workflow.

Reads the hook payload from stdin. Exit code 2 blocks the tool call and shows
stderr to Claude; exit code 0 allows it. Stdlib only.

What it enforces (best-effort guardrail; taskctl enforces the state machine itself):
* nobody edits tasks/state.json, .claude/settings*.json, .claude/hooks/, scripts/taskctl.py, configs/*.lock,
  configs/books/ and configs/sources/licenses.yaml (book rules and data licenses are written by the human);
* subagents do not edit tasks/board.yaml, CLAUDE.md, docs/CONTRACTS.md, docs/DECISIONS.md, .claude/**;
* configs/eval.yaml, configs/betting.yaml, configs/staking.yaml are read-only once their .lock exists;
* taskctl roles: claim/submit -> owning subagent, approve/reject -> reviewer,
  done/unblock/reopen -> lead (main session), gate/human-done/freeze/freeze-eval -> human only (own terminal);
* money CLI commands that move real or paper money or record live bets (ledger deposit/withdraw/adjust,
  placement confirm/skip/book-state) are human only;
* nobody installs browser-automation/scraping packages, calls bookmaker websites from the shell, or writes
  bookmaker website domains into code (src/, deploy/, pipelines/) — betting is manual (ADR-013);
* subagents never push, switch to main, reset --hard, delete branches or remove worktrees; nobody force-pushes.

Set TENNIS_GUARD_LEGACY=1 only if your Claude Code build does not send `agent_type`
in hook input (role checks are then skipped; file protections still apply).
"""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
from pathlib import Path
from typing import Any, NoReturn

Payload = dict[str, Any]

ALWAYS_PROTECTED = (
    "tasks/state.json",
    ".claude/settings.json",
    ".claude/settings.local.json",
    ".claude/hooks/",
    "scripts/taskctl.py",
    "configs/eval.lock",
    "configs/betting.lock",
    "configs/staking.lock",
    "configs/books/",
    "configs/sources/licenses.yaml",
)
LEAD_ONLY = (
    "tasks/board.yaml",
    "CLAUDE.md",
    "docs/CONTRACTS.md",
    "docs/DECISIONS.md",
    ".claude/",
)
FROZEN_CONFIGS = {
    "configs/eval.yaml": "configs/eval.lock",
    "configs/betting.yaml": "configs/betting.lock",
    "configs/staking.yaml": "configs/staking.lock",
}
REVIEWER = "reviewer"

HUMAN_ONLY_CMDS = {"gate", "human-done", "freeze", "freeze-eval"}
HUMAN_MONEY_CMD = re.compile(
    r"tennis[./]betting[./](ledger|placement)\b[^|;&]*\b(deposit|withdraw|adjust|confirm|skip|book-state)\b"
)
BANNED_PACKAGES = re.compile(
    r"\b(uv\s+(add|pip\s+install)|pip3?\s+install|python3?\s+-m\s+pip\s+install)\b[^|;&]*"
    r"\b(selenium|playwright|pyppeteer|undetected[-_]chromedriver|mechanize|splinter|requests[-_]html|"
    r"cloudscraper|helium|botasaurus|seleniumbase)\b",
    re.IGNORECASE,
)
BOOKMAKER_DOMAINS = re.compile(
    r"\b(betclic|sts|superbet|e?fortuna|totalbet|lvbet|forbet|betfan|etoto|fuksiarz|pzbuk|noblebet|betters|comeon|traf|gobet)"
    r"\.(pl|com)\b",
    re.IGNORECASE,
)
CODE_DIRS = ("src/", "deploy/", "pipelines/")
REVIEWER_CMDS = {"approve", "reject"}
LEAD_CMDS = {"done", "unblock", "reopen"}
IMPLEMENTER_CMDS = {"claim", "submit"}

READ_ONLY_BINARIES = {"cat", "less", "head", "tail", "grep", "rg", "wc", "ls", "jq", "diff", "stat", "file", "yq"}
SUBAGENT_GIT_FORBIDDEN = (
    (r"\bgit\s+push\b", "subagents never push"),
    (r"\bgit\s+(checkout|switch)\s+(-\w+\s+)*main\b", "subagents never switch to main"),
    (r"\bgit\s+reset\s+--hard\b", "no hard resets in agent worktrees"),
    (r"\bgit\s+branch\s+(-D|--delete)\b", "branch deletion is the lead's job"),
    (r"\bgit\s+worktree\s+remove\b", "worktree removal is the lead's job"),
)
EVERYONE_GIT_FORBIDDEN = ((r"\bgit\s+push\b.*(\s--force\b|\s-f\b|\s--force-with-lease\b)", "force push is forbidden"),)


def block(msg: str) -> NoReturn:
    print(f"BLOCKED by .claude/hooks/guard.py: {msg}", file=sys.stderr)
    sys.exit(2)


def project_dir(payload: Payload) -> Path:
    env = os.environ.get("CLAUDE_PROJECT_DIR")
    return Path(env or payload.get("cwd") or os.getcwd()).resolve()


def repo_relative(file_path: str, cwd: str, root: Path) -> str:
    p = Path(file_path)
    if not p.is_absolute():
        p = Path(cwd or root) / p
    norm = os.path.normpath(str(p)).replace("\\", "/")
    m = re.search(r"/\.claude/worktrees/[^/]+/(.*)$", norm)
    if m:
        return m.group(1)
    root_s = str(root).replace("\\", "/").rstrip("/") + "/"
    return norm[len(root_s) :] if norm.startswith(root_s) else norm


def matches(rel: str, protected: tuple[str, ...]) -> str | None:
    for item in protected:
        if (item.endswith("/") and rel.startswith(item)) or rel == item:
            return item
    return None


def is_subagent(payload: Payload) -> bool:
    return bool(payload.get("agent_type"))


def is_locked(lock_rel: str, root: Path, cwd: str) -> bool:
    candidates = {root / lock_rel}
    if cwd:
        candidates.add(Path(cwd) / lock_rel)
    return any(c.exists() for c in candidates)


def written_text(tool_input: dict[str, Any]) -> str:
    parts = [str(tool_input.get(k) or "") for k in ("content", "new_string", "new_source")]
    for edit in tool_input.get("edits") or []:
        if isinstance(edit, dict):
            parts.append(str(edit.get("new_string") or ""))
    return "\n".join(parts)


def check_file_edit(payload: Payload, rel: str, root: Path, tool_input: dict[str, Any]) -> None:
    hit = matches(rel, ALWAYS_PROTECTED)
    if hit:
        block(
            f"'{rel}' is protected ({hit}). State changes go through scripts/taskctl.py; "
            "config, book rules and licenses are written by the human."
        )
    if is_subagent(payload):
        hit = matches(rel, LEAD_ONLY)
        if hit:
            block(f"'{rel}' is lead-owned. Report a CONTRACT/BOARD CHANGE REQUEST in your final message instead.")
    lock = FROZEN_CONFIGS.get(rel)
    if lock and is_locked(lock, root, payload.get("cwd", "")):
        block(f"{rel} is frozen ({lock} exists). Only the human can start a new freeze period.")
    if rel.startswith(CODE_DIRS):
        m = BOOKMAKER_DOMAINS.search(written_text(tool_input))
        if m:
            block(f"bookmaker website '{m.group(0)}' in code: betting is manual, no site access from code (ADR-013).")


def taskctl_subcommand(command: str) -> tuple[str | None, str | None]:
    m = re.search(r"taskctl(?:\.py)?\s+([a-z][a-z-]*)", command)
    if not m:
        return None, None
    agent = re.search(r"--agent[ =]([A-Za-z0-9_-]+)", command)
    return m.group(1), (agent.group(1) if agent else None)


def check_taskctl(payload: Payload, command: str) -> None:
    sub, agent_flag = taskctl_subcommand(command)
    if sub is None:
        return
    legacy = os.environ.get("TENNIS_GUARD_LEGACY") == "1"
    agent_type = payload.get("agent_type") or ""
    if sub in HUMAN_ONLY_CMDS:
        block(f"`taskctl {sub}` is human-only. Ask the user to run it in their own terminal.")
    if legacy:
        return
    if sub in REVIEWER_CMDS and agent_type != REVIEWER:
        block(f"`taskctl {sub}` may only be run by the reviewer subagent.")
    if sub in LEAD_CMDS and agent_type:
        block(f"`taskctl {sub}` is reserved for the lead (main session).")
    if sub in IMPLEMENTER_CMDS:
        if not agent_type:
            block(
                f"the lead does not implement tasks; dispatch the owning subagent instead of running `taskctl {sub}`."
            )
        if agent_flag != agent_type:
            block(f"--agent must equal your own agent type ('{agent_type}').")
    if sub in REVIEWER_CMDS | {"block"} and agent_flag and agent_type and agent_flag != agent_type:
        block(f"--agent must equal your own agent type ('{agent_type}').")


def mentions_protected_write(command: str, protected: tuple[str, ...]) -> str | None:
    hits = [p for p in protected if p.rstrip("/") in command]
    if not hits:
        return None
    try:
        tokens = shlex.split(command, posix=True)
    except ValueError:
        tokens = command.split()
    first = Path(tokens[0]).name if tokens else ""
    writes = bool(
        re.search(
            r"(>|\btee\b|\bsed\s+-i|\bperl\s+-i|\brm\b|\bmv\b|\bcp\b|\btruncate\b|\btouch\b|"
            r"\bgit\s+(checkout|restore|rm|mv)\b|\bopen\(|write_text|unlink)",
            command,
        )
    )
    if first in READ_ONLY_BINARIES and not re.search(r">|\btee\b", command):
        return None
    if first == "git" and re.match(r"git\s+(diff|log|show|status|blame)\b", command):
        return None
    return hits[0] if writes else None


def check_bash(payload: Payload, command: str, root: Path) -> None:
    check_taskctl(payload, command)
    if HUMAN_MONEY_CMD.search(command):
        block("money commands (ledger deposit/withdraw/adjust, placement confirm/skip/book-state) are human-only; "
              "ask the user to run it in their own terminal.")
    if BANNED_PACKAGES.search(command):
        block("browser automation / scraping packages are forbidden: betting is manual (ADR-013), no scraping (CLAUDE.md).")
    m = BOOKMAKER_DOMAINS.search(command)
    if m:
        block(f"shell access to bookmaker website '{m.group(0)}' is forbidden (ADR-013).")
    for pattern, why in EVERYONE_GIT_FORBIDDEN:
        if re.search(pattern, command):
            block(why)
    hit = mentions_protected_write(command, ALWAYS_PROTECTED)
    if hit:
        block(f"shell command would modify protected '{hit}'.")
    if is_subagent(payload):
        for pattern, why in SUBAGENT_GIT_FORBIDDEN:
            if re.search(pattern, command):
                block(why)
        hit = mentions_protected_write(command, LEAD_ONLY)
        if hit:
            block(f"shell command would modify lead-owned '{hit}'.")
    for cfg, lock in FROZEN_CONFIGS.items():
        if is_locked(lock, root, payload.get("cwd", "")) and mentions_protected_write(command, (cfg,)):
            block(f"{cfg} is frozen ({lock} exists).")


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        sys.exit(0)  # fail open on malformed input; taskctl still enforces the state machine
    tool = payload.get("tool_name", "")
    tool_input = payload.get("tool_input") or {}
    root = project_dir(payload)
    cwd = payload.get("cwd", "")
    if tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
        file_path = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
        if file_path:
            check_file_edit(payload, repo_relative(file_path, cwd, root), root, tool_input)
    elif tool == "Bash":
        check_bash(payload, str(tool_input.get("command", "")), root)
    sys.exit(0)


if __name__ == "__main__":
    main()
