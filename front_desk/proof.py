"""Proof that a verdict comes from the owner's own open session.

Asking "is this a worker?" can only find workers that look like one: a detached process with a
cleaned environment looks like nobody. So a verdict needs the opposite, something only the owner's
session has. When a person types in that session, the desk makes a ticket for it. The ticket:

* lives in this process's memory only. It is never written, logged, put in an environment or shown
  to the model, so another process has nothing to read or pass on.
* belongs to one session and one process, and runs out ``ttl_s`` after the person's last input.
* needs a turn that a connected client sent. A turn Hermes started by itself (a goal or a loop going on, a
  message from another agent or a plugin) names no client, so it is not the owner typing.
* needs that client to report the person's own activity on the device or in the app window. The Hermes
  desktop app does. A command-line session, which a script can start and type into, does not.
* or comes from the one phone chat he set as his, for a message the chat service delivered there.

No ticket, no verdict. Every unknown answer (an older Hermes, an error, a missing key) is a no.
"""
from __future__ import annotations

import hashlib
import os
import re
from collections import deque
from typing import Any, Optional

MODES = ("app", "typed")
FINITE = {"oneshot", "tool"}  # `hermes chat -q` and integration runs: nobody is sitting there


def app_idle(viewers: Any, idle_limit_s: float) -> Optional[float]:
    """Seconds since the person last used the device or the app window, by an attached client's own
    report; None when no client reports it, the screen is locked, or it was too long ago."""
    best = None
    for v in viewers if isinstance(viewers, (list, tuple)) else ():
        if not isinstance(v, dict) or v.get("away") is True:
            continue
        idle = v.get("idle_seconds")
        reports = v.get("basis") in ("system", "page") or v.get("can_alert") is not None
        if reports and isinstance(idle, (int, float)) and not isinstance(idle, bool) and 0 <= idle <= idle_limit_s:
            best = idle if best is None else min(best, idle)
    return best


class Tickets:
    def __init__(self, mode: str = "app", ttl_s: float = 900.0):
        self.mode = mode if mode in MODES else "app"
        self.ttl_s = float(ttl_s)
        self._held: dict[str, tuple[float, int]] = {}

    def person_typed(self, session_key: str, now: float, *, viewers: Any, source: str = "", phone: bool = False) -> bool:
        """Called on a turn a person started in a local session. Returns whether a ticket was made."""
        if not session_key or source in FINITE:
            return False
        seen = now
        if self.mode == "app" and not phone:  # his phone chat: the chat service vouches for who typed
            idle = app_idle(viewers, self.ttl_s)
            if idle is None:
                return False
            seen = now - idle  # the clock runs from his last real input, not from this turn
        self._held = {k: v for k, v in self._held.items() if 0 <= now - v[0] <= self.ttl_s}
        self._held[session_key] = (seen, os.getpid())
        return True

    def refusal(self, session_key: str, now: float) -> str:
        """Empty when this session holds a live ticket, else the plain reason it does not."""
        held = self._held.get(session_key) if session_key else None
        if held is None or held[1] != os.getpid():
            return "this isn't the owner's open session, or nobody has typed in it yet"
        if not 0 <= now - held[0] <= self.ttl_s:
            return f"nobody has been at this session for {int(self.ttl_s // 60)} minutes"
        return ""

    def record(self, session_key: str, now: float) -> Optional[dict]:
        """What the signed verdict row says about its proof. No secret in it."""
        held = self._held.get(session_key)
        if held is None:
            return None
        return {"session": hashlib.sha256(session_key.encode()).hexdigest()[:12], "last_input_s_ago": round(now - held[0]),
                "client": self.mode if ":local:" in session_key or self.mode == "typed" else "chat"}


class Words:
    """What the owner typed in his own chats lately, whole messages only, in memory only.

    Nobody else decides what he meant. An answer to an ask is one line he sends by itself, ``yes ASK-1a2b3c4d``
    or ``no ASK-1a2b3c4d``, and the decision is read from that line. An answer to another item is a message
    that starts with its number, ``#12 go with the second one``, kept whole."""
    KEEP, DAY_S, LONGEST = 60, 24 * 3600.0, 2000
    _LINE = re.compile(r"(yes|no)[,:]?[ \t]+(ASK-[0-9a-f]{8})[.!]?", re.I)

    def __init__(self) -> None:
        self._said: deque = deque(maxlen=self.KEEP)

    def add(self, text: str, now: float) -> None:
        text = str(text).strip()
        # Too long to be an answer. It still counts as something he said since, so it is kept as blank.
        self._said.append((now, text if len(text) <= self.LONGEST else ""))

    def _since(self, since: float, now: float) -> list:
        """His messages after ``since``, newest first, no older than a day."""
        return [text for at, text in reversed(self._said) if max(since, now - self.DAY_S) <= at <= now + 1]

    def _answers(self, text: str) -> dict:
        """{ask id: "approve" or "refuse"} when every line of the message is a plain answer, else {}."""
        out: dict = {}
        for line in text.splitlines():
            if not line.strip():
                continue
            m = self._LINE.fullmatch(line.strip())
            if m is None or m.group(2).upper() in out:
                return {}
            out[m.group(2).upper()] = "approve" if m.group(1).lower() == "yes" else "refuse"
        return out

    def answer(self, ask_id: str, since: float, now: float) -> Optional[tuple[str, str]]:
        """(decision, his whole message) for one ask, from his newest answer to it. A yes stops counting once he
        has typed anything other than another plain answer: it may have been a second thought."""
        moved_on = False
        for text in self._since(since, now):
            answers = self._answers(text)
            decision = answers.get(ask_id.upper())
            if decision:
                return None if decision == "approve" and moved_on else (decision, text)
            moved_on = moved_on or not answers
        return None

    def decided(self, text: str) -> dict:
        """The answers in one message: {ask id: "approve" or "refuse"}."""
        return {"ASK-" + k[4:].lower(): v for k, v in self._answers(str(text)).items()} if len(str(text)) <= self.LONGEST else {}

    def reply(self, number: int, since: float, now: float) -> Optional[str]:
        """His newest whole message that starts with ``#<number>`` and says something after it."""
        want = re.compile(rf"#{int(number)}\b[:,.]?\s+\S")
        return next((text for text in self._since(since, now) if want.match(text)), None)


def _field(raw: Any, name: str) -> Any:
    return raw.get(name) if isinstance(raw, dict) else getattr(raw, name, None)


def not_his_words(event: Any) -> str:
    """Why a message from his phone chat can't be an answer, or "". An answer is one plain message he wrote: the chat
    service's own copy has to hold exactly this text. That leaves out what he passed on from someone else, a voice
    note, a picture with words under it, and several messages the gateway joined into one."""
    raw = getattr(event, "raw_message", None)
    if raw is None:
        return "the gateway passed on no original"
    if any(_field(raw, k) for k in ("forward_origin", "forward_date", "forward_from", "forward_from_chat", "forward_sender_name",
                                    "is_automatic_forward", "message_snapshots", "isForwarded", "is_forwarded", "forwarded", "via_bot")):
        return "passed on from someone else"
    if getattr(event, "media_urls", None) or any(_field(raw, k) for k in ("voice", "audio", "photo", "video", "video_note", "document", "sticker",
                                                                         "attachments")):
        return "not plain text"
    whole = next((t for t in (_field(raw, k) for k in ("text", "content", "body")) if isinstance(t, str)), None)
    if whole is None or whole.strip() != str(getattr(event, "text", "") or "").strip() or not whole.strip():
        return "not one whole message"
    return ""


def his_phone(phone_key: str, source: Any, event: Any) -> bool:
    """Did this message reach the gateway from the owner's own direct chat? The chat service vouches for who types
    in a direct chat. In a group anybody may, so a group never counts, and neither does a bot or a message the
    host made itself."""
    parts = str(phone_key or "").split(":")
    platform = getattr(source, "platform", "")
    platform = str(getattr(platform, "value", None) or platform or "")
    chat = str(getattr(source, "chat_id", "") or "")
    return bool(len(parts) >= 5 and chat and parts[2] == platform and parts[3] == "dm" and chat in parts[4:]
                and getattr(source, "chat_type", "") == "dm" and not getattr(source, "is_bot", False)
                and not getattr(event, "internal", False))
