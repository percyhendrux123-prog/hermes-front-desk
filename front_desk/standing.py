"""Standing approvals: kinds of work the owner said yes to in advance.

Each is one short rule: a command word for word (only the message may differ, and a file only from one folder it
names), who may use it, how often, until when, and the words and day he approved it with. He turns one on by answering ``yes ASK-...`` to an ask that shows
him the rule, and off with ``no ASK-...``. The rule itself lives in his signed answer row in the ledger, with its
hash, so there is no list file an agent could edit.

An ask that fits a rule is let through as "standing rule S-1". It is never recorded as his answer. One that
doesn't fit goes the ordinary way. Money and rule changes can't stand. Pure functions, no Hermes imports.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
from datetime import date, datetime, timedelta
from typing import Any, Iterable, Optional

CLASSES = ("send", "spin")
TEXT, FILE = "<text>", "<file>"
REQUIRED = {"standing", "name", "class", "command", "from", "per_day", "max_chars", "ends", "his_words", "said_on"}
OPTIONAL = {"hours", "review", "media", "folder"}
LONGEST_DAYS = 366
# A slot is only ever the message: after one of these options, or as the last word.
MESSAGE_FLAGS = {"--text", "--body", "--message", "-m", "--caption", "--subject", "-s", "--file", "-f", "--body-file"}
TEXT_TYPES, MEDIA_TYPES = {".txt", ".md"}, {".png", ".jpg", ".jpeg", ".heic", ".gif", ".webp", ".mp4", ".mov", ".m4a", ".mp3", ".wav", ".pdf"}
BARE = {"--json", "--quiet", "-q"}  # options that take no value, so a last word after one is still the message
# Programs that would run what the slot holds.
RUNNERS = re.compile(r"(?:.*/)?(?:(?:ba|z|k|da|fi|c|tc)?sh|env|eval|exec|xargs|ssh|sudo|osascript|node|deno|bun|ruby|perl|php|make|"
                     r"python[0-9.]*|uv|uvx|npx|pipx)")
_ID = re.compile(r"S-[1-9][0-9]{0,2}")
_HOURS = re.compile(r"([01][0-9]|2[0-3]):([0-5][0-9])-([01][0-9]|2[0-3]):([0-5][0-9])")
_PATH = r"/[A-Za-z0-9_./-]{1,1024}"
_CAT_WORD = re.compile(rf'(?<![^\s=])"\$\(cat ({_PATH})\)"(?!\S)')


class AskError(ValueError):
    pass


def digest(rule: dict) -> str:
    return hashlib.sha256(json.dumps(rule, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()


def _day(v: Any, what: str) -> date:
    try:
        return date.fromisoformat(v)
    except (TypeError, ValueError):
        raise AskError(f"standing approval: {what} must be a day like 2027-06-30") from None


def _line(v: Any, what: str, longest: int) -> str:
    if not isinstance(v, str) or not v.strip() or len(v) > longest or not v.isprintable():
        raise AskError(f"standing approval: {what} must be one line of up to {longest} characters")
    return v


def _one_folder(v: Any) -> bool:
    """One full path, no hidden part, and not the home folder or anything above it: those hold keys and logins."""
    return isinstance(v, str) and bool(re.fullmatch(_PATH, v)) and os.path.normpath(v) == v and "/." not in v \
        and not (os.path.realpath(os.path.expanduser("~")) + "/").startswith(os.path.realpath(v) + "/")


def check(rule: dict, now: float) -> dict:
    """The rule itself when every part is there and narrow enough, else AskError with the reason."""
    if set(rule) - REQUIRED - OPTIONAL or REQUIRED - set(rule):
        odd = sorted((set(rule) - REQUIRED - OPTIONAL) | (REQUIRED - set(rule)))
        raise AskError(f"standing approval: missing or unknown: {', '.join(map(str, odd))[:200]}")
    if not isinstance(rule["standing"], str) or not _ID.fullmatch(rule["standing"]):
        raise AskError("standing approval: its number looks like S-1")
    _line(rule["name"], "name", 80)
    _line(rule["his_words"], "his_words", 500)
    if rule["class"] not in CLASSES:
        raise AskError(f"standing approval: only {' and '.join(CLASSES)} can stand; money, deletes and rule changes are asked each time")
    words = rule["command"]
    if not isinstance(words, list) or not 2 <= len(words) <= 40:
        raise AskError("standing approval: command is the list of its words")
    for i, w in enumerate(words):
        _line(w, "each command word", 300)
        if w in (TEXT, FILE) and not (i and (words[i - 1] in MESSAGE_FLAGS or i == len(words) - 1 and (words[i - 1] in BARE or not words[i - 1].startswith("-")))):
            raise AskError("standing approval: only the message may differ. Spell out who it goes to and everything else")
        if w not in (TEXT, FILE) and ("<" in w or ">" in w):
            raise AskError("standing approval: the only open words are <text> and <file>")
    if RUNNERS.fullmatch(words[0]) and {TEXT, FILE} & set(words):
        raise AskError("standing approval: a program that runs what it is given can't have an open word")
    if "folder" in rule and not _one_folder(rule["folder"]) or FILE in words and "folder" not in rule:
        raise AskError("standing approval: folder is the full path of the one folder its files come from, not your home folder or a hidden one")
    who = rule["from"]
    if not isinstance(who, list) or not 1 <= len(who) <= 10 or not all(isinstance(p, str) and re.fullmatch(r"[a-z0-9_-]{1,60}", p) for p in who):
        raise AskError("standing approval: from lists the profiles that may use it")
    for k, top in (("per_day", 50), ("max_chars", 4000)):
        if isinstance(rule[k], bool) or not isinstance(rule[k], int) or not 1 <= rule[k] <= top:
            raise AskError(f"standing approval: {k} is a whole number from 1 to {top}")
    if "hours" in rule:
        m = _HOURS.fullmatch(rule["hours"]) if isinstance(rule["hours"], str) else None
        if not m or m.group(1, 2) >= m.group(3, 4):
            raise AskError("standing approval: hours look like 08:00-20:00")
    if any(rule.get(k, True) is not True for k in ("review", "media")):
        raise AskError("standing approval: review and media are true, or left out")
    today = datetime.fromtimestamp(now).date()
    if not today <= _day(rule["ends"], "ends") <= today + timedelta(days=LONGEST_DAYS):
        raise AskError("standing approval: it ends on a day within a year from now")
    if _day(rule["said_on"], "said_on") > today + timedelta(days=1):
        raise AskError("standing approval: said_on is the day he said it")
    return rule


def from_text(text: str, now: float) -> Optional[dict]:
    """The rule an ask of class ``rules`` proposes, None when it is about some other rule, AskError when it is broken."""
    try:
        rule = json.loads(text) if text.lstrip().startswith("{") else None
    except (ValueError, RecursionError):
        rule = None
    if not isinstance(rule, dict) or "standing" not in rule:
        return None
    return check(rule, now)


def _date(text: str) -> str:
    return date.fromisoformat(text).strftime("%b %d, %Y").replace(" 0", " ")


def _clock(hhmm: str) -> str:
    return datetime.strptime(hhmm, "%H:%M").strftime("%I:%M %p").lstrip("0")


def limits(rule: dict) -> str:
    out = [f"{rule['per_day']} in any 24 hours", f"up to {rule['max_chars']:,} characters"]
    if "hours" in rule:
        out.append("{} to {}".format(*map(_clock, rule["hours"].split("-"))))
    if rule.get("media"):
        out.append("pictures, clips and PDFs too")
    if rule.get("review"):
        out.append("only after another card reviewed that exact text")
    return ", ".join(out + [f"until {_date(rule['ends'])}"])


def describe(rule: dict) -> str:
    """The whole rule in plain words, for him."""
    what = "send" if rule["class"] == "send" else "deploy or settings change"
    open_words = " Only <text> or <file>, the message, may differ." if {TEXT, FILE} & set(rule["command"]) else ""
    return (f"Standing approval {rule['standing']}: {rule['name']}\n"
            f"It lets this {what} go without asking you each time, word for word.{open_words}\n"
            f"> {' '.join(w if w in (TEXT, FILE) else shlex.quote(w) for w in rule['command'])}\n"
            + (f"Files only from: {rule['folder']}\n" if "folder" in rule else "")
            + f"Who may use it: {', '.join(rule['from'])}\n"
            f"Limits: {limits(rule)}\n"
            f"Your words it rests on ({_date(rule['said_on'])}):\n> {rule['his_words']}")


def words_of(command: str) -> Optional[list]:
    """The words the shell would make of one plain command, or None when anything in it could expand, chain or redirect."""
    command = command.strip()
    if "\0" in command:
        return None
    held = _CAT_WORD.sub(lambda m: "\0" + m.group(1), command)
    quote = None
    for c in held:
        if quote is None:
            if c in ";&|<>(){}\n#*?[]~!$`\\":
                return None
            quote = c if c in "'\"" else None
        elif c == quote:
            quote = None
        elif quote == '"' and c in "$`\\!":
            return None
    if quote:
        return None
    return [f"$(cat {w[1:]})" if w.startswith("\0") else w for w in shlex.split(held)]


def fills(rule: dict, command: str) -> Optional[list]:
    """What the open words hold, in order, when the command is the rule's word for word. None when it isn't."""
    words = words_of(command)
    if words is None or len(words) != len(rule["command"]):
        return None
    out = []
    for want, got in zip(rule["command"], words):
        if want == TEXT and got.strip() and not got.startswith("-") or want == FILE and re.fullmatch(_PATH, got) and "/../" not in got + "/":
            out.append((want, got))
        elif want != got or want in (TEXT, FILE):
            return None
    return out


def _file_problem(rule: dict, path: str, text: Optional[str]) -> str:
    """Empty when this file may go on the rule: an ordinary kind, itself (no link) in the folder the owner named."""
    folder = rule.get("folder")
    if not folder:
        return "it reads a file, and the rule names no folder"
    try:
        real = os.path.realpath(path) == path and os.stat(path).st_nlink == 1
    except OSError:
        real = False
    if not real or not path.startswith(folder + "/") or "/." in path:
        return f"the file isn't in {folder}, or a link is in the way"
    kind = os.path.splitext(path)[1].lower()
    if text is None and not rule.get("media"):
        return "the message isn't text"
    return "" if kind in (MEDIA_TYPES if text is None else TEXT_TYPES) else f"a file like {os.path.basename(path)[-40:]} isn't one of the kinds it covers"


def misfit(rule: dict, ask: dict, what: dict, *, now: datetime, used: int, reviewed: Any) -> str:
    """Empty when this ask fits the rule, else what doesn't fit. ``what`` is approvals.shown(); ``used`` is how many went
    on this rule in the last 24 hours or still may; ``reviewed(sha256)`` says whether a finished review names that text."""
    if ask.get("class") != rule["class"] or what["problem"]:
        return what["problem"] or "another kind of work"
    got = fills(rule, what["command"])
    if got is None:
        return "the command isn't the approved one word for word"
    if ask.get("from") not in rule["from"]:
        return f"{ask.get('from')} isn't on it"
    if not now.date() <= date.fromisoformat(rule["ends"]):
        return f"it ended on {_date(rule['ends'])}"
    if "hours" in rule and not rule["hours"][:5] <= now.strftime("%H:%M") < rule["hours"][6:]:
        return "it is outside its hours"
    if used >= rule["per_day"]:
        return f"it was already used {used} time(s) in 24 hours"
    if set(what["files"]) - {v[6:-1] if v.startswith("$(cat ") else v for _, v in got}:
        return "it names another file"
    total = 0
    for want, value in got:
        path = value[6:-1] if value.startswith("$(cat ") else value if want == FILE or value in what["files"] else None
        if path and path not in what["files"]:
            return "it names a file the desk didn't read"
        text = what["bodies"].get(path) if path else value
        why = _file_problem(rule, path, text) if path else ""
        if why:
            return why
        total += len(text or "")
        if rule.get("review") and not reviewed(what["files"][path] if path else hashlib.sha256(value.encode()).hexdigest()):
            return "no finished review names this exact text"
    return "" if total <= rule["max_chars"] else f"the message is over {rule['max_chars']} characters"


def live(rows: Iterable[dict], signed: Any, now: float) -> list[dict]:
    """The standing approvals in force: [{"rule", "ask_id", "sha256", "t"}]. Each is his own signed yes, whole, with no
    refusal after it. ``signed(row)`` checks one row."""
    rows = [r for r in rows if r.get("row") in ("owner_answer", "verdict")]
    refused = {r.get("ask_id") for r in rows if r.get("verdict") == "refuse"}
    out: dict = {}
    for r in rows:
        rule = r.get("standing")
        if r.get("row") != "owner_answer" or r.get("verdict") != "approve" or r.get("by") != "owner" or r.get("class") != "rules" \
                or not isinstance(rule, dict) or r.get("ask_id") in refused or not signed(r):
            continue
        try:
            if digest(rule) != r.get("standing_sha256") or datetime.fromtimestamp(now).date() > date.fromisoformat(rule["ends"]):
                continue
            check(rule, float(r["t"]))  # as it was when he said yes
        except (AskError, KeyError, TypeError, ValueError):
            continue
        out.setdefault(rule["standing"], {"rule": rule, "ask_id": r["ask_id"], "sha256": r["standing_sha256"], "t": float(r["t"])})
    return list(out.values())


def report(entries: list) -> str:
    if not entries:
        return "You have no standing approvals. Everything on your own list is asked each time."
    out = ["Your standing approvals. Each lets one kind of work go without asking you:"]
    for e in entries:
        r = e["rule"]
        out.append(f"\n{r['standing']} {r['name']}\n  Limits: {limits(r)}\n  To take it back, send: no {e['ask_id']}")
    return "\n".join(out)
