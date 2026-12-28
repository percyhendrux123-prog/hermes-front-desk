"""front-desk: escalations reach the orchestrator first; it decides whether the boss is told.

Thin Hermes wiring only. All logic lives in ``front_desk/`` and is tested without Hermes.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Optional

from .front_desk import approvals as _approvals, notify_cmd, settings as settings_mod
from .front_desk import proof as _proof
from .front_desk import workerguard as _workerguard
from .front_desk.desk import LOCAL_SURFACES, Board, Desk
from .front_desk.policy import Event, classify, match_person, phone_target
from .front_desk.presence import MARKER, detect_viewers_fn
from .front_desk.settings import CATEGORIES
from .front_desk.store import Store

log = logging.getLogger("front_desk")
PLUGIN_ID = "front-desk"
POLL_MIN_S = 20.0
PENDING_RULE_S = 3600   # a proposed rule waits this long for "/notify yes"


def _plugin_session():
    try:
        from hermes_cli import plugin_session
        return plugin_session
    except Exception:
        return None


def _home() -> Path:
    try:
        from hermes_constants import get_hermes_home
        return Path(get_hermes_home())
    except Exception:
        return Path(os.environ.get("HERMES_HOME", "~/.hermes")).expanduser()


def _data_dir() -> Path:
    try:
        from plugins.plugin_storage import plugin_data_dir
        return Path(plugin_data_dir(PLUGIN_ID))
    except Exception:
        d = _home() / "plugin-data" / PLUGIN_ID
        d.mkdir(parents=True, exist_ok=True)
        return d


def _profile() -> str:
    """The profile this call runs for (the kanban dispatcher pins it on workers)."""
    try:
        from hermes_cli.profiles import current_profile_name
        return current_profile_name("default") or "default"
    except Exception:
        return (os.environ.get("HERMES_PROFILE_NAME") or os.environ.get("HERMES_PROFILE") or "default").strip()


def _kanban_db() -> Optional[Path]:
    try:
        from hermes_cli.kanban_db import kanban_db_path
        return Path(kanban_db_path())
    except Exception:
        p = _home() / "kanban.db"
        return p if p.exists() else None


class KanbanBoard(Board):
    """Watch cards through the host's own Kanban API (feature-detected). Unassigned, so no worker
    is ever dispatched for them; made once per watch (idempotency key), commented on each breach."""

    def __init__(self, kb, kbc, db_path: Path):
        self.kb, self.kbc, self.db_path = kb, kbc, db_path

    def ensure_card(self, watch: dict) -> Optional[str]:
        with self.kbc.connect_closing(self.db_path) as conn:
            return self.kb.create_task(
                conn, title=f"Watch: {watch['text'][:100]}", created_by="front-desk",
                idempotency_key=f"front-desk-watch:{watch['id']}",
                body=("A standing watch kept by the front desk. Each regular check evaluates it; a breach is "
                      "an escalation to the orchestrator and is noted here. Nothing is ever dispatched for "
                      "this card. Remove the watch with /notify stop watching <n>."),
            )

    def comment(self, card_id: str, body: str) -> None:
        with self.kbc.connect_closing(self.db_path) as conn:
            self.kb.add_comment(conn, card_id, "front-desk", body)

    def unblock(self, card_id: str) -> bool:
        """release a card parked on its approval ask. Only a card that is blocked right now."""
        fn = getattr(self.kb, "unblock_task", None)
        if not callable(fn):
            return False
        with self.kbc.connect_closing(self.db_path) as conn:
            task = self.kb.get_task(conn, card_id) if callable(getattr(self.kb, "get_task", None)) else None
            if task is None or getattr(task, "status", None) != "blocked":
                return False
            return bool(fn(conn, card_id))


def _kanban_board(db: Optional[Path]) -> Optional[Board]:
    if db is None:
        return None
    try:
        from hermes_cli import kanban_db as kb, kanban_db_connect as kbc
    except Exception:
        return None
    if not (callable(getattr(kb, "create_task", None)) and callable(getattr(kb, "add_comment", None))
            and callable(getattr(kbc, "connect_closing", None))):
        return None
    return KanbanBoard(kb, kbc, db)


class Plugin:
    def __init__(self, ctx: Any):
        self.ctx = ctx
        self.ps = _plugin_session()
        self.viewers_fn = detect_viewers_fn(self.ps, ctx)
        data = _data_dir()
        custom = ctx.get_config("settings_path", "") if hasattr(ctx, "get_config") else ""
        self.settings_path = Path(custom).expanduser() if custom else data / "settings.yaml"
        self._settings_cache: tuple[float, dict] = (-1.0, settings_mod.normalize({}))
        # the one profile whose sessions may give approval verdicts.
        self.orchestrator = (ctx.get_config("orchestrator_profile", "") if hasattr(ctx, "get_config") else "") or "default"
        ledger = ctx.get_config("ledger_path", "") if hasattr(ctx, "get_config") else ""
        kdb = _kanban_db()
        self.desk = Desk(
            store=Store(data / "desk.db"), settings=self.settings, deliver=self.deliver,
            kanban_db=kdb, cron_jobs=_home() / "cron" / "jobs.json",
            state_db=_home() / "state.db", full_presence=self.viewers_fn is not None,
            board=_kanban_board(kdb),
            # scripts that can read a message store drop reply_to_ask events here.
            drop_dir=data / "drops",
            ledger=Path(ledger).expanduser() if ledger else _approvals.LEDGER,
            boss_names=self._boss_names(ctx),
        )
        self.tickets = _proof.Tickets(*self._proof_settings(ctx))
        self.words = _proof.Words()
        self.desk.his_answer = lambda ask_id, since: self.words.answer(ask_id, since, time.time())
        self.desk.his_reply = lambda number, since: self.words.reply(number, since, time.time())
        self.desk.decides = lambda: _profile() == self.orchestrator
        self._turns: dict = {}  # per turn: his message as the last model request had it, to see what he added since
        self._noes: deque = deque(maxlen=100)  # his refusals not in the ledger yet
        self._pump_lock = threading.Lock()
        self._last_pump = 0.0
        self._probed = False
        self._inbound: deque = deque(maxlen=1000)  # filled by the gateway hook, drained by the pump

    @staticmethod
    def _proof_settings(ctx) -> tuple:
        """``verdict_sessions`` ("app" or "typed") and ``verdict_minutes`` (1-120). Anything odd reads as the strict default."""
        get = ctx.get_config if hasattr(ctx, "get_config") else (lambda k, d=None: d)
        minutes = get("verdict_minutes", 15)
        ok = isinstance(minutes, int) and not isinstance(minutes, bool) and 1 <= minutes <= 120
        return str(get("verdict_sessions", "app") or "app"), (minutes if ok else 15) * 60

    def _sent_by_a_client(self) -> bool:
        """Did a connected client send the turn that is running? Hermes names one only for input that came in over
        a client's connection. For a turn it started itself, and in an older Hermes, there is none: not him."""
        read = getattr(self.ctx, "turn_client", None) or getattr(self.ps, "turn_client", None)
        client = read() if callable(read) else None
        return isinstance(client, dict) and bool(client.get("name"))

    def _person_typed(self, key: str, surface: str, message: str, viewers: Optional[list]) -> bool:
        """A person's own message in a local session makes the verdict ticket for that session. True when it was his."""
        if surface not in LOCAL_SURFACES or message.lstrip().startswith(MARKER):
            return False
        try:
            if not self._sent_by_a_client():
                return False
            fork = getattr(self.ctx, "fork_origin", None)
            if callable(fork) and fork():
                return False
            read = getattr(self.ctx, "session_source", None)
            source = str(read() or "") if callable(read) else ""
        except Exception:
            return False
        if _workerguard.kanban_env():
            return False
        now = time.time()
        if not message.strip():  # a picture or a recording with no words: he said something, and nobody here can read it
            self.words.add("", now)
            return True
        if not self.tickets.person_typed(key, now, viewers=viewers, source=source):
            # Not proven to be him. That is not enough for a yes, but it is for a no and for "something else was said".
            noes = set(self.words.decided(message).values()) == {"refuse"}
            self.words.add(message if noes else "", now)
            if noes:
                self._record_refusals(key, message, now)
            return True
        self.words.add(message, now)
        self._record_refusals(key, message, now)
        return True

    def _phone_typed(self, source: Any, event: Any) -> None:
        """The same for his phone chat, from the message as the chat service delivered it. A turn in that chat proves
        nothing: a goal, a loop or a plugin can start one there."""
        key = (phone_target(self.settings()) or {}).get("session_key") or ""
        if not _proof.his_phone(key, source, event):
            return
        text, now = str(getattr(event, "text", "") or ""), time.time()
        why = _proof.not_his_words(event)
        if text.lstrip().startswith(MARKER) or why:
            self.words.add("", now)  # not an answer, but he did say something, so an earlier yes stops counting
            if not text.strip() or why == "passed on from someone else" or text.lstrip().startswith(MARKER):
                return
            text = ""
        if self.tickets.person_typed(key, now, viewers=None, phone=True) and text:
            self.words.add(text, now)
            self._record_refusals(key, text, now)

    def _record_refusals(self, key: str, message: str, now: float) -> None:
        """His no is written down here and now, with no agent in between: it may be taking back a yes that is about to be used."""
        if _profile() != self.orchestrator:
            return
        for ask_id, decision in self.words.decided(message).items():
            if decision != "refuse":
                continue
            self._noes.append((ask_id, self.tickets.record(key, now)))
        self._write_noes()

    def _write_noes(self) -> None:
        """Write down every no that isn't yet. One the ledger couldn't take stays, and the next pass tries again."""
        for _ in range(len(self._noes)):
            try:
                ask_id, proof = self._noes.popleft()
            except IndexError:
                return
            try:
                res = self.desk.verdict(ask_id, "owner_answer", by=_profile(), proof=proof)
                again = not res["ok"] and any(w in res["error"] for w in ("busy", "read"))
            except Exception:
                log.warning("front-desk: his no to %s isn't written down yet", ask_id, exc_info=True)
                again = True
            if again:
                self._noes.append((ask_id, proof))

    def _answer_note(self, message: str) -> str:
        """One line for the orchestrator's turn when he has just answered, so the answer is acted on at once."""
        out = []
        for ask_id, decision in self.words.decided(message).items():
            out.append(f"His no to {ask_id} is written down; nothing goes on it." if decision == "refuse" else
                       f"He sent yes to {ask_id}. Record it now: front_desk_verdict(ask_id='{ask_id}', verdict='owner_answer'). The desk checks it.")
        return "\n".join(out)

    @staticmethod
    def _boss_names(ctx) -> tuple:
        """Setting ``boss_names``: what block reasons call the boss. Empty = list every card blocked on a person."""
        raw = ctx.get_config("boss_names", []) if hasattr(ctx, "get_config") else []
        raw = raw.split(",") if isinstance(raw, str) else raw
        return tuple(str(n).strip() for n in raw if str(n).strip()) if isinstance(raw, (list, tuple)) else ()

    # -- settings: reread when the file changes; a broken file keeps the last good one
    def settings(self) -> dict:
        try:
            mtime = self.settings_path.stat().st_mtime if self.settings_path.exists() else 0.0
        except OSError:
            return self._settings_cache[1]
        if mtime != self._settings_cache[0]:
            try:
                self._settings_cache = (mtime, settings_mod.load(self.settings_path))
            except Exception as exc:
                log.warning("front-desk: settings file not loaded (%s); keeping the last good settings", exc)
                self._settings_cache = (mtime, self._settings_cache[1])
        return self._settings_cache[1]

    # -- delivery: only ever the user's own session or their configured phone chat
    def deliver(self, text: str, target: dict) -> bool:
        try:
            if "session_key" in target:
                return bool(self.ctx.inject_message(text, role="user", session_key=target["session_key"]))
            if "origin" in target:
                return bool(self.ctx.inject_message(text, role="user", origin=target["origin"]))
        except Exception:
            log.warning("front-desk: delivery failed", exc_info=True)
        return False

    # -- the loop, off the hook path
    def kick(self, force: bool = False) -> None:
        now = time.time()
        if not force and now - self._last_pump < POLL_MIN_S:
            return
        if not self._pump_lock.acquire(blocking=False):
            return
        self._last_pump = now

        def run():
            try:
                self._write_noes()
                self.drain_inbound()
                self.desk.pump()
            except Exception:
                log.warning("front-desk: pump failed", exc_info=True)
            finally:
                self._pump_lock.release()

        threading.Thread(target=run, name="front-desk-pump", daemon=True).start()

    def drain_inbound(self) -> int:
        n = 0
        while self._inbound:
            try:
                kw = self._inbound.popleft()
            except IndexError:
                break
            try:
                n += self.desk.inbound(**kw) is not None
            except Exception:  # one bad item never stops the pass
                log.warning("front-desk: inbound item skipped", exc_info=True)
        return n

    # -- context about the calling session
    def _session(self) -> tuple[str, str]:
        key = surface = ""
        try:
            key = self.ps.session_key() if self.ps else ""
        except Exception:
            pass
        try:
            surface = self.ctx.session_surface()
        except Exception:
            pass
        return key or "", surface or ""

    def _automated(self, platform: str = "") -> bool:
        if os.environ.get("HERMES_KANBAN_TASK"):
            return True
        if platform in ("cron", "kanban", "subagent"):
            return True
        try:
            # A method on the real ctx: call it. The bound method itself is always truthy, which
            # once made every desktop turn look like a cron run.
            cron = getattr(self.ctx, "current_cron_execution", None)
            if (cron() if callable(cron) else cron) is not None:
                return True
        except Exception:
            pass
        ps = self.ps
        try:
            fn = getattr(ps, "turn_origin", None)
            if callable(fn) and fn() is not None:
                return True  # a process notification or delegation result, not a person
            child = getattr(ps, "in_delegated_child", None)
            if callable(child) and child():
                return True
        except Exception:
            pass
        return False

    def _viewers(self) -> Optional[list]:
        if self.viewers_fn is None:
            return None
        try:
            v = self.viewers_fn()
            return list(v) if isinstance(v, (list, tuple)) else None
        except Exception:
            return None

    # -- hooks
    def on_pre_llm_call(self, **kw: Any) -> Optional[dict]:
        try:
            key, surface = self._session()
            surface = surface or str(kw.get("platform") or "")
            automated = self._automated(surface)
            if not self._probed:  # once per process: what the desk saw on its first turn
                self._probed = True
                log.debug("front-desk: first turn key=%s surface=%s automated=%s viewers=%s",
                          bool(key), surface, automated, None if automated else len(self._viewers() or []))
            viewers = None if automated else self._viewers()
            if not automated:
                self._person_typed(key, surface, str(kw.get("user_message") or ""), viewers)
            self.desk.note_turn(session_key=key, surface=surface, user_message=str(kw.get("user_message") or ""),
                                viewers=viewers, automated=automated)
            self.kick()
            live = self.desk.live_session() or {}
            phone = (phone_target(self.settings()) or {}).get("session_key")
            if automated or not key or key not in (live.get("session_key"), phone):
                return None
            text = self._answer_note(str(kw.get("user_message") or ""))
            if key == live.get("session_key"):
                text = "\n".join(t for t in (text, self.desk.context_for_turn()) if t)
            return {"context": text} if text else None
        except Exception:
            log.warning("front-desk: pre_llm_call failed open", exc_info=True)
            return None

    def on_steer(self, **kw: Any) -> None:
        """Words he added while a turn was running count as typed, like any other message of his."""
        try:
            key, surface = self._session()
            surface = surface or str(kw.get("platform") or "")
            if key and not self._automated(surface):
                self._person_typed(key, surface, str(kw.get("text") or ""), self._viewers())
        except Exception:
            log.warning("front-desk: steer observer failed", exc_info=True)

    def on_model_request(self, **kw: Any) -> None:
        """What he types while the model is thinking replaces that request (``busy_input_mode: interrupt``) and reaches
        neither hook above. The next request of the same turn carries it, so it is read there."""
        try:
            turn, said = (kw.get("session_id"), kw.get("turn_id")), kw.get("user_message")
            rows = [str(r.get("content") or "") for r in kw.get("conversation_history") or () if isinstance(r, dict) and r.get("role") == "user"
                    and str(r.get("api_content") or "").startswith("[Context from the interrupted assistant response]")]
            before = self._turns.pop(turn, None)
            self._turns[turn] = (said if isinstance(said, str) else "", len(rows))
            while len(self._turns) > 50:
                self._turns.pop(next(iter(self._turns)))
            if before is None or (self._turns[turn][0] == before[0] and len(rows) <= before[1]):
                return
            key, surface = self._session()
            surface = surface or str(kw.get("platform") or "")
            if surface not in LOCAL_SURFACES or self._automated(surface):
                return  # a phone message was already seen on its way in
            grown = self._turns[turn][0]
            added = grown[len(before[0]):].split("User correction during the turn: ", 1)[-1] if grown.startswith(before[0]) and grown != before[0] \
                else rows[-1] if rows else ""
            for part in added.split("[Additional user correction]"):
                if not self._person_typed(key, surface, part.strip(), self._viewers()):
                    self.words.add("", time.time())  # somebody said something; an earlier yes stops counting
        except Exception:
            log.warning("front-desk: model request observer failed", exc_info=True)

    def on_kanban_event(self, **kw: Any) -> None:
        self.kick(force=True)

    def on_tick(self, **kw: Any) -> None:
        self.kick()

    def on_gateway_message(self, event: Any = None, **kw: Any) -> None:
        """Observer only: never skips or rewrites a message. The pump thread matches and stores it. Keeps no
        message text, except his own from his phone chat, in memory, to read his answers."""
        try:
            src = getattr(event, "source", None)
            if src is None:
                return None
            self._phone_typed(src, event)
            platform = getattr(getattr(src, "platform", ""), "value", None) or str(getattr(src, "platform", ""))
            sender = str(getattr(src, "user_name", "") or getattr(event, "user_name", "") or "")
            sender_id = str(getattr(src, "user_id", "") or getattr(event, "user_id", "") or "")
            chat_id = str(getattr(src, "chat_id", "") or "")
            mid = str(getattr(event, "message_id", "") or "")
            if not mid:  # no platform id: one key per sender per chat per minute, so a redelivery dedupes
                bucket = int(time.time() // 60)
                mid = "h" + hashlib.sha256(f"{platform}|{chat_id}|{sender_id}|{bucket}".encode()).hexdigest()[:16]
            self._inbound.append({"platform": platform, "sender": sender, "sender_id": sender_id,
                                  "chat_id": chat_id, "message_id": mid})
            self.kick()
        except Exception:
            log.warning("front-desk: inbound observer failed open", exc_info=True)
        return None

    # -- tools
    def tool_escalate(self, args: dict, **kw: Any) -> str:
        if str(args.get("kind") or "") == "approval_ask":
            res = self.desk.file_ask(_approvals.owner_fields(args), from_profile=_profile())
            self.kick(force=True)
            return json.dumps(res)
        cat = str(args.get("category") or "other")
        if cat not in CATEGORIES:
            cat = "other"
        title = str(args.get("title") or "").strip()
        if not title:
            return json.dumps({"ok": False, "error": "title is required"})
        ref = str(args.get("ref") or "")
        key = str(args.get("key") or "") or "tool:" + hashlib.sha256(f"{cat}|{ref}|{title}".encode()).hexdigest()[:16]
        s = self.settings()
        person = str(args.get("person") or "") or match_person(f"{title} {args.get('detail') or ''}", s)
        ev = Event(key=key, category=classify(cat, f"{title} {args.get('detail') or ''}", s), title=title,
                   detail=str(args.get("detail") or "")[:1000], source="tool", ref=ref, person=person)
        eid = self.desk.ingest(ev)
        self.kick(force=True)
        if eid is None:
            return json.dumps({"ok": True, "duplicate": True, "message": "Already at the front desk."})
        return json.dumps({"ok": True, "id": eid, "message": "Handed to the front desk. The orchestrator decides "
                                                            "whether the user is told; do not message them yourself."})

    def tool_triage(self, args: dict, **kw: Any) -> str:
        if self._automated():
            return json.dumps({"ok": False, "error": "Only the orchestrator's own session triages."})
        key, surface = self._session()
        live = self.desk.live_session() or {}
        in_live = bool(key) and key == live.get("session_key") and surface in ("cli", "tui", "desktop", "acp", "local", "gui")
        try:
            eid = int(args.get("event_id"))
        except (TypeError, ValueError):
            return json.dumps({"ok": False, "error": "event_id must be the escalation number"})
        res = self.desk.triage(eid, str(args.get("decision") or ""), str(args.get("note") or ""),
                               urgent=bool(args.get("urgent")), in_live_session=in_live,
                               viewers_now=self._viewers() if in_live else None)
        return json.dumps(res)

    def tool_verdict(self, args: dict, **kw: Any) -> str:
        args = _approvals.owner_fields(args)
        by = _profile()
        if by != self.orchestrator:
            return json.dumps({"ok": False, "error": (
                f"Only the orchestrator ({self.orchestrator}) gives verdicts; a specialist never approves "
                "itself. File an ask with front_desk_escalate(kind='approval_ask') instead.")})
        try:
            child = getattr(self.ps, "in_delegated_child", None)
            if callable(child) and child():
                return json.dumps({"ok": False, "error": "A delegated sub-agent cannot give verdicts."})
        except Exception:
            pass
        # A kanban worker never gives a verdict, on any ask, and neither does a
        # session started from a worker's terminal (the dispatcher strips TASK from its children, so
        # any HERMES_KANBAN_* variable or a live worker pid among our ancestors counts). Fail closed.
        why = _workerguard.is_worker(getattr(self.desk, "kanban_db", None))
        if why:
            return json.dumps({"ok": False, "error": (
                f"A kanban worker cannot give verdicts ({why}). Park the card on the ASK id; the "
                "orchestrator decides from its own session.")})
        # Not looking like a worker proves nothing. The session has to hold a ticket that only a
        # person typing in it can make (proof.py).
        key, now = self._session()[0], time.time()
        why = "this is a scheduled or automatic run" if self._automated(self._session()[1]) else self.tickets.refusal(key, now)
        if why:
            return json.dumps({"ok": False, "error": (
                f"No verdict: {why}. Verdicts are given from the owner's own chat, within "
                f"{int(self.tickets.ttl_s // 60)} minutes of his last message there. Nothing was recorded.")})
        res = self.desk.verdict(
            str(args.get("ask_id") or ""), str(args.get("verdict") or ""), by=by, proof=self.tickets.record(key, now),
            gate_rule=str(args.get("gate_rule") or ""), note=str(args.get("note") or ""),
            evidence=args.get("evidence"), owner_item=args.get("owner_item"), until=str(args.get("until") or ""),
            # self-approval of a worker's ask only from a session that is not itself a kanban worker
            self_ok=True)
        self.kick(force=True)
        return json.dumps(res)

    def tool_support(self, args: dict, **kw: Any) -> str:
        action = str(args.get("action") or "list")
        if action == "open":
            res = self.desk.support_open(str(args.get("ref") or ""), str(args.get("tier") or ""),
                                         str(args.get("title") or ""))
            self.kick(force=True)
        elif action in ("ack", "resolve"):
            res = self.desk.support_mark(str(args.get("ref") or ""), action, str(args.get("note") or ""))
        else:
            res = {"ok": True, "open": [{k: t[k] for k in ("ref", "tier", "title", "ack_due", "acked_at",
                                                          "resolve_due", "ack_breached_at", "resolve_breached_at")}
                                        for t in self.desk.support_list()]}
        return json.dumps(res)

    def tool_status(self, args: dict, **kw: Any) -> str:
        rep = self.desk.status_report()
        rep["recent"] = [
            {"id": r["id"], "category": r["category"], "status": r["status"], "title": r["title"]}
            for r in self.desk.store.rows()[-10:]
        ]
        return json.dumps(rep)

    # -- /notify
    def cmd_notify(self, raw_args: str = "", **kw: Any) -> str:
        text = (raw_args or "").strip()
        platform = str(kw.get("platform") or "")
        if platform and platform not in LOCAL_SURFACES:  # a chat: only his own phone chat, never somebody else's
            phone = (phone_target(self.settings()) or {}).get("session_key")
            if not phone or kw.get("session_key") != phone:
                return ("/notify works at the computer or in your own chat, the one set as phone.session_key in the settings "
                        "file. Nothing changed.")
        if text.lower() == "standing":
            return self.desk.standing_report()
        m = notify_cmd.SHOW_ASK.match(text)
        if m:
            return self.desk.ask_for_his_eyes("ASK-" + m.group(1).lower())
        try:
            current = settings_mod.load(self.settings_path)
        except Exception as exc:
            return f"Your settings file has a problem, so I changed nothing: {exc}\nFile: {self.settings_path}"
        if text.lower() in ("", "show", "settings", "status"):
            return settings_mod.describe(current) + f"\nFile: {self.settings_path}"
        if text.lower() in ("help", "?"):
            return notify_cmd.HELP
        try:
            new, msg = self._notify_special(text, current)
            if new is None and msg is None:
                new, msg = notify_cmd.apply(text, current)
        except notify_cmd.SettingsError as exc:
            return f"I didn't change anything: {exc}"
        except settings_mod.SettingsError as exc:
            return f"I didn't change anything: {exc}"
        except notify_cmd.Unparsed:
            return notify_cmd.HELP
        if new is not None:
            settings_mod.save(self.settings_path, new)
        return msg

    def _notify_special(self, text: str, current: dict):
        """Corrections, their yes, rule removal and 'answered'. (None, None) = not one of these."""
        store = self.desk.store
        if notify_cmd.YES.match(text):
            pending = store.get("pending_rule")
            if not pending or time.time() - float(pending.get("ts", 0)) > PENDING_RULE_S:
                store.put("pending_rule", None)
                return None, "There's no rule waiting for a yes, so nothing changed."
            new, msg = notify_cmd.save_rule(pending["rule"], current)
            store.put("pending_rule", None)
            return new, msg
        m = notify_cmd.FORGET.match(text)
        if m:
            return notify_cmd.forget_rule(int(m.group(1)), current)
        m = notify_cmd.ANSWERED.match(text)
        if m:
            name = self.desk.mark_answered(m.group(1))
            if not name:
                return None, (f"{m.group(1)!r} isn't in your people list, so there's nothing to mark. "
                              f"Nothing changed.")
            return None, f"Marked {name} as answered. The reply watch starts over from their next message."
        reason = notify_cmd.parse_correction(text)
        if reason is not None:
            today = time.strftime("%Y-%m-%d")
            rule, msg = notify_cmd.propose_rule(self.desk.last_alert(), current, reason, today)
            store.put("pending_rule", {"rule": rule, "ts": time.time()} if rule else None)
            return None, msg
        return None, None


ESCALATE_SCHEMA = {
    "name": "front_desk_escalate",
    "description": ("Hand an escalation to the front desk instead of messaging the user yourself. "
                    "The orchestrator triages it and the user's notification settings decide whether, "
                    "when and where they hear about it. kind='approval_ask' is the one way to ask the "
                    "orchestrator for a yes before you send, spend, spin (deploy/config) or scrub (delete/change "
                    "data): give class, target, title and evidence; the verdict is logged and comes back on your "
                    "card. Do not act on an ask without its verdict."),
    "parameters": {"type": "object", "properties": {
        "kind": {"type": "string", "enum": ["escalation", "approval_ask"],
                 "description": "Default 'escalation'. 'approval_ask' asks the orchestrator for a verdict."},
        "class": {"type": "string", "enum": ["send", "spend", "spin", "scrub", "rules"],
                  "description": "approval_ask only: the class of the action."},
        "target": {"type": "string", "description": "approval_ask only: who or what it touches (screen names)."},
        "preview": {"type": "string", "description": ("approval_ask only: the exact text or command, and nothing else. The "
                                                      "approver reads it. Name files by their full path. Kept in a private file until decided. No secrets.")},
        "evidence": {"type": "array", "items": {"type": "string"},
                     "description": "approval_ask only: proof pointers (card comment, file path, test id)."},
        "card": {"type": "string", "description": "approval_ask only: your card id, so the verdict lands there."},
        "owner_item": {"type": "integer", "description": ("approval_ask only: which owner-only "
                                                          "item it is, if it is on his list.")},
        "category": {"type": "string", "enum": list(CATEGORIES)},
        "title": {"type": "string", "description": "One plain line: what happened and what is needed."},
        "detail": {"type": "string"},
        "ref": {"type": "string", "description": "Card id, job id or thread id, if any."},
        "person": {"type": "string", "description": "A person this is from or about, if any."},
        "key": {"type": "string", "description": "Optional dedupe key; the same key never alerts twice."},
    }, "required": ["title"]},
}
VERDICT_SCHEMA = {
    "name": "front_desk_verdict",
    "description": ("The orchestrator's one verdict on an approval ask (ASK-...), inside your approval rules. "
                    "'approve' or 'refuse' with the rule it rests on; 'forward' for the boss's list (give "
                    "owner_item); 'owner_answer' once he has answered a forward: he sends 'yes ASK-...' or 'no ASK-...' by "
                    "itself, and the desk reads his decision from that message, not from you. A no is final, and he can say it "
                    "after a yes; you can refuse after your own approve too. An ask that fits one of his standing approvals is "
                    "let through before it reaches you. Every "
                    "verdict is a signed row in the approvals ledger and a comment on the asker's card. "
                    "Never approve your own ask."),
    "parameters": {"type": "object", "properties": {
        "ask_id": {"type": "string"},
        "verdict": {"type": "string", "enum": ["approve", "refuse", "forward", "owner_answer"]},
        "gate_rule": {"type": "string", "description": "The rule it rests on, e.g. 'warm replies are pre-approved'."},
        "owner_item": {"type": "integer", "description": "forward: the owner-only item number."},
        "note": {"type": "string"},
        "evidence": {"type": "array", "items": {"type": "string"}},
        "until": {"type": "string", "description": "approve: how long the yes holds. Default 'one execution'."},
    }, "required": ["ask_id", "verdict"]},
}
SUPPORT_SCHEMA = {
    "name": "front_desk_support",
    "description": ("Support promise timers: 15-minute acknowledgement 24/7; 4 business hours (Mon-Sat 9-6) to "
                    "resolve an agent-resolvable ticket; end of next business day for owner-list tickets (those "
                    "also go to the boss now as T2). A missed promise is escalated to the orchestrator. Records "
                    "times only; sends nothing to anyone."),
    "parameters": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["open", "ack", "resolve", "list"]},
        "ref": {"type": "string", "description": "Ticket id (card id or form id)."},
        "tier": {"type": "string", "enum": ["agent", "owner"], "description": "open only."},
        "title": {"type": "string", "description": "open only: one plain line, no message body."},
        "note": {"type": "string"},
    }, "required": ["action"]},
}
TRIAGE_SCHEMA = {
    "name": "front_desk_triage",
    "description": ("Decide a front-desk escalation: 'handled' (you dealt with it; the user is not told) or "
                    "'tell_boss' (the user's settings pick the channel and timing). Deciding never sends "
                    "anything to anyone else and approves nothing. A T2 item takes 'handled' only after the user himself "
                    "sent a message that starts with its number (#12 ...)."),
    "parameters": {"type": "object", "properties": {
        "event_id": {"type": "integer"},
        "decision": {"type": "string", "enum": ["handled", "tell_boss"]},
        "note": {"type": "string", "description": "One line for the log, and for the user if they are told."},
        "urgent": {"type": "boolean", "description": "Tell them now even if the category is digest-level."},
    }, "required": ["event_id", "decision"]},
}
STATUS_SCHEMA = {
    "name": "front_desk_status",
    "description": "Front desk counts, whether the user looks present, and the last ten escalations.",
    "parameters": {"type": "object", "properties": {}},
}


def _cli_setup(parser):
    sub = parser.add_subparsers(dest="front_desk_cmd")
    e = sub.add_parser("escalate", help="Hand an escalation to the front desk (for scripts).")
    e.add_argument("--category", default="other", choices=list(CATEGORIES))
    e.add_argument("--title", required=True)
    e.add_argument("--detail", default="")
    e.add_argument("--ref", default="")
    e.add_argument("--key", default="")
    a = sub.add_parser("ask", help="File an approval ask from a script.")
    a.add_argument("--class", dest="ask_class", required=True, choices=["send", "spend", "spin", "scrub", "rules"])
    a.add_argument("--target", required=True)
    a.add_argument("--title", required=True)
    a.add_argument("--card", default="")
    a.add_argument("--evidence", action="append", default=[])
    a.add_argument("--owner-item", type=int, default=None)
    a.add_argument("--preview-file", default="", help="A file that holds the exact command or text the ask covers, and nothing else.")
    t = sub.add_parser("support", help="Support promise timers: open/ack/resolve/list a ticket.")
    t.add_argument("action", choices=["open", "ack", "resolve", "list"])
    t.add_argument("--ref", default="")
    t.add_argument("--tier", default="agent", choices=["agent", "owner"])
    t.add_argument("--title", default="")
    t.add_argument("--note", default="")
    sub.add_parser("status", help="Show counts and presence.")
    sub.add_parser("settings", help="Show the settings in plain English.")
    sub.add_parser("brief", help="Preview the morning brief now (sends nothing).")
    sub.add_parser("check", help="Run the standing watches now (alerts follow your settings).")


_PLUGIN: Optional[Plugin] = None


def _cli_handler(args):
    p = _PLUGIN
    if p is None:
        print("front-desk is not loaded")
        return 1
    if args.front_desk_cmd == "escalate":
        print(p.tool_escalate({"category": args.category, "title": args.title, "detail": args.detail,
                               "ref": args.ref, "key": args.key}))
    elif args.front_desk_cmd == "ask":
        preview = ""
        if args.preview_file:
            try:
                preview = _approvals.read_regular(Path(args.preview_file).expanduser(), 64 * 1024).decode("utf-8")
            except (OSError, ValueError):
                print(json.dumps({"ok": False, "error": "the preview file can't be read as text; nothing was filed"}))
                return 1
        print(p.tool_escalate({"kind": "approval_ask", "class": args.ask_class, "target": args.target,
                               "title": args.title, "card": args.card, "evidence": args.evidence,
                               "owner_item": args.owner_item, "preview": preview}))
    elif args.front_desk_cmd == "support":
        print(p.tool_support({"action": args.action, "ref": args.ref, "tier": args.tier, "title": args.title,
                              "note": args.note}))
    elif args.front_desk_cmd == "status":
        print(p.tool_status({}))
    elif args.front_desk_cmd == "brief":
        print(p.desk.build_brief())
    elif args.front_desk_cmd == "check":
        print(f"{p.desk.check_now()} new escalation(s) from your standing watches.")
    else:
        print(p.cmd_notify(""))
    return 0


def register(ctx: Any) -> None:
    global _PLUGIN
    p = Plugin(ctx)
    _PLUGIN = p
    ctx.register_hook("pre_llm_call", p.on_pre_llm_call)
    ctx.register_hook("kanban_task_blocked", p.on_kanban_event)
    ctx.register_hook("kanban_task_completed", p.on_kanban_event)
    ctx.register_hook("on_kanban_dispatch_tick", p.on_tick)
    ctx.register_hook("pre_gateway_dispatch", p.on_gateway_message)
    ctx.register_hook("on_steer_drained", p.on_steer)
    ctx.register_hook("pre_api_request", p.on_model_request)
    ctx.register_tool(name="front_desk_escalate", toolset="front_desk", schema=ESCALATE_SCHEMA, handler=p.tool_escalate)
    ctx.register_tool(name="front_desk_triage", toolset="front_desk", schema=TRIAGE_SCHEMA, handler=p.tool_triage)
    ctx.register_tool(name="front_desk_status", toolset="front_desk", schema=STATUS_SCHEMA, handler=p.tool_status)
    ctx.register_tool(name="front_desk_verdict", toolset="front_desk", schema=VERDICT_SCHEMA, handler=p.tool_verdict)
    ctx.register_tool(name="front_desk_support", toolset="front_desk", schema=SUPPORT_SCHEMA, handler=p.tool_support)
    ctx.register_command("notify", p.cmd_notify, description="Notification settings in plain words",
                         args_hint="<what to change>")
    if hasattr(ctx, "register_cli_command"):
        ctx.register_cli_command("front-desk", "Front desk escalations", _cli_setup, _cli_handler)
