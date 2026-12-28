"""T2 hold.

A T2 item pings now, re-pings once at 4 h, then tops every brief until the boss's own words are
quoted on it. Simulated clock, recording deliverer: no network, no real Telegram.
"""
import sqlite3
import unittest

from helpers import PHONE_KEY, DeskCase, at
from front_desk.desk import T2_REPING_S
from front_desk.policy import Event
from front_desk.store import Store


def t2_card(key="kanban:901", title="A209 · OWNER (T2): pick the offer", reason="T2: which offer goes live"):
    return Event(key=key, category="card_needs_input", source="kanban", ref="t_9",
                 title=f"Card t_9 (default) is waiting on a decision: {title}", detail=reason)


class T2Tier(DeskCase):
    def test_tagged_title_or_t2_reason_or_client_escalation_is_t2(self):
        a = self.desk.ingest(t2_card("kanban:1", reason="pick one"))
        b = self.desk.ingest(t2_card("kanban:2", title="A210 · pick a price", reason="T2: price"))
        c = self.desk.ingest(Event(key="x:3", category="client_escalation", title="Client upset", source="tool"))
        for eid in (a, b, c):
            self.assertEqual(self.desk.store.row(eid)["tier"], "T2")

    def test_everything_else_is_untiered_and_unchanged(self):
        d = self.desk.ingest(t2_card("kanban:4", title="A211 · HT2 T20 card", reason="needs a pick"))
        e = self.desk.ingest(Event(key="kanban:5", category="card_done", source="kanban", ref="t_5",
                                   title="Card t_5 (default) is done: A212 · OWNER (T2): x"))
        f = self.desk.ingest(self.ev(key="k6"))
        for eid in (d, e, f):
            self.assertIsNone(self.desk.store.row(eid)["tier"])
        self.assertEqual(self.desk.store.row(f)["status"], "pending")  # orchestrator-first as before

    def test_kanban_escalation_wording_is_not_t2(self):
        # A: keyword sorting refines these to client_escalation; still not T2.
        g = self.desk.ingest(Event(key="kanban:7", category="client_escalation", source="kanban", ref="t_7",
                                   title="Card t_7 (default) crashed: A389 escalation audit", detail="boom"))
        h = self.desk.ingest(t2_card("kanban:8", title="A390 · escalation wording", reason="client escalation copy?"))
        for eid in (g, h):
            row = self.desk.store.row(eid)
            self.assertIsNone(row["tier"])
            self.assertNotEqual(row["decided_by"], "t2")

    def test_real_kanban_events_with_escalation_words_are_untiered(self):
        # Through the real intake: card_failed and card_needs_input whose text says "escalation",
        # no tier tag -> refined to client_escalation by keywords, but tier NULL, not held.
        from front_desk.sources import _kanban_event
        crashed = _kanban_event(41, "t_41", "crashed", {"error": "escalation step died"},
                                "A389 escalation audit", "default", self.cfg)
        blocked = _kanban_event(42, "t_42", "blocked", {"kind": "needs_input", "reason": "client escalation wording?"},
                                "A390 · escalation copy", "default", self.cfg)
        for ev in (crashed, blocked):
            self.assertIsNotNone(ev)
            eid = self.desk.ingest(ev)
            row = self.desk.store.row(eid)
            self.assertIsNone(row["tier"], ev.title)
            self.assertNotEqual(row["decided_by"], "t2")

    def test_non_kanban_client_escalation_is_still_t2(self):
        eid = self.desk.ingest(Event(key="x:43", category="client_escalation", title="Client upset", source="tool"))
        self.assertEqual(self.desk.store.row(eid)["tier"], "T2")

    def test_about_t2_titles_are_not_tagged(self):
        titles = ["A394 · Review: A394 T2 guard", "Sort the T2 items", "A1 · T20 card", "HT2x card"]
        for i, t in enumerate(titles):
            eid = self.desk.ingest(t2_card(f"kanban:2{i}", title=t, reason="needs a pick"))
            self.assertIsNone(self.desk.store.row(eid)["tier"], t)
        for i, t in enumerate(["T2: pick", "T2 · pick", "OWNER (T2): pick"]):
            eid = self.desk.ingest(t2_card(f"kanban:3{i}", title=t, reason="needs a pick"))
            self.assertEqual(self.desk.store.row(eid)["tier"], "T2", t)

    def test_t2_routes_as_interrupt_even_when_settings_say_log(self):
        from helpers import base_settings
        self.cfg = base_settings(levels={"card_needs_input": "log"})
        eid = self.desk.ingest(t2_card())
        row = self.desk.store.row(eid)
        self.assertEqual((row["level"], row["status"], row["decided_by"]), ("interrupt", "notify", "t2"))


class T2Hold(DeskCase):
    def test_ping_reping_once_brief_first_quote_to_close(self):
        self.make_state_db(self.clock() - 3600)  # away: interrupts go to the phone
        eid = self.desk.ingest(t2_card())
        t0 = self.clock()

        self.desk.pump()
        row = self.desk.store.row(eid)
        self.assertEqual(row["notified_at"], t0)
        self.assertEqual(len(self.sent.sent), 1)
        self.assertEqual(len(self.sent.to(PHONE_KEY)), 1)

        self.clock.t = t0 + 3 * 3600 + 59 * 60  # +3h59m
        self.desk.pump()
        self.assertIsNone(self.desk.store.row(eid)["repinged_at"])
        self.assertEqual(len(self.sent.sent), 1)

        self.clock.t = t0 + T2_REPING_S  # +4h
        self.desk.pump()
        self.assertEqual(self.desk.store.row(eid)["repinged_at"], t0 + T2_REPING_S)
        self.assertEqual(len(self.sent.sent), 2)
        self.assertIn("Still open (T2", self.sent.sent[1][0])
        self.assertIn("OWNER (T2)", self.sent.sent[1][0])

        self.clock.t = t0 + 8 * 3600  # +8h: no third ping
        self.desk.pump()
        self.assertEqual(len(self.sent.sent), 2)

        # next morning's brief carries it first, above "Waiting on you"
        self.clock.t = at(7, 31, day=5)
        self.desk.pump()
        self.assertEqual(len(self.sent.sent), 3)
        brief = self.sent.sent[2][0]
        lines = brief.splitlines()
        self.assertIn("Morning brief", lines[0])
        self.assertEqual(lines[1], "Your list (T2, open 1):")
        self.assertTrue(lines[2].startswith(f"- #{eid} "))
        self.assertIn("(open 17h", lines[2])
        row = self.desk.store.row(eid)
        self.assertIsNone(row["answered_at"])  # the brief never closes it

        # triage cannot close it without the boss's words
        res = self.desk.triage(eid, "handled", "done it")
        self.assertFalse(res["ok"])
        self.assertIn("quote", res["error"])
        res = self.desk.triage(eid, "handled", "done it", quote="   ")
        self.assertFalse(res["ok"])
        self.assertIsNone(self.desk.store.row(eid)["answered_at"])
        self.assertIn("Your list (T2, open 1):", self.desk.build_brief())

        res = self.desk.triage(eid, "handled", "He picked", quote="Go with offer A.")
        self.assertTrue(res["ok"])
        row = self.desk.store.row(eid)
        self.assertEqual((row["status"], row["answer_quote"], row["answered_at"]),
                         ("handled", "Go with offer A.", at(7, 31, day=5)))
        self.assertNotIn("Your list", self.desk.build_brief())
        self.assertFalse(self.desk.answer_t2(eid, "again")["ok"])  # answered once only

    def test_unanswered_t2_survives_timeouts_and_digests(self):
        from helpers import base_settings
        self.cfg = base_settings(digest_times=["09:00", "17:00"])
        self.make_state_db(self.clock() - 3600)
        eid = self.desk.ingest(t2_card())
        for h in range(0, 48, 1):
            self.clock.t = at(14) + h * 3600
            self.desk.pump()
        row = self.desk.store.row(eid)
        self.assertIsNone(row["answered_at"])
        self.assertNotEqual(row["status"], "handled")
        self.assertEqual(len(self.desk.open_t2()), 1)
        self.assertIn("Your list (T2, open 1):", self.desk.build_brief())

    def test_quiet_hours_hold_the_first_ping_and_the_brief_sends_it(self):
        self.make_state_db(self.clock() - 3600)
        self.clock.t = at(23)
        eid = self.desk.ingest(t2_card())
        self.desk.pump()
        self.assertEqual(self.sent.sent, [])  # quiet hours still apply
        self.assertIsNone(self.desk.store.row(eid)["notified_at"])
        self.clock.t = at(7, 31, day=5)
        self.desk.pump()
        self.assertTrue(self.sent.sent)
        self.assertIn("Your list (T2, open 1):", self.sent.sent[-1][0])
        self.assertIsNotNone(self.desk.store.row(eid)["notified_at"])

    def test_failed_reping_is_retried_not_lost(self):
        self.make_state_db(self.clock() - 3600)
        eid = self.desk.ingest(t2_card())
        t0 = self.clock()
        self.desk.pump()
        self.sent.accept = False
        self.clock.t = t0 + T2_REPING_S
        self.desk.pump()
        self.assertIsNone(self.desk.store.row(eid)["repinged_at"])
        self.sent.accept = True
        self.clock.advance(60)
        self.desk.pump()
        self.assertIsNotNone(self.desk.store.row(eid)["repinged_at"])

    def test_tell_boss_on_t2_changes_nothing(self):
        eid = self.desk.ingest(t2_card())
        res = self.desk.triage(eid, "tell_boss")
        self.assertTrue(res["ok"])
        self.assertEqual(self.desk.store.row(eid)["status"], "notify")

    def test_answer_t2_refuses_non_t2_and_empty_quote(self):
        eid = self.desk.ingest(self.ev(key="plain"))
        self.assertFalse(self.desk.answer_t2(eid, "words")["ok"])
        t2 = self.desk.ingest(t2_card())
        self.assertFalse(self.desk.answer_t2(t2, "")["ok"])
        self.assertTrue(self.desk.answer_t2(t2, "Yes, ship it.")["ok"])


class T2Migration(unittest.TestCase):
    def test_old_desk_db_gets_nullable_columns(self):
        import os
        import tempfile
        from pathlib import Path
        d = Path(tempfile.mkdtemp(prefix="fd-t2-", dir=os.environ.get("TMPDIR") or None))
        con = sqlite3.connect(d / "desk.db")
        con.execute("CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL UNIQUE, "
                    "category TEXT NOT NULL, level TEXT NOT NULL, override INTEGER NOT NULL DEFAULT 0, "
                    "title TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT '', "
                    "ref TEXT NOT NULL DEFAULT '', person TEXT NOT NULL DEFAULT '', status TEXT NOT NULL, "
                    "decided_by TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, "
                    "woke_at REAL, shown_at REAL, notified_at REAL, channel TEXT NOT NULL DEFAULT '', "
                    "attempts INTEGER NOT NULL DEFAULT 0, briefed_at REAL)")
        con.execute("INSERT INTO events(key,category,level,title,status,created_at) VALUES('old','other','log','x','logged',1)")
        con.commit()
        con.close()
        s = Store(d / "desk.db")
        row = s.row(1)
        for col in ("tier", "repinged_at", "answered_at", "answer_quote"):
            self.assertIsNone(row[col])


class T2ToolSchema(unittest.TestCase):
    def test_triage_schema_has_quote(self):
        import importlib.util
        import sys
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        spec = importlib.util.spec_from_file_location("front_desk_plugin_h94", root / "__init__.py",
                                                      submodule_search_locations=[str(root)])
        mod = importlib.util.module_from_spec(spec)
        sys.modules["front_desk_plugin_h94"] = mod
        try:
            spec.loader.exec_module(mod)
        except Exception as exc:  # the plugin module may need Hermes; fall back to a text check
            src = (root / "__init__.py").read_text()
            self.assertIn('"quote": {"type": "string"', src, exc)
            return
        self.assertIn("quote", mod.TRIAGE_SCHEMA["parameters"]["properties"])


if __name__ == "__main__":
    unittest.main()
