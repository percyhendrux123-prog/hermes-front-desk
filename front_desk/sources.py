"""Read-only intake from the shared Kanban board and the cron job list.

Both are polled from the orchestrator's own process, so an escalation from ANY lane (any
profile's worker, a responder that opened a card, a scheduled job) reaches the desk even when
that lane never loads this plugin. Read-only: the desk never writes to either file.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Optional

from .policy import Event, classify, match_person

KANBAN_KINDS = ("blocked", "completed", "review_requested", "crashed", "gave_up", "timed_out",
                "block_loop_detected")
CRON_OK = {None, "ok", "cancelled", "skipped", "silent"}
DESK_AUTHOR = "front-desk"   # cards the desk itself made (watch cards) are never its own intake
WAITING_ON_BOSS = (None, "", "needs_input", "capability")
_ACTOR: dict = {}


def _boss_actor(names: tuple):
    """Matches a block reason that names the boss as the one who has to act. A name counts at the
    start of the reason or of any sentence in it ("Staged. Morgan: (1) ...")."""
    rx = _ACTOR.get(names)
    if rx is None:
        n = "(?:" + "|".join(re.escape(x) for x in names) + ")"
        rx = _ACTOR[names] = re.compile(
            rf"\bNEED\s+{n}:|(?:^|[.!?]\s)\s*{n}\s*[:,(]|\bwait(s|ing)? on {n}\b|"
            rf"\b{n}(\s+must|\s+to\s+\w+|'s (click|yes|answer|go))", re.IGNORECASE)
    return rx


# a worker parked on its approval ask blocks with reason "ASK-xxxxxxxx: ...". The ask is already
# a desk item for the orchestrator, so the block is logged, never a second ping.
ASK_PARK = re.compile(r"^ASK-[0-9a-f]{8}\b")


def waits_on_boss(kind: Any, reason: Any, names: tuple = ()) -> bool:
    """With ``boss_names`` set, only a needs_input/capability block whose reason names the boss counts.
    With none set, every card blocked on a person counts, except one parked on an approval ask."""
    if not names:
        return kind in WAITING_ON_BOSS and not ASK_PARK.match(str(reason or ""))
    return kind in ("needs_input", "capability") and bool(_boss_actor(tuple(names)).search(str(reason or "")))


def _has_col(con, table: str, col: str) -> bool:
    try:
        return any(r[1] == col for r in con.execute(f"PRAGMA table_info({table})"))
    except sqlite3.Error:
        return False


def _short(text: Any, n: int = 280) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def poll_kanban(db_path: Path, cursor: Optional[int], settings: dict) -> tuple[list[Event], Optional[int]]:
    """New board events after ``cursor`` (a task_events id). First call (cursor None) only takes
    the current high-water mark, so installing the desk never replays the board's history."""
    if not Path(db_path).exists():
        return [], cursor
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
    try:
        if cursor is None:
            top = con.execute("SELECT COALESCE(MAX(id), 0) FROM task_events").fetchone()[0]
            return [], int(top)
        marks = ",".join("?" for _ in KANBAN_KINDS)
        by = "COALESCE(t.created_by, '')" if _has_col(con, "tasks", "created_by") else "''"
        body = "COALESCE(t.body, '')" if _has_col(con, "tasks", "body") else "''"
        rows = con.execute(
            f"""SELECT e.id, e.task_id, e.run_id, e.kind, e.payload, t.title, t.assignee, {body}
                FROM task_events e LEFT JOIN tasks t ON t.id = e.task_id
                WHERE e.id > ? AND e.kind IN ({marks}) AND {by} != ?
                ORDER BY e.id LIMIT 500""",
            (cursor, *KANBAN_KINDS, DESK_AUTHOR),
        ).fetchall()
        top = con.execute("SELECT COALESCE(MAX(id), ?) FROM task_events", (cursor,)).fetchone()[0]
    finally:
        con.close()
    out: list[Event] = []
    for eid, task_id, _run, kind, payload, title, assignee, tbody in rows:
        try:
            p = json.loads(payload or "{}")
        except ValueError:
            p = {}
        ev = _kanban_event(eid, task_id, kind, p, title or task_id, assignee or "", settings)
        if ev is not None:
            ev.match_text = str(tbody or "")[:4000]  # matching only (reply_to_ask dedupe), never stored
            out.append(ev)
    return out, int(top)


def card_statuses(db_path: Optional[Path], task_ids: list) -> dict:
    """live board status per card id, read-only. A card missing from the board is left out;
    an unreadable board returns {} (callers then act as before: fail open, never silently drop)."""
    ids = [t for t in dict.fromkeys(task_ids) if t]
    if db_path is None or not ids or not Path(db_path).exists():
        return {}
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
        try:
            marks = ",".join("?" for _ in ids)
            return {r[0]: r[1] for r in con.execute(f"SELECT id, status FROM tasks WHERE id IN ({marks})", ids)}
        finally:
            con.close()
    except sqlite3.Error:
        return {}


def _kanban_event(eid, task_id, kind, p, title, assignee, settings) -> Optional[Event]:
    if kind == "blocked":
        bkind = p.get("kind")
        if bkind == "dependency":
            return None  # waiting on another card resolves itself
        base = "card_failed" if bkind == "transient" else "card_needs_input"
        reason = p.get("reason") if p.get("reason") != "initial_status" else ""
        detail = _short(reason)
        verb = "is waiting on a decision" if base == "card_needs_input" else "hit a flaky failure"
    elif kind in ("completed", "review_requested"):
        base, detail = "card_done", _short(p.get("summary"))
        verb = "is done" if kind == "completed" else "is ready for review"
    else:
        if kind == "crashed" and p.get("retry_status") == "ready":
            return None  # the dispatcher retries it; gave_up fires if retries run out
        base, detail = "card_failed", _short(p.get("error") or p.get("worker_output") or "")
        verb = {"crashed": "crashed", "gave_up": "gave up after retries", "timed_out": "timed out",
                "block_loop_detected": "keeps getting re-blocked"}[kind]
    text = f"{title} {detail}"
    ev = Event(
        key=f"kanban:{eid}",
        category=classify(base, text, settings),
        title=f"Card {task_id} ({assignee or 'unassigned'}) {verb}: {_short(title, 300)}",
        detail=detail, source="kanban", ref=task_id, person=match_person(text, settings),
    )
    if kind == "blocked" and ASK_PARK.match(detail):
        ev.category, ev.level = "card_needs_input", "log"  # parked on an approval ask; the ask itself is the desk item
    return ev


def poll_cron(jobs_path: Path, seen: Optional[dict], settings: dict) -> tuple[list[Event], dict]:
    """Jobs whose newest run failed. ``seen`` maps job id -> last_run_at already handled. First call
    (seen None) records the current state without alerting."""
    if not Path(jobs_path).exists():
        return [], seen or {}
    try:
        data = json.loads(Path(jobs_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [], seen or {}
    jobs = data.get("jobs", []) if isinstance(data, dict) else data
    first = seen is None
    seen = dict(seen or {})
    out: list[Event] = []
    for j in jobs if isinstance(jobs, list) else []:
        if not isinstance(j, dict) or not j.get("id"):
            continue
        jid, run = str(j["id"]), str(j.get("last_run_at") or "")
        if seen.get(jid) == run:
            continue
        seen[jid] = run
        if first or not run or j.get("last_status") in CRON_OK:
            continue
        name = j.get("name") or jid
        streak = j.get("failure_streak") or 1
        detail = _short(j.get("last_error") or j.get("last_delivery_error") or j.get("last_status"), 200)
        out.append(Event(
            key=f"cron:{jid}:{run}", category="cron_error",
            title=f"Scheduled job '{_short(name, 80)}' failed ({j.get('last_status')}, streak {streak})",
            detail=detail, source="cron", ref=jid, person=match_person(f"{name} {detail}", settings),
        ))
    return out, seen


def blocked_split(db_path: Path, names: tuple = ()) -> tuple[list[dict], int]:
    """(cards waiting on the boss, count of every other blocked card). Read-only.

    Waiting is decided by waits_on_boss. Everything else blocked (timed holds created blocked,
    dependencies, flaky failures and, with ``names``, waits on other people or agents) is Parked:
    counted, not listed."""
    if db_path is None or not Path(db_path).exists():
        return [], 0
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
    try:
        by = "COALESCE(t.created_by, '')" if _has_col(con, "tasks", "created_by") else "''"
        made = "t.created_at" if _has_col(con, "tasks", "created_at") else "0"
        rows = con.execute(
            f"""SELECT t.id, t.title, e.id, COALESCE(e.created_at, {made}), e.payload
               FROM tasks t LEFT JOIN task_events e ON e.id = (
                   SELECT MAX(id) FROM task_events WHERE task_id = t.id AND kind = 'blocked')
               WHERE t.status = 'blocked' AND {by} != ?
               ORDER BY 4""",
            (DESK_AUTHOR,),
        ).fetchall()
    except sqlite3.Error:
        return [], 0
    finally:
        con.close()
    from .watches import card_code
    out, parked = [], 0
    for task_id, title, eid, created, payload in rows:
        try:
            p = json.loads(payload or "{}") or {}
        except ValueError:
            p = {}
        if eid is None or not waits_on_boss(p.get("kind"), p.get("reason"), names):
            parked += 1
            continue
        out.append({"task_id": task_id, "code": card_code(task_id, title or ""), "title": title or task_id,
                    "since": float(created or 0), "block_event_id": int(eid)})
    return out, parked


def blocked_on_boss(db_path: Path, names: tuple = ()) -> list[dict]:
    """Cards blocked on the boss right now (see blocked_split), with when they were blocked."""
    return blocked_split(db_path, names)[0]


MAX_DROP = 64 * 1024


def set_aside(path: Path) -> None:
    try:
        path.rename(path.with_suffix(".bad"))
    except OSError:
        pass


def poll_drops(drop_dir: Optional[Path]) -> list[tuple[Path, Event]]:
    """Escalations a script dropped as JSON files (a reply to a question we asked arrived).

    A file is the hand-off between a process that can read the message store and the desk, which
    may run in a process that can't. Each file is one event; the caller deletes it once ingested.
    A file that isn't valid is moved aside as ``*.bad`` so it never blocks the rest."""
    if drop_dir is None or not Path(drop_dir).is_dir():
        return []
    out: list[tuple[Path, Event]] = []
    for p in sorted(Path(drop_dir).glob("*.json"))[:200]:
        try:
            fd = os.open(str(p), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as f:
                raw = f.read(MAX_DROP + 1)
            if len(raw) > MAX_DROP:
                raise ValueError("too large")
            d = json.loads(raw.decode("utf-8"))
            at = d.get("at")
            at = float(at) if isinstance(at, (int, float)) and not isinstance(at, bool) and 0 <= at < 1e11 else 0.0
            rows = d.get("rows")
            rows = tuple(int(r) for r in rows[:50] if str(r).isascii() and str(r).isdigit() and len(str(r)) < 19) if isinstance(rows, list) else ()
            out.append((p, Event(key=str(d["key"])[:300], category=str(d.get("category") or "reply_to_ask")[:60],
                                 title=_short(str(d["title"]), 300), detail=_short(str(d.get("detail") or ""), 900),
                                 source=str(d.get("source") or "drop")[:60], ref=str(d.get("ref") or "")[:120],
                                 person=str(d.get("person") or "")[:120], origin=str(d.get("origin") or "")[:300], rows=rows, since=at)))
        except Exception:  # anything odd in one file sets that file aside, and the rest go on
            set_aside(p)
    return out