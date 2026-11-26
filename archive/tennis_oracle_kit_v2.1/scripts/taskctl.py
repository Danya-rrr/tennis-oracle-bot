#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml>=6.0"]
# ///
"""taskctl — task board state machine for the Tennis Oracle multi-agent workflow.

Definitions live in ``tasks/board.yaml`` (edited by the lead/human only).
Runtime state lives in ``tasks/state.json`` (written by this tool only).
Both are resolved in the MAIN worktree, so the tool behaves the same when it is
called from the main checkout or from any agent worktree.

Lifecycle of a code task::

    todo --claim--> in_progress --submit--> review --approve--> approved --done--> done
                         ^                     |
                         +------reject---------+

* ``claim``   (implementer, inside its worktree): deps must be ``done``; switches to branch task/<ID>.
* ``submit``  (implementer): clean tree, files within allowed paths, checks + task test green.
* ``approve`` (reviewer only): re-runs checks + test in a fresh detached checkout of the submitted sha.
* ``done``    (lead, after merging task/<ID> into main): re-runs main checks on a fresh checkout of main.
* ``gate`` / ``human-done`` / ``freeze <eval|betting|staking>`` (alias ``freeze-eval``): human only
  (blocked for agents by the guard hook). A frozen config must match its lock on submit/approve/done.

Usage: ``uv run scripts/taskctl.py <command> ...`` (see ``--help``).
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import fnmatch
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn

import yaml

STATUSES = ("todo", "in_progress", "review", "approved", "done", "blocked")
KINDS = ("code", "gate", "human")
HUMAN = "human"
REVIEWER = "reviewer"
LOG_TAIL_LINES = 80


class TaskctlError(Exception):
    """Expected, user-facing failure."""


def die(msg: str) -> NoReturn:
    raise TaskctlError(msg)


def now_iso() -> str:
    return dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat()


# --------------------------------------------------------------------------- git


def run_git(*args: str, cwd: Path, check: bool = True) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if check and proc.returncode != 0:
        die(f"git {' '.join(args)} failed:\n{proc.stderr.strip() or proc.stdout.strip()}")
    return proc.stdout.strip()


def git_ok(*args: str, cwd: Path) -> bool:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True).returncode == 0


def toplevel(cwd: Path) -> Path:
    return Path(run_git("rev-parse", "--show-toplevel", cwd=cwd)).resolve()


def find_main_root(cwd: Path) -> Path:
    common = Path(run_git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=cwd)).resolve()
    if common.name != ".git":
        die(f"unsupported repository layout (git common dir: {common})")
    return common.parent


def current_branch(cwd: Path) -> str:
    return run_git("rev-parse", "--abbrev-ref", "HEAD", cwd=cwd)


def is_dirty(cwd: Path) -> list[str]:
    out = run_git("status", "--porcelain", cwd=cwd)
    return [line for line in out.splitlines() if line.strip()]


def branch_exists(name: str, cwd: Path) -> bool:
    return git_ok("show-ref", "--verify", "--quiet", f"refs/heads/{name}", cwd=cwd)


def changed_files(base: str, head: str, cwd: Path) -> list[str]:
    out = run_git("diff", "--name-only", "--no-renames", f"{base}...{head}", cwd=cwd)
    return [line for line in out.splitlines() if line.strip()]


# ------------------------------------------------------------------------- board


@dataclass(frozen=True)
class Task:
    id: str
    title: str
    kind: str
    stage: int
    owner: str
    deps: tuple[str, ...]
    paths: tuple[str, ...]
    test: str | None
    checks: tuple[str, ...] | None
    main_checks: tuple[str, ...] | None
    report: str | None
    timeout: int
    raw: dict[str, Any]


@dataclass(frozen=True)
class Board:
    main_branch: str
    default_checks: tuple[str, ...]
    default_main_checks: tuple[str, ...]
    always_allowed: tuple[str, ...]
    default_timeout: int
    tasks: dict[str, Task]

    def get(self, task_id: str) -> Task:
        task = self.tasks.get(task_id)
        if task is None:
            die(f"unknown task id: {task_id}")
        return task

    def checks_for(self, task: Task) -> list[str]:
        base = list(self.default_checks if task.checks is None else task.checks)
        return base + ([task.test] if task.test else [])

    def main_checks_for(self, task: Task) -> list[str]:
        base = list(self.default_main_checks if task.main_checks is None else task.main_checks)
        return base + ([task.test] if task.test else [])

    def allowed_patterns(self, task: Task) -> list[str]:
        return list(task.paths) + [p.format(id=task.id) for p in self.always_allowed]


def _tuple_or_none(value: Any) -> tuple[str, ...] | None:
    if value is None:
        return None
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        die(f"expected a list of strings, got: {value!r}")
    return tuple(value)


def load_board(root: Path) -> Board:
    path = root / "tasks" / "board.yaml"
    if not path.exists():
        die(f"board not found: {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    defaults = data.get("defaults") or {}
    default_timeout = int(defaults.get("timeout", 1800))
    tasks: dict[str, Task] = {}
    for raw in data.get("tasks") or []:
        if not isinstance(raw, dict) or "id" not in raw:
            die(f"malformed task entry: {raw!r}")
        tid = str(raw["id"])
        if tid in tasks:
            die(f"duplicate task id: {tid}")
        tasks[tid] = Task(
            id=tid,
            title=str(raw.get("title", "")),
            kind=str(raw.get("kind", "code")),
            stage=int(raw.get("stage", 0)),
            owner=str(raw.get("owner", "")),
            deps=tuple(str(d) for d in raw.get("deps") or []),
            paths=tuple(str(p) for p in raw.get("paths") or []),
            test=(str(raw["test"]) if raw.get("test") else None),
            checks=_tuple_or_none(raw.get("checks")),
            main_checks=_tuple_or_none(raw.get("main_checks")),
            report=(str(raw["report"]) if raw.get("report") else None),
            timeout=int(raw.get("timeout", default_timeout)),
            raw=raw,
        )
    return Board(
        main_branch=str(data.get("main_branch", "main")),
        default_checks=_tuple_or_none(defaults.get("checks")) or (),
        default_main_checks=_tuple_or_none(defaults.get("main_checks")) or (),
        always_allowed=_tuple_or_none(defaults.get("always_allowed")) or (),
        default_timeout=default_timeout,
        tasks=tasks,
    )


def known_agents(root: Path) -> set[str]:
    agents_dir = root / ".claude" / "agents"
    return {p.stem for p in agents_dir.glob("*.md")} if agents_dir.is_dir() else set()


def path_allowed(path: str, patterns: Sequence[str]) -> bool:
    for pattern in patterns:
        if pattern.endswith("/"):
            if path.startswith(pattern):
                return True
        elif fnmatch.fnmatchcase(path, pattern):
            return True
    return False


def _static_prefix(pattern: str) -> str:
    cut = len(pattern)
    for ch in "*?[":
        idx = pattern.find(ch)
        if idx != -1:
            cut = min(cut, idx)
    return pattern[:cut]


def patterns_overlap(a: Sequence[str], b: Sequence[str]) -> list[tuple[str, str]]:
    hits: list[tuple[str, str]] = []
    for pa in a:
        for pb in b:
            sa, sb = _static_prefix(pa), _static_prefix(pb)
            if sa.startswith(sb) or sb.startswith(sa):
                hits.append((pa, pb))
    return hits


# ------------------------------------------------------------------------- state


@contextlib.contextmanager
def state_lock(root: Path, timeout: float = 60.0, stale_after: float = 600.0) -> Iterator[None]:
    lock = root / "tasks" / ".state.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                if time.time() - lock.stat().st_mtime > stale_after:
                    lock.unlink(missing_ok=True)
                    continue
            except FileNotFoundError:
                continue
            if time.monotonic() > deadline:
                die(f"state lock is busy: {lock} (remove it if no taskctl process is running)")
            time.sleep(0.2)
            continue
        with os.fdopen(fd, "w") as fh:
            fh.write(f"{os.getpid()}\n")
        break
    try:
        yield
    finally:
        lock.unlink(missing_ok=True)


def load_state(root: Path) -> dict[str, Any]:
    path = root / "tasks" / "state.json"
    if not path.exists():
        return {"version": 1, "tasks": {}}
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    data.setdefault("tasks", {})
    return data


def save_state(root: Path, state: dict[str, Any]) -> None:
    path = root / "tasks" / "state.json"
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


@contextlib.contextmanager
def mutate_state(root: Path) -> Iterator[dict[str, Any]]:
    with state_lock(root):
        state = load_state(root)
        yield state
        save_state(root, state)


def tstate(state: dict[str, Any], task_id: str) -> dict[str, Any]:
    entry: dict[str, Any] = state["tasks"].setdefault(task_id, {"status": "todo", "history": []})
    entry.setdefault("history", [])
    return entry


def status_of(state: dict[str, Any], task_id: str) -> str:
    return str(state["tasks"].get(task_id, {}).get("status", "todo"))


def add_event(entry: dict[str, Any], event: str, by: str, detail: str = "") -> None:
    entry["history"].append({"ts": now_iso(), "event": event, "by": by, "detail": detail})


# ---------------------------------------------------------------------- checks


def run_commands(cmds: Sequence[str], cwd: Path, log_path: Path, timeout: int, task_id: str) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env.pop("VIRTUAL_ENV", None)
    env["TASKCTL_TASK"] = task_id
    with log_path.open("w", encoding="utf-8") as log:
        for cmd in cmds:
            log.write(f"\n$ {cmd}\n")
            log.flush()
            try:
                proc = subprocess.run(
                    cmd, shell=True, cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT, timeout=timeout
                )
            except subprocess.TimeoutExpired:
                log.write(f"\n!! TIMEOUT after {timeout}s\n")
                code = -1
            else:
                code = proc.returncode
            if code != 0:
                log.flush()
                tail = log_path.read_text(encoding="utf-8").splitlines()[-LOG_TAIL_LINES:]
                die(f"check failed (exit {code}): {cmd}\nlog: {log_path}\n--- tail ---\n" + "\n".join(tail))


FREEZABLE = {
    "eval": ("configs/eval.yaml", "configs/eval.lock", "evaluation windows and thresholds"),
    "betting": ("configs/betting.yaml", "configs/betting.lock", "betting selection rules"),
    "staking": ("configs/staking.yaml", "configs/staking.lock", "staking limits and stop rules"),
}


def locks_ok(checkout: Path) -> None:
    for cfg_rel, lock_rel, what in FREEZABLE.values():
        lock = checkout / lock_rel
        if not lock.exists():
            continue
        cfg = checkout / cfg_rel
        expected = json.loads(lock.read_text(encoding="utf-8")).get("sha256")
        actual = hashlib.sha256(cfg.read_bytes()).hexdigest() if cfg.exists() else None
        if expected != actual:
            die(f"{cfg_rel} does not match {lock_rel} — {what} are frozen")


def verify_in_clean_checkout(root: Path, board: Board, sha: str, cmds: Sequence[str], label: str, task: Task) -> Path:
    vdir = root / ".claude" / "worktrees" / f"_verify-{task.id}-{label}-{sha[:8]}"
    if vdir.exists():
        run_git("worktree", "remove", "--force", str(vdir), cwd=root, check=False)
        shutil.rmtree(vdir, ignore_errors=True)
    vdir.parent.mkdir(parents=True, exist_ok=True)
    run_git("worktree", "add", "--detach", str(vdir), sha, cwd=root)
    log_path = root / "tasks" / "logs" / f"{task.id}-{label}-{sha[:8]}.log"
    try:
        env_file = root / ".env"
        if env_file.exists():
            shutil.copy2(env_file, vdir / ".env")
        locks_ok(vdir)
        prep: list[str] = []
        if (vdir / "uv.lock").exists():
            prep.append("uv sync --locked")
        elif (vdir / "pyproject.toml").exists():
            prep.append("uv sync")
        run_commands(prep + list(cmds), cwd=vdir, log_path=log_path, timeout=task.timeout, task_id=task.id)
    finally:
        run_git("worktree", "remove", "--force", str(vdir), cwd=root, check=False)
        shutil.rmtree(vdir, ignore_errors=True)
        run_git("worktree", "prune", cwd=root, check=False)
    return log_path


def scope_violations(board: Board, task: Task, base: str, head: str, cwd: Path) -> list[str]:
    patterns = board.allowed_patterns(task)
    return [f for f in changed_files(base, head, cwd) if not path_allowed(f, patterns)]


# --------------------------------------------------------------------- commands


@dataclass
class Ctx:
    cwd: Path
    root: Path
    board: Board


def require_owner(task: Task, agent: str) -> None:
    if task.kind != "code":
        die(f"{task.id} is a '{task.kind}' task; only code tasks are claimed/submitted by agents")
    if agent != task.owner:
        die(f"{task.id} is owned by '{task.owner}', not '{agent}'")


def deps_not_done(ctx: Ctx, state: dict[str, Any], task: Task) -> list[str]:
    return [f"{d}({status_of(state, d)})" for d in task.deps if status_of(state, d) != "done"]


def cmd_claim(ctx: Ctx, args: argparse.Namespace) -> None:
    task = ctx.board.get(args.id)
    require_owner(task, args.agent)
    top = toplevel(ctx.cwd)
    if top == ctx.root:
        die(
            "claim must run inside a task worktree, not in the main checkout.\n"
            f"Fallback: `uv run scripts/taskctl.py worktree {task.id}` and work in the printed path."
        )
    with mutate_state(ctx.root) as state:
        entry = tstate(state, task.id)
        if entry["status"] not in ("todo", "in_progress"):
            die(f"{task.id} is '{entry['status']}', cannot claim")
        missing = deps_not_done(ctx, state, task)
        if missing:
            die(f"{task.id} has unfinished dependencies: {', '.join(missing)}")
        dirty = is_dirty(top)
        branch = f"task/{task.id}"
        if current_branch(top) != branch:
            if dirty:
                die("worktree has uncommitted changes; commit or discard them before claiming:\n" + "\n".join(dirty))
            if branch_exists(branch, top):
                run_git("switch", branch, cwd=top)
            else:
                run_git("switch", "-c", branch, ctx.board.main_branch, cwd=top)
        env_src, env_dst = ctx.root / ".env", top / ".env"
        if env_src.exists() and not env_dst.exists():
            shutil.copy2(env_src, env_dst)  # gitignored; same role as .worktreeinclude
        resumed = entry["status"] == "in_progress"
        entry.update(
            status="in_progress",
            agent=args.agent,
            branch=branch,
            worktree=str(top),
            claimed_at=now_iso(),
        )
        add_event(entry, "resume" if resumed else "claim", args.agent, str(top))
    print(f"OK: {task.id} claimed by {args.agent} on branch {branch} in {top}")
    print(f"Next: `uv run scripts/taskctl.py show {task.id}`")


def cmd_submit(ctx: Ctx, args: argparse.Namespace) -> None:
    task = ctx.board.get(args.id)
    require_owner(task, args.agent)
    state = load_state(ctx.root)
    entry = state["tasks"].get(task.id, {})
    if entry.get("status") != "in_progress":
        die(f"{task.id} is '{entry.get('status', 'todo')}', expected in_progress")
    top = toplevel(ctx.cwd)
    branch = f"task/{task.id}"
    if current_branch(top) != branch:
        die(f"run submit from the worktree on branch {branch} (current: {current_branch(top)})")
    dirty = is_dirty(top)
    if dirty:
        die("uncommitted changes — commit everything that belongs to the task first:\n" + "\n".join(dirty))
    main = ctx.board.main_branch
    ahead = int(run_git("rev-list", "--count", f"{main}..HEAD", cwd=top))
    if ahead == 0:
        die("no commits on the task branch relative to main")
    bad = scope_violations(ctx.board, task, main, "HEAD", top)
    if bad:
        die(
            "files outside the task's allowed paths were changed:\n  "
            + "\n  ".join(bad)
            + "\nRevert them, or `taskctl block` and ask the lead to extend paths."
        )
    locks_ok(top)
    sha = run_git("rev-parse", "HEAD", cwd=top)
    log_path = ctx.root / "tasks" / "logs" / f"{task.id}-submit-{sha[:8]}.log"
    try:
        run_commands(ctx.board.checks_for(task), cwd=top, log_path=log_path, timeout=task.timeout, task_id=task.id)
    except TaskctlError:
        with mutate_state(ctx.root) as st:
            add_event(tstate(st, task.id), "submit_failed", args.agent, sha)
        raise
    with mutate_state(ctx.root) as st:
        e = tstate(st, task.id)
        if e["status"] != "in_progress":
            die(f"{task.id} changed state to '{e['status']}' while checks were running")
        e.update(status="review", submitted_sha=sha, submit_note=args.note or "", worktree=str(top))
        add_event(e, "submit", args.agent, sha)
    print(f"OK: {task.id} submitted at {sha[:12]}; checks passed (log: {log_path}). Status: review")


def cmd_approve(ctx: Ctx, args: argparse.Namespace) -> None:
    if args.agent != REVIEWER:
        die("only the reviewer agent can approve")
    task = ctx.board.get(args.id)
    state = load_state(ctx.root)
    entry = state["tasks"].get(task.id, {})
    if entry.get("status") != "review":
        die(f"{task.id} is '{entry.get('status', 'todo')}', expected review")
    sha = str(entry["submitted_sha"])
    tip = run_git("rev-parse", f"task/{task.id}", cwd=ctx.root)
    if tip != sha:
        die(f"branch task/{task.id} moved after submit ({sha[:12]} -> {tip[:12]}); reject and ask for resubmit")
    bad = scope_violations(ctx.board, task, ctx.board.main_branch, sha, ctx.root)
    if bad:
        die("scope violation: " + ", ".join(bad))
    log_path = verify_in_clean_checkout(ctx.root, ctx.board, sha, ctx.board.checks_for(task), "approve", task)
    with mutate_state(ctx.root) as st:
        e = tstate(st, task.id)
        if e["status"] != "review" or e.get("submitted_sha") != sha:
            die(f"{task.id} changed while verification was running")
        e.update(status="approved", approved_sha=sha, review_note=args.note or "")
        add_event(e, "approve", args.agent, args.note or "")
    print(f"OK: {task.id} approved at {sha[:12]} (clean-checkout log: {log_path}). Lead: merge task/{task.id}")


def cmd_reject(ctx: Ctx, args: argparse.Namespace) -> None:
    if args.agent != REVIEWER:
        die("only the reviewer agent can reject")
    with mutate_state(ctx.root) as state:
        e = tstate(state, args.id)
        if e["status"] != "review":
            die(f"{args.id} is '{e['status']}', expected review")
        e["status"] = "in_progress"
        e.setdefault("review_feedback", []).append({"ts": now_iso(), "reason": args.reason})
        add_event(e, "reject", args.agent, args.reason)
    print(f"OK: {args.id} rejected -> in_progress")


def cmd_done(ctx: Ctx, args: argparse.Namespace) -> None:
    task = ctx.board.get(args.id)
    if task.kind != "code":
        die(f"{task.id} is a '{task.kind}' task; use `gate` or `human-done` (human only)")
    state = load_state(ctx.root)
    entry = state["tasks"].get(task.id, {})
    if entry.get("status") != "approved":
        die(f"{task.id} is '{entry.get('status', 'todo')}', expected approved")
    sha = str(entry["approved_sha"])
    main = ctx.board.main_branch
    if not git_ok("merge-base", "--is-ancestor", sha, main, cwd=ctx.root):
        die(f"approved commit {sha[:12]} is not in {main}. Run: git merge --no-ff task/{task.id}")
    main_sha = run_git("rev-parse", main, cwd=ctx.root)
    log_path = verify_in_clean_checkout(ctx.root, ctx.board, main_sha, ctx.board.main_checks_for(task), "done", task)
    with mutate_state(ctx.root) as st:
        e = tstate(st, task.id)
        e.update(status="done", merged_main_sha=main_sha, done_at=now_iso())
        add_event(e, "done", "lead", main_sha)
    print(f"OK: {task.id} done (main {main_sha[:12]}, log: {log_path}).")
    print("Next: commit tasks/state.json on main; remove the task worktree (`git worktree list`).")


def cmd_block(ctx: Ctx, args: argparse.Namespace) -> None:
    ctx.board.get(args.id)
    with mutate_state(ctx.root) as state:
        e = tstate(state, args.id)
        if e["status"] in ("done", "blocked"):
            die(f"{args.id} is '{e['status']}'")
        e["blocked_from"] = e["status"]
        e["status"] = "blocked"
        e["blocked_reason"] = args.reason
        add_event(e, "block", args.agent or "lead", args.reason)
    print(f"OK: {args.id} blocked: {args.reason}")


def cmd_unblock(ctx: Ctx, args: argparse.Namespace) -> None:
    with mutate_state(ctx.root) as state:
        e = tstate(state, args.id)
        if e["status"] != "blocked":
            die(f"{args.id} is '{e['status']}', not blocked")
        e["status"] = e.pop("blocked_from", "todo")
        add_event(e, "unblock", "lead", args.note or "")
    print(f"OK: {args.id} unblocked -> {e['status']}")


def cmd_reopen(ctx: Ctx, args: argparse.Namespace) -> None:
    with mutate_state(ctx.root) as state:
        e = tstate(state, args.id)
        if e["status"] not in ("review", "approved"):
            die(
                f"{args.id} is '{e['status']}'; only review/approved can be reopened "
                "(create a follow-up task otherwise)"
            )
        e["status"] = "in_progress"
        e.setdefault("review_feedback", []).append({"ts": now_iso(), "reason": f"[lead] {args.reason}"})
        add_event(e, "reopen", "lead", args.reason)
    print(f"OK: {args.id} reopened -> in_progress")


def cmd_gate(ctx: Ctx, args: argparse.Namespace) -> None:
    task = ctx.board.get(args.id)
    if task.kind != "gate":
        die(f"{task.id} is not a gate")
    state = load_state(ctx.root)
    missing = deps_not_done(ctx, state, task)
    if missing:
        die(f"gate {task.id} dependencies not done: {', '.join(missing)}")
    if task.report and not git_ok("cat-file", "-e", f"{ctx.board.main_branch}:{task.report}", cwd=ctx.root):
        die(f"gate report {task.report} is not committed on {ctx.board.main_branch}")
    with mutate_state(ctx.root) as st:
        e = tstate(st, task.id)
        if args.decision == "pass":
            e["status"] = "done"
        else:
            e["status"] = "blocked"
            e["blocked_reason"] = f"gate failed: {args.note}"
        e["decision"] = {"result": args.decision, "note": args.note or "", "ts": now_iso()}
        add_event(e, f"gate_{args.decision}", HUMAN, args.note or "")
    print(f"OK: gate {task.id} -> {args.decision}")


def cmd_human_done(ctx: Ctx, args: argparse.Namespace) -> None:
    task = ctx.board.get(args.id)
    if task.kind != "human":
        die(f"{task.id} is not a human task")
    with mutate_state(ctx.root) as state:
        missing = deps_not_done(ctx, state, task)
        if missing:
            die(f"{task.id} dependencies not done: {', '.join(missing)}")
        e = tstate(state, task.id)
        e["status"] = "done"
        add_event(e, "human_done", HUMAN, args.note or "")
    print(f"OK: {task.id} done")


def freeze(ctx: Ctx, target: str) -> None:
    cfg_rel, lock_rel, _ = FREEZABLE[target]
    cfg = ctx.root / cfg_rel
    if not cfg.exists():
        die(f"{cfg_rel} not found in the main checkout")
    if not git_ok("ls-files", "--error-unmatch", cfg_rel, cwd=ctx.root):
        die(f"{cfg_rel} is not committed; commit it before freezing")
    if not git_ok("diff", "--quiet", ctx.board.main_branch, "--", cfg_rel, cwd=ctx.root):
        die(f"{cfg_rel} has uncommitted changes; commit it before freezing")
    lock = ctx.root / lock_rel
    previous = json.loads(lock.read_text(encoding="utf-8")) if lock.exists() else None
    record: dict[str, Any] = {"sha256": hashlib.sha256(cfg.read_bytes()).hexdigest(), "frozen_at": now_iso()}
    if previous and previous.get("sha256") == record["sha256"]:
        print(f"OK: {lock_rel} already matches {cfg_rel}; nothing to do")
        return
    if previous:
        history = list(previous.get("history", []))
        history.append({"sha256": previous.get("sha256"), "frozen_at": previous.get("frozen_at")})
        record["history"] = history
    lock.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    note = " (new freeze period: bets made under the previous config no longer count toward the gate)" if previous else ""
    print(f"OK: wrote {lock_rel}{note} — commit it: git add {lock_rel} && git commit -m '{target}: freeze'")


def cmd_freeze(ctx: Ctx, args: argparse.Namespace) -> None:
    freeze(ctx, args.target)


def cmd_freeze_eval(ctx: Ctx, args: argparse.Namespace) -> None:
    freeze(ctx, "eval")


def cmd_worktree(ctx: Ctx, args: argparse.Namespace) -> None:
    task = ctx.board.get(args.id)
    path = ctx.root / ".claude" / "worktrees" / f"task-{task.id}"
    branch = f"task/{task.id}"
    if path.exists():
        print(path)
        return
    if branch_exists(branch, ctx.root):
        run_git("worktree", "add", str(path), branch, cwd=ctx.root)
    else:
        run_git("worktree", "add", "-b", branch, str(path), ctx.board.main_branch, cwd=ctx.root)
    env_file = ctx.root / ".env"
    if env_file.exists():
        shutil.copy2(env_file, path / ".env")
    print(path)


def _ready(ctx: Ctx, state: dict[str, Any]) -> list[Task]:
    return [
        t for t in ctx.board.tasks.values() if status_of(state, t.id) == "todo" and not deps_not_done(ctx, state, t)
    ]


def cmd_ready(ctx: Ctx, args: argparse.Namespace) -> None:
    state = load_state(ctx.root)
    ready = _ready(ctx, state)
    code = [t for t in ready if t.kind == "code"]
    conflicts = []
    for i, a in enumerate(code):
        for b in code[i + 1 :]:
            hits = patterns_overlap(a.paths, b.paths)
            if hits:
                conflicts.append({"a": a.id, "b": b.id, "paths": [f"{x} ~ {y}" for x, y in hits[:3]]})
    active = {
        t.id: status_of(state, t.id)
        for t in ctx.board.tasks.values()
        if status_of(state, t.id) in ("in_progress", "review", "approved", "blocked")
    }
    result: dict[str, Any] = {
        "ready_code": [{"id": t.id, "owner": t.owner, "stage": t.stage, "title": t.title} for t in code],
        "ready_human": [{"id": t.id, "title": t.title} for t in ready if t.kind == "human"],
        "ready_gates": [{"id": t.id, "title": t.title, "report": t.report} for t in ready if t.kind == "gate"],
        "path_conflicts": conflicts,
        "active": active,
    }
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return
    for key, rows in result.items():
        print(f"== {key}")
        if isinstance(rows, dict):
            for k, v in rows.items():
                print(f"  {k}: {v}")
        else:
            for row in rows:
                print("  " + "  ".join(f"{k}={v}" for k, v in row.items()))


def cmd_status(ctx: Ctx, args: argparse.Namespace) -> None:
    state = load_state(ctx.root)
    counts: dict[str, int] = {}
    rows = []
    for t in ctx.board.tasks.values():
        if args.stage is not None and t.stage != args.stage:
            continue
        st = status_of(state, t.id)
        counts[st] = counts.get(st, 0) + 1
        rows.append({"id": t.id, "stage": t.stage, "kind": t.kind, "owner": t.owner, "status": st, "title": t.title})
    if args.json:
        print(json.dumps({"counts": counts, "tasks": rows}, indent=2, ensure_ascii=False))
        return
    for r in rows:
        print(f"{r['id']:<5} s{r['stage']} {r['kind']:<5} {r['owner']:<18} {r['status']:<11} {r['title']}")
    print("totals: " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())))


def cmd_show(ctx: Ctx, args: argparse.Namespace) -> None:
    task = ctx.board.get(args.id)
    state = load_state(ctx.root)
    entry = state["tasks"].get(task.id, {"status": "todo"})
    card = dict(task.raw)
    card["deps"] = {d: status_of(state, d) for d in task.deps}
    card["allowed_paths"] = ctx.board.allowed_patterns(task)
    card["checks_on_submit"] = ctx.board.checks_for(task) if task.kind == "code" else []
    card["state"] = {k: v for k, v in entry.items() if k != "history"}
    if args.history:
        card["history"] = entry.get("history", [])
    if args.json:
        print(json.dumps(card, indent=2, ensure_ascii=False))
    else:
        print(yaml.safe_dump(card, sort_keys=False, allow_unicode=True, width=110))


def cmd_validate(ctx: Ctx, args: argparse.Namespace) -> None:
    board = ctx.board
    errors: list[str] = []
    agents = known_agents(ctx.root)
    for t in board.tasks.values():
        if t.kind not in KINDS:
            errors.append(f"{t.id}: unknown kind {t.kind}")
        if not t.title:
            errors.append(f"{t.id}: empty title")
        for d in t.deps:
            if d not in board.tasks:
                errors.append(f"{t.id}: unknown dependency {d}")
        if t.kind == "code":
            if t.owner not in agents:
                errors.append(f"{t.id}: owner '{t.owner}' has no .claude/agents/{t.owner}.md")
            if t.owner == REVIEWER:
                errors.append(f"{t.id}: reviewer cannot own code tasks")
            if not t.paths:
                errors.append(f"{t.id}: code task without paths")
            if not t.test:
                errors.append(f"{t.id}: code task without test command")
            if not t.raw.get("acceptance"):
                errors.append(f"{t.id}: code task without acceptance criteria")
        else:
            if t.owner != HUMAN:
                errors.append(f"{t.id}: {t.kind} tasks must be owned by '{HUMAN}'")
        if t.kind == "gate" and not t.report:
            errors.append(f"{t.id}: gate without report path")
        for dep in t.deps:
            dep_task = board.tasks.get(dep)
            if dep_task and dep_task.stage > t.stage:
                errors.append(f"{t.id} (stage {t.stage}) depends on later-stage {dep} (stage {dep_task.stage})")
    # cycle detection
    color: dict[str, int] = {}

    def visit(node: str, trail: list[str]) -> None:
        color[node] = 1
        for dep in board.tasks[node].deps:
            if dep not in board.tasks:
                continue
            if color.get(dep) == 1:
                errors.append("dependency cycle: " + " -> ".join([*trail, node, dep]))
            elif color.get(dep) is None:
                visit(dep, [*trail, node])
        color[node] = 2

    for tid in board.tasks:
        if color.get(tid) is None:
            visit(tid, [])
    state = load_state(ctx.root)
    for tid, entry in state["tasks"].items():
        if tid not in board.tasks:
            errors.append(f"state.json references unknown task {tid}")
        if entry.get("status") not in STATUSES:
            errors.append(f"state.json: {tid} has invalid status {entry.get('status')}")
    if errors:
        die("board validation failed:\n  " + "\n  ".join(errors))
    print(f"OK: {len(board.tasks)} tasks, {len(agents)} agents, no cycles")


# ------------------------------------------------------------------------- main


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="taskctl", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("validate", help="validate board.yaml and state.json")
    s.set_defaults(fn=cmd_validate)

    s = sub.add_parser("status", help="table of all tasks")
    s.add_argument("--stage", type=int)
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_status)

    s = sub.add_parser("ready", help="tasks whose dependencies are done")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_ready)

    s = sub.add_parser("show", help="print a task card with its state")
    s.add_argument("id")
    s.add_argument("--json", action="store_true")
    s.add_argument("--history", action="store_true")
    s.set_defaults(fn=cmd_show)

    s = sub.add_parser("claim", help="[implementer] start/resume a task in the current worktree")
    s.add_argument("id")
    s.add_argument("--agent", required=True)
    s.set_defaults(fn=cmd_claim)

    s = sub.add_parser("submit", help="[implementer] run checks and send to review")
    s.add_argument("id")
    s.add_argument("--agent", required=True)
    s.add_argument("--note", default="")
    s.set_defaults(fn=cmd_submit)

    s = sub.add_parser("approve", help="[reviewer] verify in a clean checkout and approve")
    s.add_argument("id")
    s.add_argument("--agent", required=True)
    s.add_argument("--note", default="")
    s.set_defaults(fn=cmd_approve)

    s = sub.add_parser("reject", help="[reviewer] send back to the implementer")
    s.add_argument("id")
    s.add_argument("--agent", required=True)
    s.add_argument("--reason", required=True)
    s.set_defaults(fn=cmd_reject)

    s = sub.add_parser("done", help="[lead] mark an approved+merged task done (re-runs main checks)")
    s.add_argument("id")
    s.set_defaults(fn=cmd_done)

    s = sub.add_parser("block", help="block a task with a reason")
    s.add_argument("id")
    s.add_argument("--reason", required=True)
    s.add_argument("--agent", default="")
    s.set_defaults(fn=cmd_block)

    s = sub.add_parser("unblock", help="[lead] return a blocked task to its previous status")
    s.add_argument("id")
    s.add_argument("--note", default="")
    s.set_defaults(fn=cmd_unblock)

    s = sub.add_parser("reopen", help="[lead] send a review/approved task back to in_progress")
    s.add_argument("id")
    s.add_argument("--reason", required=True)
    s.set_defaults(fn=cmd_reopen)

    s = sub.add_parser("gate", help="[human] record a gate decision")
    s.add_argument("id")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--pass", dest="decision", action="store_const", const="pass")
    g.add_argument("--fail", dest="decision", action="store_const", const="fail")
    s.add_argument("--note", default="")
    s.set_defaults(fn=cmd_gate)

    s = sub.add_parser("human-done", help="[human] mark a human task done")
    s.add_argument("id")
    s.add_argument("--note", default="")
    s.set_defaults(fn=cmd_human_done)

    s = sub.add_parser("freeze", help="[human] freeze configs/<target>.yaml into configs/<target>.lock")
    s.add_argument("target", choices=sorted(FREEZABLE))
    s.set_defaults(fn=cmd_freeze)

    s = sub.add_parser("freeze-eval", help="[human] alias for `freeze eval`")
    s.set_defaults(fn=cmd_freeze_eval)

    s = sub.add_parser("worktree", help="fallback: create .claude/worktrees/task-<ID> on branch task/<ID>")
    s.add_argument("id")
    s.set_defaults(fn=cmd_worktree)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        cwd = Path.cwd().resolve()
        root = find_main_root(cwd)
        ctx = Ctx(cwd=cwd, root=root, board=load_board(root))
        args.fn(ctx, args)
    except TaskctlError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
