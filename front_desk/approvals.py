"""one approval-ask path and one verdict ledger.

A sub-agent asks (``front_desk_escalate`` kind ``approval_ask``); the orchestrator decides with
``front_desk_verdict``: approve, refuse or forward. Forwarded asks are the boss's list (his own
numbered list) and close only with his own answer, one line he sends himself, in a second row.

The ledger is one append-only JSON-lines file, owner-only (0600), shared by every profile so an ask
from any lane reaches the orchestrator's desk. No secrets and no message bodies: a preview is kept
only as a sha256. Pure functions plus one file writer; no Hermes imports.
"""
from __future__ import annotations

import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets
import stat
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Optional



def default_ledger(home: Optional[Path] = None) -> Path:
    """One ledger for every profile: an existing ``<hermes root>/<folder>/approvals.jsonl``, else a new one."""
    home = home or Path("~/.hermes").expanduser()
    found = sorted(home.glob("*/approvals.jsonl"))
    return found[0] if found else home / "approvals" / "approvals.jsonl"


LEDGER = default_ledger()
KEY_NAME = "approvals.key"        # signing key next to the ledger; verdict rows are HMAC-signed
CLASSES = ("send", "spend", "spin", "scrub", "rules")
VERDICTS = ("approve", "refuse", "forward")
OWNER_ITEMS = range(1, 100)      # the owner's own numbered list of things only he decides
ALWAYS_FORWARD = {"rules"}       # 2b: the orchestrator decides no rule change alone
ASK_ID = re.compile(r"^ASK-[0-9a-f]{8}$")
SELF_ASK_S = 24 * 3600           # an ask the orchestrator's own worker filed can be approved for a day
VERDICT_SLA_S = 15 * 60          # a verdict within 15 minutes
CLIP = 200
LOCK_S = 5.0                     # a stuck writer never hangs the desk
MAX_LEDGER = 64 * 1024 * 1024
MAX_PREVIEW = 4000               # the approver has to be able to read all of it
MAX_NAMED = 10                   # files one command may name
_FILE = re.compile(r"""(?:\$\(cat\s+|(?:--file|--upload|--attachment|--attach|--body-file|-f|-a)[ =]|(?<=[\s=])@)["']?(/[A-Za-z0-9_./-]{1,1024})""")


OWNER_SHOWN = 3000               # what fits in one phone message; he is never asked about more than he can read


def answer_lines(ask_id: str) -> str:
    """What the owner sends, by itself, to decide a forwarded ask."""
    return f"yes {ask_id}\nno {ask_id}"


class AskError(ValueError):
    pass


def new_ask_id() -> str:
    return "ASK-" + secrets.token_hex(4)


def _clip(v: Any, n: int = CLIP) -> str:
    s = " ".join(str(v or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _iso(t: float, tz=None) -> str:
    return datetime.fromtimestamp(t, tz or datetime.now().astimezone().tzinfo).isoformat(timespec="seconds")


def _evidence(ev: Any) -> list[str]:
    if ev is None:
        return []
    items = ev if isinstance(ev, (list, tuple)) else [ev]
    return [_clip(x, 160) for x in items if str(x or "").strip()][:10]


def append(row: dict, path: Path = LEDGER) -> dict:
    """Append one row. O_APPEND under an exclusive lock; the file is created 0600 and kept 0600."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    row = dict(row)
    preview = row.pop("preview", None)
    if row.get("row") == "ask" and preview:
        write_preview(path, row["ask_id"], preview)
    line = json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n"
    fd = os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.fchmod(fd, 0o600)
        stop = time.monotonic() + LOCK_S
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > stop:
                    raise AskError("the approvals ledger is busy; nothing was recorded") from None
                time.sleep(0.05)
        try:
            os.write(fd, line.encode("utf-8"))
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)
    return row


def _preview_path(ledger: Path, ask_id: str) -> Path:
    if not ASK_ID.match(str(ask_id)):
        raise AskError("ask_id looks like ASK-1a2b3c4d")
    return Path(ledger).parent / "asks" / f"{ask_id}.txt"


def write_preview(ledger: Path, ask_id: str, text: str) -> None:
    """What the approver will read, beside the ledger, 0600, until the ask is decided."""
    path = _preview_path(ledger, ask_id)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)


def drop_preview(ledger: Path, ask_id: str) -> None:
    try:
        _preview_path(ledger, ask_id).unlink()
    except (OSError, AskError):
        pass


def read_regular(path: Any, limit: int) -> bytes:
    """Up to ``limit`` bytes of an ordinary file. A pipe or a device could hold the reader for ever."""
    fd = os.open(str(path), os.O_RDONLY | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise OSError("not an ordinary file")
        return f.read(limit)


def visible(text: str) -> str:
    """The text with every control, direction or invisible character spelled out, so nothing in it can hide."""
    return "".join(c if c.isprintable() or c in "\n\t\u200d" else f"\\u{ord(c):04x}" for c in text)


def shown(ledger: Path, ask: dict) -> dict:
    """What an ask really covers: {"text": for the approver to read, "command_sha256", "files", "problem"}.

    The files a command reads its words from are shown and hashed too. Gatekeeper lets a send through only
    when the command and those files are, byte for byte, the ones read here."""
    out = {"text": "", "command_sha256": "", "files": {}, "problem": ""}
    try:
        raw = read_regular(_preview_path(ledger, str(ask.get("ask_id"))), 4 * MAX_PREVIEW + 1)
        command = raw.decode("utf-8")
    except (OSError, ValueError):
        out["problem"] = "the ask came without the exact command, so there is nothing to read"
        return out
    if hashlib.sha256(raw).hexdigest() != ask.get("preview_sha256"):
        out["problem"] = "the command changed after the ask was filed"
        return out
    if len(command) > MAX_PREVIEW:
        out["problem"] = f"the command is over {MAX_PREVIEW} characters; put the message in a file"
    parts = [visible(command)]
    names = list(dict.fromkeys(_FILE.findall(command)))
    if len(names) > MAX_NAMED:
        out["problem"] = f"it names more than {MAX_NAMED} files"
    for name in names[:MAX_NAMED]:
        try:
            data = read_regular(name, 4 * 1024 * 1024 + 1)
        except OSError:
            out["problem"] = f"it reads {name}, which can't be opened"
            continue
        out["files"][name] = hashlib.sha256(data).hexdigest()
        try:
            body = data.decode("utf-8")
            readable = "\0" not in body
        except ValueError:
            body, readable = "", False
        if readable and len(body) > MAX_PREVIEW:
            out["problem"] = f"{name} is over {MAX_PREVIEW} characters"
        parts.append(f"--- {name}:\n" + (visible(body[:MAX_PREVIEW]) if readable else f"(not text, {len(data)} bytes; open it before you decide)"))
    out["text"] = "\n".join(parts)
    out["command_sha256"] = hashlib.sha256(command.strip().encode("utf-8")).hexdigest()
    return out


def key_path(ledger: Path = LEDGER) -> Path:
    return Path(ledger).parent / KEY_NAME


def load_key(ledger: Path = LEDGER, create: bool = False) -> Optional[bytes]:
    """The ledger signing key; created 0600 on first use when ``create``. Gatekeeper verifies with it,
    so a row written by anything but this module approves nothing."""
    p = key_path(ledger)
    if not p.exists() and create:
        p.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            fd = None
        if fd is not None:
            try:
                os.write(fd, secrets.token_hex(32).encode("ascii"))
            finally:
                os.close(fd)
    try:
        data = p.read_bytes().strip()
    except OSError:
        return None
    return data if len(data) >= 32 else None


def signature(row: dict, key: bytes) -> str:
    """HMAC-SHA256 over the row without its sig, canonical JSON (gatekeeper approval.signature)."""
    body = {k: v for k, v in row.items() if k != "sig"}
    blob = json.dumps(body, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return hmac.new(key, blob.encode("utf-8"), hashlib.sha256).hexdigest()


def sign(row: dict, key: Optional[bytes]) -> dict:
    if key:
        row["sig"] = signature(row, key)
    return row


def owner_fields(d: dict) -> dict:
    """A copy with ``<name>_item``, ``<name>_decision`` and ``<name>_answer`` read as ``owner_*``.

    Older ledgers named these after the owner. An item is never dropped: that would make an ask on
    the owner's own list look like one the orchestrator may approve."""
    out = {}
    for k, v in d.items():
        for tail in ("_item", "_decision"):
            if isinstance(k, str) and k.endswith(tail) and (v or "owner" + tail not in d):
                k = "owner" + tail
        if k in ("row", "verdict") and isinstance(v, str) and v.endswith("_answer"):
            v = "owner_answer"
        if k not in out or v:
            out[k] = v
    return out


def read(path: Path = LEDGER, offset: int = 0) -> tuple[list[dict], int]:
    """Rows from byte ``offset`` to the last complete line, and the new offset. Bad lines skipped."""
    path = Path(path)
    if not path.exists():
        return [], 0
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        size = f.tell()
        if size - (offset if offset <= size else 0) > MAX_LEDGER:
            raise AskError("the approvals ledger is too large to read; move the old one aside")
        if offset > size:  # file replaced or truncated (append-only should prevent this): start over
            offset = 0
        f.seek(offset)
        data = f.read()
    end = data.rfind(b"\n")
    if end < 0:
        return [], offset
    out = []
    for raw in data[: end + 1].splitlines():
        try:
            r = json.loads(raw)
            if isinstance(r, dict):
                out.append(owner_fields(r))
        except (ValueError, RecursionError):
            continue
    return out, offset + end + 1


def state(rows: Iterable[dict], ask_id: str) -> dict:
    """{'ask': row|None, 'verdict': row|None, 'answer': row|None} for one ask id."""
    st: dict = {"ask": None, "verdict": None, "answer": None}
    for r in rows:
        if r.get("ask_id") != ask_id:
            continue
        kind = r.get("row")
        if kind == "ask" and st["ask"] is None:
            st["ask"] = r
        elif kind == "verdict" and st["verdict"] is None:
            st["verdict"] = r
        elif kind == "owner_answer" and st["answer"] is None:
            st["answer"] = r
    return st


def make_ask(args: dict, *, from_profile: str, now: float, tz=None, asker_task: str = "",
             asker_run: str = "") -> dict:
    args = owner_fields(args)  # a script may still say <name>_item; dropping it would hide an owner-only ask
    cls = str(args.get("class") or args.get("ask_class") or "").strip().lower()
    if cls not in CLASSES:
        raise AskError(f"class must be one of {', '.join(CLASSES)}")
    target = _clip(args.get("target"), 120)
    if not target:
        raise AskError("target is required (who or what the action touches, screen names only)")
    title = _clip(args.get("title"), 300)
    if not title:
        raise AskError("title is required (one plain line: what you want to do)")
    item = args.get("owner_item")
    try:
        item = int(item) if item not in (None, "", 0, "0") else None
    except (TypeError, ValueError):
        raise AskError("owner_item must be the number of an item on the owner's own list, 1-99")
    if item is not None and item not in OWNER_ITEMS:
        raise AskError("owner_item must be 1-99")
    preview = str(args.get("preview") or "")
    return {
        "row": "ask", "ts": _iso(now, tz), "t": round(now, 3), "ask_id": new_ask_id(),
        "from": _clip(from_profile, 60) or "unknown", "card": _clip(args.get("card") or args.get("ref"), 40),
        "class": cls, "target": target, "title": title,
        "preview": preview, "preview_sha256": hashlib.sha256(preview.encode("utf-8")).hexdigest() if preview else "",
        "evidence": _evidence(args.get("evidence")), "owner_item": item,
        "asker_task": _clip(asker_task, 40), "asker_run": _clip(asker_run, 20),
    }


def check_verdict(st: dict, verdict: str, *, by: str, owner_item: Optional[int], gate_rule: str,
                  answered: bool = False, self_ok: bool = False) -> Optional[str]:
    """The hard lines. None = allowed; else the plain-English reason it is not."""
    ask = st.get("ask")
    if ask is None:
        return "no such ask in the ledger"
    if verdict == "owner_answer":
        v = st.get("verdict")
        if not v or v.get("verdict") != "forward":
            return "only a forwarded ask takes the boss's answer"
        if st.get("answer"):
            return "this ask already has the boss's answer"
        if not answered:
            return ("he hasn't answered this one. He decides by sending one of these lines by itself, in his own chat with "
                    f"you:\n{answer_lines(str(ask.get('ask_id')))}\nNothing else he says counts as his answer, and a yes "
                    "stops counting once he writes something else")
        return None
    if verdict not in VERDICTS:
        return f"verdict must be one of {', '.join(VERDICTS)} or owner_answer"
    if st.get("verdict"):
        return f"this ask was already decided ({st['verdict'].get('verdict')})"
    if verdict == "forward":
        if owner_item not in OWNER_ITEMS:
            return "a forward names the owner-only item it falls under (owner_item 1-99)"
        return None
    if verdict == "approve":
        # the orchestrator may approve an ask filed by one of its own
        # kanban workers, from its own (non-worker) session. Never one it filed in that session.
        if ask.get("from") == by and not (self_ok and str(ask.get("asker_task") or "").strip()):
            return ("an orchestrator never approves its own ask: forward it to the boss, or refuse "
                    "(withdraw) it")
        if ask.get("owner_item") or ask.get("class") in ALWAYS_FORWARD:
            return "this ask is on the boss's list: forward it (owner_item) or refuse it"
    if not gate_rule.strip():
        return "name the rule this verdict rests on (gate_rule)"
    return None


def make_verdict(st: dict, verdict: str, *, by: str, now: float, gate_rule: str = "", note: str = "",
                 evidence: Any = None, owner_item: Optional[int] = None, until: str = "", tz=None) -> dict:
    ask = st["ask"]
    return {
        "row": "verdict", "ts": _iso(now, tz), "t": round(now, 3), "ask_id": ask["ask_id"],
        "from": ask.get("from", ""), "card": ask.get("card", ""), "class": ask.get("class", ""),
        "target": ask.get("target", ""), "gate_rule": _clip(gate_rule, 160), "verdict": verdict, "by": by,
        "evidence": _evidence(evidence) or ([f"preview sha256:{ask['preview_sha256']}"]
                                            if ask.get("preview_sha256") else []),
        "until": _clip(until, 80) or ("one execution" if verdict == "approve" else ""),
        "owner_item": owner_item if verdict == "forward" else ask.get("owner_item"),
        "note": _clip(note, 300),
        # what gatekeeper needs, inside the signed row (the ask row itself is unsigned).
        "send_keys": [e for e in ask.get("evidence") or [] if str(e).startswith("send_key:")],
        "asker_task": ask.get("asker_task", ""), "asker_run": ask.get("asker_run", ""),
        "self_approved": verdict == "approve" and ask.get("from") == by,
    }


def make_answer(st: dict, *, by: str, now: float, quote: str, decision: str, note: str = "", tz=None) -> dict:
    ask = st["ask"]
    return {
        "row": "owner_answer", "ts": _iso(now, tz), "t": round(now, 3), "ask_id": ask["ask_id"],
        "card": ask.get("card", ""), "class": ask.get("class", ""), "target": ask.get("target", ""),
        "verdict": decision, "by": "owner", "recorded_by": by, "quote": str(quote).strip()[:2000],
        "owner_item": st["verdict"].get("owner_item"), "note": _clip(note, 300),
        "send_keys": [e for e in ask.get("evidence") or [] if str(e).startswith("send_key:")],
    }


def counts(rows: Iterable[dict], since: float = 0.0) -> dict:
    """Verdict counts for a summary: approved, refused, forwarded, answered, open asks."""
    rows = list(rows)
    out = {"asks": 0, "approve": 0, "refuse": 0, "forward": 0, "owner_answer": 0, "open": 0, "awaiting_owner": 0}
    decided = {r.get("ask_id") for r in rows if r.get("row") == "verdict"}
    answered = {r.get("ask_id") for r in rows if r.get("row") == "owner_answer"}
    forwarded = {r.get("ask_id") for r in rows if r.get("row") == "verdict" and r.get("verdict") == "forward"}
    for r in rows:
        t = float(r.get("t") or 0)
        kind = r.get("row")
        if kind == "ask":
            if t >= since:
                out["asks"] += 1
            if r.get("ask_id") not in decided:
                out["open"] += 1
        elif kind == "verdict" and t >= since and r.get("verdict") in VERDICTS:
            out[r["verdict"]] += 1
        elif kind == "owner_answer" and t >= since:
            out["owner_answer"] += 1
    out["awaiting_owner"] = len(forwarded - answered)
    return out
