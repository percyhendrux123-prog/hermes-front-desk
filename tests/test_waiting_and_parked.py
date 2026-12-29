""""Waiting on you" lists only cards whose reason names the boss as the actor (the rest are
counted as Parked), and one card_done per card per 10 minutes. Synthetic names only."""
import json
import sqlite3
import unittest

from helpers import DESK_KEY, at, base_settings
from test_rhythm import HOUR, RhythmCase, board_db
from front_desk import sources
from front_desk.desk import DONE_DEDUPE_S


class BossActorRule(unittest.TestCase):
    def test_reasons_that_name_the_boss_as_actor(self):
        for r in ["AXL/1 A212 · BLOCKED · NEED morgan:decide", "Morgan: pick the cover",
                  "morgan, which one?", "Morgan (from his phone) has to sign", "Waiting on Morgan for the go",
                  "waits on morgan", "Morgan must approve the price", "Morgan to choose a date",
                  "Needs Morgan's click on the Stripe page", "Morgan's yes", "Morgan's answer", "Morgan's go",
                  "Staged. Morgan: (1) double-click the switch", "Installed but old code runs. Morgan: paste it"]:
            self.assertTrue(sources.waits_on_boss("needs_input", r, ("Morgan",)), r)
            self.assertTrue(sources.waits_on_boss("capability", r, ("Morgan",)), r)

    def test_reasons_that_wait_on_someone_else(self):
        for r in ["Waiting on Dana to reply", "Held by the orchestrator until the restart", "env: missing CLI on this host",
                  "initial_status", "", None, "Told Morgan already; waiting on the vendor", "AXL/1 · NEED none:none",
                  "Sent to Morgan: the vendor still has to sign"]:
            self.assertFalse(sources.waits_on_boss("needs_input", r, ("Morgan",)), r)

    def test_only_needs_input_or_capability_count(self):
        for kind in (None, "", "dependency", "transient"):
            self.assertFalse(sources.waits_on_boss(kind, "NEED morgan:decide", ("Morgan",)), kind)


class WaitingAndParked(RhythmCase):
    def setUp(self):
        super().setUp()
        self.desk.boss_names = ("Morgan",)

    def block(self, *args, **kw):
        kw.setdefault("reason", "NEED morgan:decide pick one")
        super().block(*args, **kw)

    def test_without_names_every_card_blocked_on_a_person_is_listed(self):
        self.desk.boss_names = ()
        self.block("t_w1", "Which color", hours_ago=1, reason="which color?")
        self.block("t_w2", "Ask parked", hours_ago=1, reason="ASK-0123abcd: awaiting a verdict")
        self.block("t_w3", "Parent", hours_ago=1, kind="dependency", reason="needs t_w1")
        waiting, parked = self.desk.blocked_split()
        self.assertEqual(([c["task_id"] for c in waiting], parked), (["t_w1"], 2))

    def test_split_and_brief_line(self):
        self.clock.t = at(6, 0)
        self.desk.pump()
        self.block("t_w1", "A212 · Pick launch", hours_ago=3)                       # NEED morgan:decide
        self.block("t_w2", "A368 · Price", hours_ago=2, kind="capability", reason="Morgan must approve")
        self.block("t_p1", "A254 · Dana", hours_ago=2, reason="Waiting on Dana")
        self.block("t_p2", "A261 · Held", hours_ago=2, reason="Held by the orchestrator")
        self.block("t_p3", "A234 · Env", hours_ago=2, kind="capability", reason="env: no CLI on this host")
        self.block("t_p4", "A207 · Timed hold", hours_ago=9, kind=None)               # created blocked
        self.block("t_p5", "A103 · Parent", hours_ago=1, kind="dependency", reason="Morgan to pick first")
        waiting, parked = sources.blocked_split(self.board, ("Morgan",))
        self.assertEqual({c["task_id"] for c in waiting}, {"t_w1", "t_w2"})
        self.assertEqual(parked, 5)
        brief = self.desk.build_brief(rows=[], handled=[])
        self.assertIn("Waiting on you (2):", brief)
        self.assertIn("Parked: 5 cards blocked on agents, holds or other people (board)", brief)
        for code in ("A254", "A261", "A234", "A207", "A103"):
            self.assertNotIn(code, brief)

    def test_no_parked_line_when_nothing_is_parked(self):
        self.block("t_w1", "A212 · Pick launch", hours_ago=3)
        self.assertNotIn("Parked", self.desk.build_brief(rows=[], handled=[]))

    def test_one_parked_is_singular(self):
        self.block("t_p4", "A207 · Timed hold", hours_ago=9, kind=None)
        brief = self.desk.build_brief(rows=[], handled=[])
        self.assertIn("No cards are waiting on you.", brief)
        self.assertIn("Parked: 1 card blocked on", brief)


class OneCardDonePerCard(RhythmCase):
    def finish(self, task_id, kind, summary="done"):
        board_db(self.board, [(task_id, "A200 · Ship it", "done", "worker-profile",
                               [(kind, {"summary": summary}, self.clock())])])

    def setUp(self):
        super().setUp()
        self.cfg = base_settings(levels={"card_done": "interrupt"}, digest_times=[])
        self.clock.t = at(7, 0)
        self.desk.pump()

    def test_review_then_done_inside_10_min_tells_once(self):
        self.at_desk()
        self.finish("t_x", "review_requested")
        self.desk.pump()
        self.clock.advance(25)
        self.finish("t_x", "completed")
        self.desk.pump()
        rows = self.desk.store.rows("ref='t_x'")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1]["status"], "logged")
        self.assertEqual(rows[1]["note"], f"dup of #{rows[0]['id']}")
        self.assertEqual(len([t for t in self.sent.to(DESK_KEY) if "t_x" in t]), 1)

    def test_same_poll_pair_tells_once(self):
        self.at_desk()
        self.finish("t_x", "review_requested")
        self.finish("t_x", "completed")
        self.desk.pump()
        self.assertEqual([r["status"] == "logged" for r in self.desk.store.rows("ref='t_x'")], [False, True])

    def test_review_then_done_over_10_min_apart_tells_both(self):
        self.at_desk()
        self.finish("t_x", "review_requested")
        self.desk.pump()
        self.clock.advance(DONE_DEDUPE_S + 60)
        self.at_desk()
        self.finish("t_x", "completed")
        self.desk.pump()
        rows = self.desk.store.rows("ref='t_x'")
        self.assertEqual(len(rows), 2)
        self.assertNotIn("dup of", rows[1]["note"])
        self.assertNotEqual(rows[1]["status"], "logged")
        told = [t for t in self.sent.to(DESK_KEY) if "Card t_x" in t and "is done" in t]
        self.assertTrue(told)  # the later done still reaches the orchestrator

    def test_other_cards_are_not_dups(self):
        self.finish("t_x", "completed")
        self.finish("t_y", "completed")
        self.desk.pump()
        self.assertEqual([r["note"] for r in self.desk.store.rows("category='card_done'")], ["", ""])


if __name__ == "__main__":
    unittest.main()
