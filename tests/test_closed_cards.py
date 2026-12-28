"""the T2 re-ping reads the card's live board status first. Done/archived cards are cleared
(no re-ping, off the boss's list); every other status, a missing card, or an unreadable board re-pings
as before. Simulated clock, recording deliverer: no network, nothing sent anywhere.
"""
import sqlite3
import unittest

from helpers import DeskCase
from front_desk.desk import T2_REPING_S
from front_desk.policy import Event

OPEN_STATUSES = ("blocked", "running", "ready", "todo", "triage", "scheduled", "review")


class T2LiveStatus(DeskCase):
    def setUp(self):
        super().setUp()
        self.make_state_db(self.clock() - 3600)  # away: interrupts go to the phone
        self.kdb = self.tmp / "kanban.db"
        con = sqlite3.connect(self.kdb)
        con.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, status TEXT)")
        con.commit()
        con.close()
        self.desk.kanban_db = self.kdb

    def card(self, task_id, status):
        con = sqlite3.connect(self.kdb)
        if status is not None:
            con.execute("INSERT OR REPLACE INTO tasks VALUES (?, ?)", (task_id, status))
        con.commit()
        con.close()

    def due_t2(self, task_id, status):
        """A T2 kanban item first-pinged 4h ago, card at ``status`` now (None = not on the board)."""
        self.card(task_id, status)
        eid = self.desk.ingest(Event(key=f"kanban:{task_id}", category="card_needs_input", source="kanban",
                                     ref=task_id, title=f"Card {task_id} (default) is waiting on a decision: "
                                                        f"A109 · OWNER (T2): pick", detail="T2: pick"))
        self.desk.deliver_due()
        self.assertIsNotNone(self.desk.store.row(eid)["notified_at"])
        self.clock.advance(T2_REPING_S)
        self.sent.sent.clear()
        return eid

    def assert_cleared(self, eid, status):
        self.assertEqual(self.desk.reping_t2(), 0)
        self.assertEqual(self.sent.sent, [])
        row = self.desk.store.row(eid)
        self.assertIsNone(row["repinged_at"])
        self.assertIsNotNone(row["answered_at"])
        self.assertIsNone(row["answer_quote"])  # not the boss's words
        self.assertEqual(row["status"], "handled")
        self.assertEqual(row["decided_by"], f"card_{status}")
        self.assertNotIn(eid, [r["id"] for r in self.desk.open_t2()])
        self.assertNotIn("Your list (T2", self.desk.build_brief())
        self.clock.advance(T2_REPING_S)  # never comes back
        self.assertEqual(self.desk.reping_t2(), 0)
        self.assertEqual(self.sent.sent, [])

    def assert_repinged(self, eid):
        self.assertEqual(self.desk.reping_t2(), 1)
        self.assertEqual(len(self.sent.sent), 1)
        self.assertIn("Still open (T2", self.sent.sent[0][0])
        row = self.desk.store.row(eid)
        self.assertIsNotNone(row["repinged_at"])
        self.assertIsNone(row["answered_at"])

    def test_done_card_is_cleared_not_repinged(self):
        self.assert_cleared(self.due_t2("t_done", "done"), "done")

    def test_archived_card_is_cleared_not_repinged(self):
        self.assert_cleared(self.due_t2("t_arch", "archived"), "archived")

    def test_blocked_card_still_repings(self):
        self.assert_repinged(self.due_t2("t_blk", "blocked"))

    def test_every_open_status_still_repings(self):
        t0 = self.clock()
        for st in OPEN_STATUSES:
            with self.subTest(status=st):
                self.clock.t = t0  # each card pinged at 14:00, due 18:00 (outside quiet hours)
                self.sent.sent.clear()
                self.assert_repinged(self.due_t2(f"t_{st}", st))

    def test_card_missing_from_board_still_repings(self):
        self.assert_repinged(self.due_t2("t_gone", None))

    def test_unreadable_board_fails_open(self):
        eid = self.due_t2("t_x", "done")
        self.desk.kanban_db = self.tmp / "no-such-board.db"
        self.assert_repinged(eid)

    def test_card_closed_after_repinged_leaves_the_boss_list(self):
        eid = self.due_t2("t_late", "blocked")
        self.assert_repinged(eid)
        self.card("t_late", "done")
        self.desk.reping_t2()
        self.assertEqual(self.desk.store.row(eid)["decided_by"], "card_done")
        self.assertEqual(self.desk.open_t2(), [])

    def test_quoted_answer_is_not_overwritten(self):
        eid = self.due_t2("t_q", "blocked")
        self.says(f"#{eid} Go with B.")
        self.assertTrue(self.desk.answer_t2(eid)["ok"])
        self.card("t_q", "done")
        self.desk.reping_t2()
        row = self.desk.store.row(eid)
        self.assertEqual(row["decided_by"], "owner_quote")
        self.assertEqual(row["answer_quote"], f"#{eid} Go with B.")

    def test_non_kanban_t2_untouched_by_board(self):
        self.card("t_1", "done")
        eid = self.desk.ingest(Event(key="tool:1", category="client_escalation", source="tool", ref="t_1",
                                     title="T3 · responder · send failed"))
        self.desk.deliver_due()
        self.clock.advance(T2_REPING_S)
        self.sent.sent.clear()
        self.assert_repinged(eid)


if __name__ == "__main__":
    unittest.main()
