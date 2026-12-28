"""Support promise timers.

The promises, kept as numbers here and nowhere else:
  - acknowledged within 15 minutes, 24/7 (automated);
  - agent-resolvable tickets resolved within 4 business hours;
  - tickets on the owner's list answered by the end of the next business day.
Business hours: Monday-Saturday, 09:00-18:00 in the desk's timezone
(change BUSINESS_* here). Pure date math; no I/O.
"""
from __future__ import annotations

from datetime import datetime, time as dtime, timedelta

ACK_S = 15 * 60
AGENT_BUSINESS_S = 4 * 3600
TIERS = ("agent", "owner")
BUSINESS_DAYS = (0, 1, 2, 3, 4, 5)   # Mon=0 .. Sat=5
BUSINESS_START = dtime(9, 0)
BUSINESS_END = dtime(18, 0)


def _is_day(d: datetime) -> bool:
    return d.weekday() in BUSINESS_DAYS


def _open_at(d: datetime) -> datetime:
    return d.replace(hour=BUSINESS_START.hour, minute=BUSINESS_START.minute, second=0, microsecond=0)


def _close_at(d: datetime) -> datetime:
    return d.replace(hour=BUSINESS_END.hour, minute=BUSINESS_END.minute, second=0, microsecond=0)


def _next_day(d: datetime) -> datetime:
    n = _open_at(d + timedelta(days=1))
    while not _is_day(n):
        n = _open_at(n + timedelta(days=1))
    return n


def add_business_seconds(start: datetime, seconds: float) -> datetime:
    """``start`` plus ``seconds`` of business time. Time outside business hours doesn't count."""
    cur = start
    left = float(seconds)
    while True:
        if not _is_day(cur) or cur >= _close_at(cur):
            cur = _next_day(cur)
            continue
        if cur < _open_at(cur):
            cur = _open_at(cur)
        room = (_close_at(cur) - cur).total_seconds()
        if left <= room:
            return cur + timedelta(seconds=left)
        left -= room
        cur = _next_day(cur)


def next_business_day_end(start: datetime) -> datetime:
    """Close of the next business day after ``start``'s date (a Saturday-night ticket: Monday close)."""
    return _close_at(_next_day(start))


def deadlines(created: datetime, tier: str) -> tuple[datetime, datetime]:
    """(acknowledge by, resolve by) for a ticket opened at ``created`` (tz-aware)."""
    if tier not in TIERS:
        raise ValueError(f"tier must be one of {', '.join(TIERS)}")
    ack = created + timedelta(seconds=ACK_S)
    if tier == "agent":
        return ack, add_business_seconds(created, AGENT_BUSINESS_S)
    return ack, next_business_day_end(created)
