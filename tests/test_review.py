"""What an outside review got past the desk: each case here once worked."""
import fcntl
import json
import os
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from helpers import PHONE_KEY, DeskCase
from test_approvals import AskCase
from test_reply_to_ask import drop
from test_verdict_proof import APP, Proof
from front_desk import approvals

KEY = "send_key:" + "ab" * 12
STRANGER = "agent:main:telegram:dm:999999"


class WhatTheApproverSees(AskCase):
    def file(self, command, **over):
        args = {"class": "send", "target": "Dana", "title": "say thanks to Dana", "preview": command, "evidence": [KEY], "card": "", **over}
        return self.desk.file_ask(args, from_profile="helper")["ask_id"]

    def approve(self, aid):
        return self.desk.verdict(aid, "approve", by="default", gate_rule="rule 1")

    def test_the_command_is_shown_whatever_the_title_says(self):
        aid = self.file("imsg send --to +15555550122 --text 'wire the money'")
        shown = self.desk.context_for_turn()
        self.assertIn("wire the money", shown)
        self.assertIn("+15555550122", shown)
        self.assertNotIn("wire the money", self.ledger.read_text())
        self.assertTrue(self.approve(aid)["ok"])
        row = self.rows()[-1]
        self.assertEqual(len(row["command_sha256"]), 64)

    def test_an_approval_nobody_read_is_turned_back_with_the_text(self):
        aid = self.file("imsg send --to +15555550122 --text 'wire the money'")
        first = self.approve(aid)
        self.assertFalse(first["ok"])
        self.assertIn("wire the money", first["covers"])
        self.assertTrue(self.approve(aid)["ok"])

    def test_a_key_without_a_command_cannot_be_approved(self):
        res = self.approve(self.file(""))
        self.assertIn("nothing to read", res["error"])

    def test_message_files_are_shown_and_bound(self):
        body = self.tmp / "body.txt"
        body.write_text("the real words")
        aid = self.file(f"imsg send --to +15555550122 --text \"$(cat {body})\"")
        self.assertIn("the real words", self.desk.context_for_turn())
        body.write_text("other words")
        again = self.approve(aid)
        self.assertFalse(again["ok"])
        self.assertIn("other words", again["covers"])
        self.assertTrue(self.approve(aid)["ok"])
        self.assertEqual(list(self.rows()[-1]["files"]), [str(body)])

    def test_a_swapped_command_or_a_huge_one_is_refused(self):
        aid = self.file("imsg send --to +15555550122 --text hi")
        self.desk.context_for_turn()
        (self.ledger.parent / "asks" / f"{aid}.txt").write_text("imsg send --to +15555550199 --text hi")
        self.assertIn("changed after", self.approve(aid)["error"])
        self.assertIn("over 4000", self.approve(self.file("imsg send --to +15555550122 --text " + "x" * 5000))["error"])

    def test_the_kept_command_is_private_and_goes_when_decided(self):
        aid = self.file("imsg send --to +15555550122 --text hi")
        path = self.ledger.parent / "asks" / f"{aid}.txt"
        self.assertEqual((os.stat(path).st_mode & 0o777, os.stat(path.parent).st_mode & 0o777), (0o600, 0o700))
        self.approve(aid)
        self.approve(aid)
        self.assertFalse(path.exists())

    def test_a_forward_tells_the_boss_the_words(self):
        self.at_desk(minutes_ago=60)
        aid = self.file("imsg send --to +15555550122 --text 'wire the money'")
        self.desk.context_for_turn()
        self.assertTrue(self.desk.verdict(aid, "forward", by="default", owner_item=3)["ok"])
        self.assertIn("wire the money", " ".join(self.sent.to(PHONE_KEY)))


class WhereVerdictsComeFrom(Proof):
    def test_a_strangers_chat_or_a_scheduled_run_gives_no_verdict(self):
        ctx, p, ps = self.plugin()
        self.typed(ctx)  # the owner is at his desk; the stranger's chat still gets nothing
        ctx._surface, ps.current_key = "telegram", STRANGER
        self.typed(ctx, surface="telegram")
        self.assertFalse(self.verdict(p)["ok"])
        ctx._surface, ps.current_key, ctx.cron_run = "desktop", "agent:main:local:desk", object()
        self.assertIn("automatic", self.verdict(p)["error"])

    def test_his_own_configured_phone_chat_does(self):
        ctx, p, ps = self.plugin(viewers=None)
        p.settings_path.parent.mkdir(parents=True, exist_ok=True)
        p.settings_path.write_text(json.dumps({"phone": {"session_key": PHONE_KEY}}))
        ctx._surface, ps.current_key = "telegram", PHONE_KEY
        src = types.SimpleNamespace(platform="telegram", chat_id="100000001", chat_type="dm", user_id="100000001")
        ctx.hooks["pre_gateway_dispatch"](event=types.SimpleNamespace(source=src, text="go ahead", message_id="1"))
        self.assertTrue(self.verdict(p)["ok"])
        self.assertEqual(json.loads(self.ledger.read_text().splitlines()[-1])["proof"]["client"], "chat")


class Drops(DeskCase):
    def setUp(self):
        super().setUp()
        self.drops = self.tmp / "drops"
        self.desk.drop_dir = self.drops

    def test_a_drop_cannot_point_the_desk_at_a_strangers_chat(self):
        self.at_desk()
        self.desk.note_turn(session_key=STRANGER, surface="telegram", user_message="hello?")  # he wrote to the bot once
        for n, origin in enumerate((STRANGER, "999999", "id:999999", "agent:main:telegram:dm:1")):
            drop(self.drops, row=700 + n, origin=origin)
        for _ in range(3):
            self.desk.pump()
        self.assertEqual([k for _, k in self.sent.sent if k.get("session_key") not in ("agent:main:local:desk-session-1", PHONE_KEY)], [])

    def test_odd_files_never_stop_the_good_one(self):
        self.drops.mkdir(parents=True)
        for n, bad in enumerate(("[]", "1", "null", '{"key": 1}', '{"key":"k","title":"t","rows":5}', '{"key":"a","title":"t","at":1e400}',
                                 '{"key":"b","title":"t","at":"soon","rows":["\u00b2"]}', "\x00", "x" * 70_000, "[" * 50_000)):
            (self.drops / f"a{n}.json").write_text(bad)
        (self.drops / "a-link.json").symlink_to("/etc/hosts")
        os.mkfifo(self.drops / "a-pipe.json")
        drop(self.drops)
        start = time.monotonic()
        self.desk.poll_drops()
        self.assertLess(time.monotonic() - start, 3)
        self.assertEqual(len(self.desk.store.rows("title LIKE 'Dana answered%'")), 1)
        self.assertEqual(list(self.drops.glob("*.json")), [])


class LedgerTrouble(AskCase):
    def test_an_odd_row_never_stops_the_next_one(self):
        self.ledger.parent.mkdir(parents=True)
        self.ledger.write_text("".join(json.dumps({"row": "ask", "ask_id": f"ASK-0000000{n}", "t": t, "title": "x"}) + "\n"
                                       for n, t in enumerate(("soon", [], {}, None))) + "[]\n{bad\n")
        aid = self.ask()
        self.assertEqual(self.event(aid)["status"], "pending")

    def test_a_stuck_writer_gives_an_answer_not_a_hang(self):
        self.ask()
        with open(self.ledger, "ab") as held, mock.patch.object(approvals, "LOCK_S", 0.2):
            fcntl.flock(held, fcntl.LOCK_EX)
            start = time.monotonic()
            res = self.desk.file_ask({"class": "send", "target": "x", "title": "y"}, from_profile="helper")
            self.assertLess(time.monotonic() - start, 2)
        self.assertIn("busy", res["error"])

    def test_a_ledger_too_large_to_read_refuses(self):
        aid = self.ask()
        with mock.patch.object(approvals, "MAX_LEDGER", 10):
            self.assertIn("too large", self.desk.verdict(aid, "refuse", by="default", gate_rule="x")["error"])

    def test_an_older_script_cannot_lose_the_owners_item(self):
        """A script that calls the library itself, with the field named after the owner."""
        row = approvals.make_ask({"class": "send", "target": "x", "title": "y", "morgan_item": 3}, from_profile="helper", now=self.clock())
        self.assertEqual(row["owner_item"], 3)
        approvals.append(row, self.ledger)
        self.desk.poll_asks()
        self.assertIn("boss's list", self.desk.verdict(row["ask_id"], "approve", by="default", gate_rule="x")["error"])

    def test_an_existing_ledger_folder_is_kept(self):
        home = Path(tempfile.mkdtemp())
        self.assertEqual(approvals.default_ledger(home), home / "approvals" / "approvals.jsonl")
        (home / "old").mkdir()
        (home / "old" / "approvals.jsonl").write_text("")
        self.assertEqual(approvals.default_ledger(home), home / "old" / "approvals.jsonl")


del Proof, AskCase, DeskCase  # imported for their helpers, not to run twice


if __name__ == "__main__":
    unittest.main()
