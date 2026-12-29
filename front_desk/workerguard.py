"""Is this process a kanban worker, or started by one?

The kanban dispatcher strips HERMES_KANBAN_TASK / RUN_ID / CLAIM_LOCK from a worker's terminal
children, so a `hermes` session started from a worker's terminal looks like a fresh orchestrator
session by TASK alone. Two checks, either one means "worker", and any doubt means "worker":
  1. any HERMES_KANBAN_* variable in this process's environment;
  2. any ancestor pid of this process is the pid of a running kanban worker (tasks.worker_pid,
     task_runs.worker_pid, or the pid bound in the run's worker_bound event).
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
from pathlib import Path
from typing import Callable, Iterable, Optional

ENV_PREFIX = "HERMES_KANBAN_"


def kanban_env(environ: Optional[dict] = None) -> list[str]:
    env = os.environ if environ is None else environ
    return sorted(k for k in env if k.startswith(ENV_PREFIX) and str(env.get(k) or "").strip())


def _ppid(pid: int) -> Optional[int]:
    out = subprocess.run(["/bin/ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, text=True,
                         timeout=5)
    s = (out.stdout or "").strip()
    return int(s) if s.isdigit() else None


def ancestors(pid: Optional[int] = None, ppid_fn: Callable[[int], Optional[int]] = _ppid,
              limit: int = 64) -> list[int]:
    """This pid and its parents up to (not incl.) pid 1. Raises on a lookup failure."""
    cur = os.getpid() if pid is None else pid
    out: list[int] = []
    while cur and cur > 1 and len(out) < limit:
        if cur in out:
            break
        out.append(cur)
        cur = ppid_fn(cur)
    return out


def worker_pids(kanban_db: Path) -> set[int]:
    """Pids of every live kanban worker (running runs). Raises on DB trouble."""
    con = sqlite3.connect(f"file:{kanban_db}?mode=ro", uri=True, timeout=5)
    try:
        pids: set[int] = set()
        for (p,) in con.execute("SELECT worker_pid FROM tasks WHERE status='running' AND worker_pid IS NOT NULL"):
            pids.add(int(p))
        runs = con.execute("SELECT id, worker_pid FROM task_runs WHERE status='running'").fetchall()
        for rid, p in runs:
            if p:
                pids.add(int(p))
            for (payload,) in con.execute(
                    "SELECT payload FROM task_events WHERE run_id=? AND kind='worker_bound'", (rid,)):
                try:
                    bp = (json.loads(payload or "{}") or {}).get("pid")
                    if bp:
                        pids.add(int(bp))
                except (ValueError, TypeError):
                    continue
        return pids
    finally:
        con.close()


def is_worker(kanban_db: Optional[Path], environ: Optional[dict] = None,
              chain: Optional[Iterable[int]] = None) -> str:
    """Empty string when this process is clearly not a kanban worker; otherwise the reason."""
    names = kanban_env(environ)
    if names:
        return "kanban environment present (" + ", ".join(names) + ")"
    if kanban_db is None:
        return ""  # no board on this machine: nothing can be a worker
    try:
        if not Path(kanban_db).exists():
            return ""
        live = worker_pids(Path(kanban_db))
        anc = list(chain) if chain is not None else ancestors()
    except Exception as e:  # fail closed
        return f"worker check failed ({type(e).__name__})"
    hit = [p for p in anc if p in live]
    if hit:
        return f"started by kanban worker pid {hit[0]}"
    return ""
