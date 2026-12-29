"""(build): one approval-ask path, the orchestrator's verdict tool and ledger, support timers.

Simulated clock, recording deliverer, fake board, temp ledger: no network, no real Kanban, no Telegram.
"""
import json
import os
import stat
import unittest
from unittest import mock
from datetime import datetime
from zoneinfo import ZoneInfo

from helpers import DESK_KEY, PHONE_KEY, DeskCase, TZ, at
from front_desk import approvals, support
from front_desk.desk import Board
from front_desk.store import Store
from front_desk.desk import Desk


class FakeBoard(Board):
    def __init__(self):
        self.comments, self.unblocked = [], []

    def ensure_card(self, watch):
        return None

    def comment(self, card_id, body):
        self.comments.append((card_id, body))

    def unblock(self, card_id):
        self.unblocked.append(card_id)
        return True


class AskCase(DeskCase):
    def setUp(self):
        super().setUp()
        self.ledger = self.tmp / "ledger" / "approvals.jsonl"
        self.board = FakeBoard()
        self.desk = Desk(store=Store(self.tmp / "desk.db"), settings=lambda: self.cfg, deliver=self.sent,
                         state_db=self.state_db, clock=self.clock, board=self.board, ledger=self.ledger)
        self.hears(self.desk)

    def ask(self, frm="helper", **over):
        args = {"class": "send", "target": "@warmlead", "title": "Reply to a warm DM with the price link",
                "preview": "Hi there, here is the link", "card": "t_abc123", "evidence": ["card t_abc123 comment 3"]}
        args.update(over)
        res = self.desk.file_ask(args, from_profile=frm)
        self.assertTrue(res["ok"], res)
        self.desk._ask_text(res["ask_id"])  # the approver's turn shows what the ask covers
        return res["ask_id"]

    def rows(self):
        return [json.loads(x) for x in self.ledger.read_text().splitlines()]

    def event(self, aid):
        return self.desk.store.rows("key=?", (f"ask:{aid}",))[0]


class Ledger(AskCase):
    def test_ask_is_one_owner_only_row_without_the_body(self):
        aid = self.ask()
        self.assertRegex(aid, r"^ASK-[0-9a-f]{8}$")
        self.assertEqual(stat.S_IMODE(os.stat(self.ledger).st_mode), 0o600)
        (row,) = self.rows()
        self.assertEqual((row["row"], row["from"], row["class"], row["card"]), ("ask", "helper", "send", "t_abc123"))
        self.assertNotIn("here is the link", self.ledger.read_text())
        self.assertEqual(len(row["preview_sha256"]), 64)
        ev = self.event(aid)
        self.assertEqual((ev["status"], ev["source"], ev["level"], ev["category"]),
                         ("pending", "approval_ask", "interrupt", "approval"))

    def test_bad_asks_are_refused_and_not_logged(self):
        for over in ({"class": "launch"}, {"target": ""}, {"title": ""}, {"owner_item": 100}):
            res = self.desk.file_ask({"class": "send", "target": "x", "title": "y", **over}, from_profile="helper")
            self.assertFalse(res["ok"], over)
        self.assertFalse(self.ledger.exists())

    def test_append_only_existing_rows_never_rewritten(self):
        a = self.ask()
        first = self.ledger.read_bytes()
        self.desk.verdict(a, "approve", by="default", gate_rule="v3 own rule: warm DM reply")
        self.assertTrue(self.ledger.read_bytes().startswith(first))


class Verdicts(AskCase):
    def test_approve_logs_closes_comments_and_unblocks_without_telling_the_boss(self):
        aid = self.ask()
        res = self.desk.verdict(aid, "approve", by="default", gate_rule="v3 own rule: warm DM reply")
        self.assertTrue(res["ok"], res)
        v = self.rows()[-1]
        self.assertEqual((v["row"], v["verdict"], v["by"], v["until"]), ("verdict", "approve", "default", "one execution"))
        ev = self.event(aid)
        self.assertEqual((ev["status"], ev["decided_by"]), ("handled", "orchestrator_verdict"))
        self.assertIsNotNone(ev["briefed_at"])          # never carried into the boss's brief
        self.assertEqual(self.desk.handled_floor(), [])
        self.assertEqual(self.board.unblocked, ["t_abc123"])
        self.assertIn("APPROVE", self.board.comments[-1][1])
        self.desk.pump()
        self.assertEqual(self.sent.to(PHONE_KEY), [])

    def test_refuse_is_recorded_and_unblocks(self):
        aid = self.ask()
        res = self.desk.verdict(aid, "refuse", by="default", gate_rule="rule 3: cold first contact",
                                note="never messaged us")
        self.assertTrue(res["ok"])
        self.assertEqual(self.rows()[-1]["verdict"], "refuse")
        self.assertEqual(self.board.unblocked, ["t_abc123"])

    def test_hard_lines(self):
        own = self.ask(frm="default")
        self.assertIn("own ask", self.desk.verdict(own, "approve", by="default", gate_rule="x")["error"])
        listed = self.ask(owner_item=1)
        self.assertIn("boss's list", self.desk.verdict(listed, "approve", by="default", gate_rule="x")["error"])
        rules = self.ask(**{"class": "rules"})
        self.assertFalse(self.desk.verdict(rules, "approve", by="default", gate_rule="x")["ok"])
        plain = self.ask()
        self.assertIn("gate_rule", self.desk.verdict(plain, "approve", by="default")["error"])
        self.assertIn("owner_item", self.desk.verdict(plain, "forward", by="default")["error"])
        self.assertFalse(self.desk.verdict("ASK-00000000", "approve", by="default", gate_rule="x")["ok"])
        self.assertEqual([r["row"] for r in self.rows()], ["ask"] * 4)   # nothing refused got a row
        self.assertTrue(self.desk.verdict(plain, "approve", by="default", gate_rule="v3")["ok"])
        self.assertIn("already decided", self.desk.verdict(plain, "approve", by="default", gate_rule="v3")["error"])
        self.assertTrue(self.desk.verdict(plain, "refuse", by="default", gate_rule="v3")["ok"])          # a yes can be taken back
        self.assertIn("a no is final", self.desk.verdict(plain, "approve", by="default", gate_rule="v3")["error"])

    def test_forward_is_t2_and_closes_only_with_his_words(self):
        self.at_desk(minutes_ago=60)  # away: the forward goes to his phone chat
        aid = self.ask()
        self.assertFalse(self.desk.verdict(aid, "owner_answer", by="default")["ok"])  # not forwarded yet
        res = self.desk.verdict(aid, "forward", by="default", owner_item=3, note="cold first contact")
        self.assertTrue(res["ok"], res)
        ev = self.event(aid)
        self.assertEqual(ev["tier"], "T2")
        self.assertIn(ev["status"], ("delivered", "notify", "digest"))
        self.assertEqual(self.board.unblocked, [])              # still waiting on the boss
        self.assertIn("waiting on his word", self.board.comments[-1][1])
        self.assertTrue(any(aid in t for t in self.sent.to(PHONE_KEY)))
        self.assertFalse(self.desk.verdict(aid, "owner_answer", by="default")["ok"])
        self.says(f"Yes {aid}")
        res = self.desk.verdict(aid, "owner_answer", by="default")
        self.assertTrue(res["ok"], res)
        a = self.rows()[-1]
        self.assertEqual((a["row"], a["by"], a["quote"], a["verdict"]), ("owner_answer", "owner", f"Yes {aid}", "approve"))
        ev = self.event(aid)
        self.assertIsNotNone(ev["answered_at"])
        self.assertEqual(ev["answer_quote"], f"Yes {aid}")
        self.assertEqual(self.board.unblocked, ["t_abc123"])
        self.assertEqual(self.desk.open_t2(), [])

    def test_triage_points_asks_to_the_verdict_tool(self):
        aid = self.ask()
        res = self.desk.triage(self.event(aid)["id"], "handled")
        self.assertFalse(res["ok"])
        self.assertIn("front_desk_verdict", res["error"])

    def test_an_ask_never_times_out_to_the_boss(self):
        self.ask()
        self.clock.advance(6 * 3600)
        self.desk.pump()
        self.assertEqual(self.sent.to(PHONE_KEY), [])
        self.assertEqual(self.desk.store.rows("source='approval_ask'")[0]["status"], "pending")

    def test_overdue_ask_is_put_before_the_orchestrator_once(self):
        self.at_desk()
        self.ask()
        self.clock.advance(16 * 60)
        self.assertEqual(self.desk.wake_overdue_asks(), 1)
        self.assertEqual(self.desk.wake_overdue_asks(), 0)
        self.assertTrue(any("15-minute verdict deadline" in t for t in self.sent.to(DESK_KEY)))

    def test_ledger_rows_from_another_process_are_picked_up(self):
        row = approvals.make_ask({"class": "spin", "target": "site", "title": "Deploy", "card": "t_def456"},
                                 from_profile="builder", now=self.clock())
        approvals.append(row, self.ledger)
        self.assertEqual(self.desk.poll_asks(), 1)
        self.assertEqual(self.event(row["ask_id"])["status"], "pending")
        st = approvals.state(self.rows(), row["ask_id"])
        approvals.append(approvals.make_verdict(st, "refuse", by="default", now=self.clock(), gate_rule="v3"),
                         self.ledger)
        self.desk.poll_asks()
        self.assertEqual(self.event(row["ask_id"])["status"], "handled")

    def test_counts_for_the_summary(self):
        a, b, c = self.ask(), self.ask(), self.ask()
        self.ask()
        self.desk.verdict(a, "approve", by="default", gate_rule="v3")
        self.desk.verdict(b, "refuse", by="default", gate_rule="v3")
        self.desk.verdict(c, "forward", by="default", owner_item=1)
        n = approvals.counts(self.rows())
        self.assertEqual((n["asks"], n["approve"], n["refuse"], n["forward"], n["open"], n["awaiting_owner"]),
                         (4, 1, 1, 1, 1, 1))


class Parking(DeskCase):
    def test_a_card_parked_on_its_ask_is_logged_not_pinged(self):
        from front_desk.sources import _kanban_event
        ev = _kanban_event(51, "t_51", "blocked", {"kind": "needs_input", "reason": "ASK-1a2b3c4d: awaiting a verdict"},
                           "Send the price link", "helper", self.cfg)
        eid = self.desk.ingest(ev)
        self.assertEqual(self.desk.store.row(eid)["status"], "logged")
        other = _kanban_event(52, "t_52", "blocked", {"kind": "needs_input", "reason": "Morgan: pick one"},
                              "Pick", "helper", self.cfg)
        self.assertEqual(self.desk.store.row(self.desk.ingest(other))["status"], "pending")


def ct(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=ZoneInfo(TZ))


class SupportMath(unittest.TestCase):
    # 2026-03-02 is a Monday.
    def test_ack_is_15_minutes_any_hour(self):
        ack, _ = support.deadlines(ct(2026, 3, 8, 3), "agent")   # Sunday 3 AM
        self.assertEqual(ack, ct(2026, 3, 8, 3, 15))

    def test_four_business_hours(self):
        cases = [(ct(2026, 3, 2, 10), ct(2026, 3, 2, 14)),     # Mon 10 AM -> Mon 2 PM
                 (ct(2026, 3, 2, 16), ct(2026, 3, 3, 11)),     # Mon 4 PM -> Tue 11 AM
                 (ct(2026, 3, 2, 22), ct(2026, 3, 3, 13)),     # Mon night -> Tue 1 PM
                 (ct(2026, 3, 7, 17), ct(2026, 3, 9, 12)),     # Sat 5 PM -> Mon noon (Sunday off)
                 (ct(2026, 3, 8, 12), ct(2026, 3, 9, 13))]     # Sunday -> Mon 1 PM
        for start, want in cases:
            self.assertEqual(support.deadlines(start, "agent")[1], want, start)

    def test_owner_next_business_day(self):
        self.assertEqual(support.deadlines(ct(2026, 3, 6, 20), "owner")[1], ct(2026, 3, 7, 18))  # Fri -> Sat 6 PM
        self.assertEqual(support.deadlines(ct(2026, 3, 7, 9), "owner")[1], ct(2026, 3, 9, 18))   # Sat -> Mon 6 PM

    def test_bad_tier(self):
        with self.assertRaises(ValueError):
            support.deadlines(ct(2026, 3, 2, 10), "vip")


class SupportTimers(DeskCase):
    def test_ack_and_resolution_breaches_escalate_once(self):
        res = self.desk.support_open("T-1", "agent", "Install fails on step 3")
        self.assertTrue(res["ok"], res)
        self.assertTrue(self.desk.support_open("T-1", "agent", "again")["duplicate"])
        self.clock.advance(16 * 60)
        self.assertEqual(self.desk.support_breaches(), 1)
        self.assertEqual(self.desk.support_breaches(), 0)
        self.assertEqual(self.desk.support_mark("T-1", "ack")["ack"].split()[0], "late")
        self.clock.advance(5 * 3600)   # Wed 2 PM + 5h15m: past 4 business hours (due 6 PM)
        self.assertEqual(self.desk.support_breaches(), 1)
        rows = self.desk.store.rows("source='support'")
        self.assertEqual([r["category"] for r in rows], ["responsibility", "responsibility"])
        self.assertTrue(self.desk.support_mark("T-1", "resolve", "fixed")["ok"])
        self.assertEqual(self.desk.support_list(), [])

    def test_on_time_ack_and_owner_tickets_go_to_the_boss_as_t2(self):
        self.desk.support_open("T-2", "agent", "How do I set quiet hours")
        self.clock.advance(5 * 60)
        self.assertEqual(self.desk.support_mark("T-2", "ack")["ack"], "on time")
        self.desk.support_open("T-3", "owner", "Refund request")
        ev = self.desk.store.rows("key='support:T-3'")[0]
        self.assertEqual(ev["tier"], "T2")
        self.assertFalse(self.desk.support_mark("T-9", "ack")["ok"])
        self.assertFalse(self.desk.support_open("T-4", "vip", "x")["ok"])


class PluginWiring(unittest.TestCase):
    """The tools through register(ctx), with the ledger pointed at a temp file (never the real one)."""

    def tearDown(self):
        import sys
        for k in ("hermes_cli", "hermes_cli.plugin_session"):
            sys.modules.pop(k, None)
        for k in ("HERMES_PROFILE_NAME", "HERMES_KANBAN_TASK"):
            os.environ.pop(k, None)

    def test_ask_then_verdict_and_only_the_orchestrator_decides(self):
        import tempfile
        from pathlib import Path
        from test_plugin import FakeCtx, load_plugin
        ledger = Path(tempfile.mkdtemp(prefix="fd-ledger-", dir=os.environ.get("TMPDIR"))) / "approvals.jsonl"

        class Ctx(FakeCtx):
            def get_config(self, key, default=None):
                return str(ledger) if key == "ledger_path" else default

        ctx = Ctx(viewers=[{"idle_seconds": 2, "basis": "page"}])
        _, p, _, _ = load_plugin(ctx)
        self.assertEqual(p.desk.ledger, ledger)
        os.environ["HERMES_PROFILE_NAME"] = "helper"
        res = json.loads(p.tool_escalate({"kind": "approval_ask", "class": "send", "target": "@x",
                                          "title": "Reply to a warm lead"}))
        self.assertTrue(res["ok"], res)
        aid = res["ask_id"]
        denied = json.loads(p.tool_verdict({"ask_id": aid, "verdict": "approve", "gate_rule": "v3"}))
        self.assertFalse(denied["ok"])
        self.assertIn("orchestrator", denied["error"])
        os.environ["HERMES_PROFILE_NAME"] = "default"
        os.environ["HERMES_KANBAN_TASK"] = "t_abcdef"  # a default-profile worker decides nothing
        worker = json.loads(p.tool_verdict({"ask_id": aid, "verdict": "approve", "gate_rule": "v3"}))
        self.assertFalse(worker["ok"])
        self.assertIn("kanban worker cannot give verdicts", worker["error"])
        os.environ.pop("HERMES_KANBAN_TASK")
        # a worker's terminal child keeps the other HERMES_KANBAN_* vars; still a worker.
        os.environ["HERMES_KANBAN_WORKSPACE"] = "/tmp/ws"
        child = json.loads(p.tool_verdict({"ask_id": aid, "verdict": "approve", "gate_rule": "v3"}))
        self.assertFalse(child["ok"])
        self.assertIn("kanban environment present", child["error"])
        # The orchestrator's own session: no kanban env, no worker among its ancestors (no board here).
        clean = {k: v for k, v in os.environ.items() if not k.startswith("HERMES_KANBAN_")}
        p.desk.kanban_db = None
        with mock.patch.dict(os.environ, clean, clear=True):
            early = json.loads(p.tool_verdict({"ask_id": aid, "verdict": "approve", "gate_rule": "rule 1"}))
            self.assertIn("No verdict", early["error"])  # nobody has typed here yet
            ctx.hooks["pre_llm_call"](user_message="go ahead", platform="desktop")
            ok = json.loads(p.tool_verdict({"ask_id": aid, "verdict": "approve", "gate_rule": "rule 1"}))
        self.assertTrue(ok["ok"], ok)
        self.assertEqual([json.loads(x)["row"] for x in ledger.read_text().splitlines()], ["ask", "verdict"])
        opened = json.loads(p.tool_support({"action": "open", "ref": "T-1", "tier": "agent", "title": "x"}))
        self.assertTrue(opened["ok"], opened)
        self.assertEqual(len(json.loads(p.tool_support({"action": "list"}))["open"]), 1)
        plain = json.loads(p.tool_escalate({"title": "plain escalation still works"}))
        self.assertTrue(plain["ok"], plain)



class OwnerFieldNames(unittest.TestCase):
    """Ledgers written before 0.4.0 name the owner's fields after him; they must read the same."""

    def test_an_old_item_still_puts_the_ask_on_the_owners_list(self):
        ask = approvals.owner_fields({"row": "ask", "ask_id": "ASK-00000001", "from": "helper", "class": "send",
                                      "morgan_item": 3})
        self.assertEqual(ask["owner_item"], 3)
        why = approvals.check_verdict({"ask": ask}, "approve", by="default", owner_item=None, gate_rule="rule 1")
        self.assertIn("boss's list", why)

    def test_old_answers_and_empty_items_read_as_the_owners(self):
        row = approvals.owner_fields({"row": "morgan_answer", "verdict": "approve", "morgan_item": None})
        self.assertEqual((row["row"], row["owner_item"]), ("owner_answer", None))
        both = approvals.owner_fields({"owner_item": 2, "morgan_item": None})
        self.assertEqual(both["owner_item"], 2)


if __name__ == "__main__":
    unittest.main()
