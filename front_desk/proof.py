"""Proof that a verdict comes from the owner's own open session.

Asking "is this a worker?" can only find workers that look like one: a detached process with a
cleaned environment looks like nobody. So a verdict needs the opposite, something only the owner's
session has. When a person types in that session, the desk makes a ticket for it. The ticket:

* lives in this process's memory only. It is never written, logged, put in an environment or shown
  to the model, so another process has nothing to read or pass on.
* belongs to one session and one process, and runs out ``ttl_s`` after the person's last input.
* needs a client that reports the person's own activity on the device or in the app window, or the one
  phone chat he configured as his (the chat service vouches for who typed there). The
  Hermes desktop app does. A command-line session, which a script can start and type into, does not.

No ticket, no verdict. Every unknown answer (an older Hermes, an error, a missing key) is a no.
"""
from __future__ import annotations

import hashlib
import os
import unicodedata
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
    """What the owner typed in his own chats lately, in memory only, to check a quote against."""
    KEEP, DAY_S, EARLIER_S = 60, 24 * 3600.0, 3600.0

    def __init__(self) -> None:
        self._said: deque = deque(maxlen=self.KEEP)

    @staticmethod
    def _plain(text: str) -> str:
        text = unicodedata.normalize("NFKC", str(text)).casefold().replace("\u2019", "'")
        return " ".join(text.split()).strip(" \"'\u201c\u201d.!")

    def add(self, text: str, now: float) -> None:
        self._said.append((now, self._plain(text[:20_000])))

    def heard(self, quote: str, since: float, now: float) -> bool:
        """True when he typed these words after ``since``. Words from up to an hour before count too when there
        are at least three of them: 'yes' alone could have answered something else."""
        want = self._plain(quote)
        if not want or len(want) > 2000:
            return False
        early = self.EARLIER_S if len(want.split()) >= 3 else 0.0
        for at, said in self._said:
            if max(since - early, now - self.DAY_S) <= at <= now + 1:
                i = said.find(want)
                while i >= 0:
                    before, after = said[i - 1:i], said[i + len(want):i + len(want) + 1]
                    if not (before.isalnum() or after.isalnum()):
                        return True
                    i = said.find(want, i + 1)
        return False
