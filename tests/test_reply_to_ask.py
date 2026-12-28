"""a reply to a question we are waiting on reaches the asker and the boss at once."""
import json
import sqlite3
import unittest

from helpers import DESK_KEY, PHONE_KEY, DeskCase, at, base_settings

from front_desk import sources
from front_desk.desk import Desk
from front_desk.store import Store

ASKER = "agent:main:local:asking-session"


def drop(dir_, row=100500, origin=ASKER, words="YES"):
    dir_.mkdir(parents=True, exist_ok=True)
    ev = {"key": f"reply_to_ask:9:{row}", "category": "reply_to_ask", "source": "waiting_slip",
          "title": f'Dana answered ASK{row - 1} (row {row}): "{words}"', "detail": "We asked: ok to install?",
          "ref": "", "person": "Dana", "origin": origin, "rows": [row]}
    (dir_ / f"reply-9-{row}.json").write_text(json.dumps(ev))


def board(path, rows):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE tasks (id TEXT, title TEXT, assignee TEXT, created_by TEXT, body TEXT, status TEXT)")
    con.execute("CREATE TABLE task_events (id INTEGER PRIMARY KEY, task_id TEXT, run_id INT, kind TEXT, "
                "payload TEXT, created_at REAL)")
    for eid, tid, title, body, summary in rows:
        con.execute("INSERT INTO tasks VALUES (?,?,?,?,?,?)", (tid, title, "default", "responder", body, "done"))
        con.execute("INSERT INTO task_events VALUES (?,?,?,?,?,?)",
                    (eid, tid, 1, "completed", json.dumps({"summary": summary}), at(14)))
    con.commit()
    con.close()


class ReplyToAsk(DeskCase):
    def setUp(self):
        super().setUp()
        self.drops = self.tmp / "drops"
        self.kdb = self.tmp / "kanban.db"
        board(self.kdb, [])
        self.desk = Desk(store=Store(self.tmp / "desk.db"), settings=lambda: self.cfg, deliver=self.sent,
                         state_db=self.state_db, clock=self.clock, drop_dir=self.drops, kanban_db=self.kdb)
        self.desk.poll()  # first poll only takes the board's high-water mark
        self.desk._remember_key(ASKER, self.clock() - 60)  # one of the boss's own chats

    def test_present_boss_is_told_in_session_on_the_first_pass_without_triage(self):
        self.at_desk()
        drop(self.drops)
        self.desk.pump()
        told = self.sent.to(DESK_KEY)
        self.assertEqual(len(told), 1)
        self.assertIn('"YES"', told[0])
        row = self.desk.store.rows("category='reply_to_ask'")[0]
        self.assertEqual((row["status"], row["decided_by"], row["channel"]), ("delivered", "direct", "in_session"))
        self.assertEqual(list(self.drops.glob("*.json")), [])  # consumed
        self.assertEqual(len(self.sent.to(ASKER)), 1)  # the asking session hears too
        self.assertEqual(self.sent.to(PHONE_KEY), [])

    def test_asker_who_is_the_live_session_is_told_once_not_twice(self):
        self.desk.note_turn(session_key=ASKER, surface="gui", user_message="hi")
        self.make_state_db(self.clock() - 60)
        drop(self.drops)
        self.desk.pump()
        self.assertEqual(len(self.sent.to(ASKER)), 1)

    def test_real_route_key_asker_who_is_live_is_told_once(self):
        key = "agent:main:local:dm:20261126_153119_13eee9"
        self.desk.note_turn(session_key=key, surface="gui", user_message="hi")
        self.make_state_db(self.clock() - 60)
        drop(self.drops, origin=key)
        self.desk.pump()
        self.assertEqual(len(self.sent.to(key)), 1)
        self.assertEqual(self.sent.to(PHONE_KEY), [])

    def test_bare_session_id_resolves_to_the_live_route_key_told_once(self):
        key = "agent:main:local:dm:20261126_153119_13eee9"
        self.desk.note_turn(session_key=key, surface="gui", user_message="hi")
        self.make_state_db(self.clock() - 60)
        drop(self.drops, origin="id:20261126_153119_13eee9")
        self.desk.pump()
        self.assertEqual(len(self.sent.to(key)), 1)
        self.assertEqual(self.sent.to("id:20261126_153119_13eee9"), [])
        self.assertEqual(self.sent.to("20261126_153119_13eee9"), [])

    def test_bare_id_of_another_seen_session_is_told_on_its_route_key(self):
        other = "agent:main:local:dm:20261126_090000_aaaaaa"
        self.desk.note_turn(session_key=other, surface="gui", user_message="earlier")
        self.at_desk()  # the boss moves to the desk session after asking elsewhere
        drop(self.drops, origin="20261126_090000_aaaaaa")
        self.desk.pump()
        self.assertEqual(len(self.sent.to(DESK_KEY)), 1)
        self.assertEqual(len(self.sent.to(other)), 1)
        self.assertEqual(self.sent.to("20261126_090000_aaaaaa"), [])

    def test_unknown_bare_id_is_never_injected_blind(self):
        self.at_desk()
        drop(self.drops, origin="id:local-deadbeef")
        self.desk.pump()
        self.assertEqual(len(self.sent.to(DESK_KEY)), 1)
        self.assertEqual([t for t in self.sent.sent if "deadbeef" in str(t)], [])

    def test_away_boss_gets_the_phone_ping_and_the_asker_still_hears(self):
        self.make_state_db(self.clock() - 3600)
        drop(self.drops)
        self.desk.pump()
        self.assertEqual(len(self.sent.to(PHONE_KEY)), 1)
        self.assertEqual(len(self.sent.to(ASKER)), 1)
        # and the live session sees it on its next turn
        self.desk.note_turn(session_key=DESK_KEY, surface="desktop", user_message="back")
        self.assertIn("Dana answered", self.desk.context_for_turn())

    def test_quiet_hours_hold_the_phone_ping(self):
        self.clock.t = at(23)
        self.make_state_db(self.clock() - 3600)
        drop(self.drops)
        self.desk.pump()
        self.assertEqual(self.sent.to(PHONE_KEY), [])
        self.assertEqual(self.desk.store.rows("category='reply_to_ask'")[0]["status"], "digest")

    def test_same_reply_dropped_twice_alerts_once(self):
        self.at_desk()
        drop(self.drops)
        self.desk.pump()
        drop(self.drops)
        self.desk.pump()
        self.assertEqual(len(self.sent.to(DESK_KEY)), 1)

    def test_the_later_card_done_for_the_same_reply_never_pings_again(self):
        self.at_desk()
        drop(self.drops, row=100500)
        self.desk.pump()
        n = len(self.sent.sent)
        con = sqlite3.connect(self.kdb)
        con.execute("INSERT INTO tasks VALUES ('t_9','A9 · Dana: \"YES\" (100500) answers','default','x',"
                    "'rows up to 100500','done')")
        con.execute("INSERT INTO task_events VALUES (99,'t_9',1,'completed','{\"summary\":\"recorded\"}',0)")
        con.execute("INSERT INTO tasks VALUES ('t_8','Unrelated card','default','x','rows up to 777','done')")
        con.execute("INSERT INTO task_events VALUES (100,'t_8',1,'completed','{}',0)")
        con.commit()
        con.close()
        self.cfg = base_settings(levels={"card_done": "interrupt"})  # even an interrupt-level card_done
        self.desk.pump()
        dup = [r for r in self.desk.store.rows("source='kanban'") if r["ref"] == "t_9"][0]
        self.assertEqual((dup["status"], dup["decided_by"]), ("logged", "reply_to_ask"))
        self.assertIn("already told", dup["note"])
        other = [r for r in self.desk.store.rows("source='kanban'") if r["ref"] == "t_8"][0]
        self.assertNotEqual(other["status"], "logged")
        self.assertEqual(len(self.sent.sent) - n, 1)  # only the unrelated card woke the orchestrator

    def test_a_drop_found_hours_late_is_a_note_not_a_ping(self):
        self.make_state_db(self.clock() - 3600)  # away
        drop(self.drops)
        f = next(self.drops.glob("*.json"))
        d = json.loads(f.read_text()); d["at"] = self.clock() - 7 * 3600; f.write_text(json.dumps(d))
        self.desk.pump()
        self.assertEqual(self.sent.to(PHONE_KEY), [])
        self.assertEqual(self.desk.store.rows("category='reply_to_ask'")[0]["status"], "logged")
        self.desk.note_turn(session_key=DESK_KEY, surface="desktop", user_message="back")
        self.assertIn("Dana answered", self.desk.context_for_turn())

    def test_a_bad_drop_file_is_set_aside(self):
        self.drops.mkdir(parents=True)
        (self.drops / "reply-x.json").write_text("{not json")
        drop(self.drops)
        self.assertEqual(self.desk.poll_drops(), 1)
        self.assertTrue((self.drops / "reply-x.bad").exists())


class Drops(unittest.TestCase):
    def test_no_dir_is_no_events(self):
        self.assertEqual(sources.poll_drops(None), [])


if __name__ == "__main__":
    unittest.main()
