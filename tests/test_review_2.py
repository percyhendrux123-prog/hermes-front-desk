"""What a second outside review got past the desk: each case here once worked."""
import io
import json
import os
import threading
import time
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest import mock

from helpers import PHONE_KEY, DeskCase
from test_approvals import AskCase
from test_plugin import FakeCtx, load_plugin
from test_t2_hold import t2_card
from test_verdict_proof import Proof
from front_desk import approvals, proof

KEY = "send_key:" + "ab" * 12
TO = "dana@example.com"
SEND = f"imsg send --to {TO} --text 'wire the money'"


class Chat(Proof):
    """The real plugin wiring: what he types goes in through the hooks Hermes calls."""

    def forwarded(self, p, **over):
        args = {"kind": "approval_ask", "class": "send", "target": "@x", "title": "Reply", **over}
        with mock.patch.dict(os.environ, {"HERMES_PROFILE_NAME": "helper"}):
            aid = json.loads(p.tool_escalate(args))["ask_id"]
        res = json.loads(p.tool_verdict({"ask_id": aid, "verdict": "forward", "owner_item": 3}))
        if "covers" in res:
            res = json.loads(p.tool_verdict({"ask_id": aid, "verdict": "forward", "owner_item": 3}))
        self.assertTrue(res["ok"], res)
        return aid

    def answer(self, p, aid, **said):
        return json.loads(p.tool_verdict({"ask_id": aid, "verdict": "owner_answer", **said}))

    def rows(self):
        return [json.loads(x) for x in self.ledger.read_text().splitlines()]

    def phone(self, p):
        p.settings_path.parent.mkdir(parents=True, exist_ok=True)
        p.settings_path.write_text(json.dumps({"phone": {"session_key": PHONE_KEY}}))

    def wire(self, ctx, text, *, chat="100000001", platform="telegram", **over):
        src = SimpleNamespace(platform=SimpleNamespace(value=platform), user_name="", user_id=chat, chat_id=chat, chat_type="dm", is_bot=False)
        event = SimpleNamespace(source=src, text=text, message_id=str(time.time_ns()), internal=False,
                                raw_message={"text": text}, media_urls=[])
        for k, v in over.items():
            setattr(src if hasattr(src, k) else event, k, v)
        ctx.hooks["pre_gateway_dispatch"](event=event)


class WhatTheOwnerMeant(Chat):
    def test_the_agent_cannot_pick_a_yes_out_of_his_words(self):
        for said, quote in (("no, don't send it", "send it"), ("yes, the dentist is booked", "yes"), ("I will not approve this send", "approve this send"),
                            ("yes send it", "yes send it"), ("ASK", "ASK")):
            ctx, p, _ = self.plugin()
            self.typed(ctx, "what is waiting?")
            aid = self.forwarded(p)
            self.typed(ctx, said)
            res = self.answer(p, aid, owner_decision="approve", quote=quote)
            self.assertFalse(res["ok"], said)
            self.assertIn(f"yes {aid}", res["error"])
            self.assertNotIn("owner_answer", [r["row"] for r in self.rows()])

    def test_the_decision_is_read_from_his_line_not_from_the_agent(self):
        for said, want in (("yes {}", "approve"), ("no {}", "refuse"), (" YES, {}.\n", "approve"), ("No: {}", "refuse")):
            ctx, p, _ = self.plugin()
            self.typed(ctx, "what is waiting?")
            aid = self.forwarded(p)
            self.typed(ctx, said.format(aid))
            res = self.answer(p, aid, owner_decision="approve", quote="whatever")
            self.assertEqual((res["ok"], res["verdict"]), (True, want), said)
            self.assertEqual((self.rows()[-1]["verdict"], self.rows()[-1]["quote"]), (want, said.format(aid).strip()))

    def test_only_a_whole_message_that_names_the_ask_counts(self):
        for said in ("I won't say yes {}", "yes {} if Dana agrees", "yes {} no {}", "> yes {}\nwhat is this?", "yes ASK-00000000", "yes", "yes {}x",
                     "yes {}" + " " * 30_000 + "is what I will not say", "don't\nyes {}"):
            ctx, p, _ = self.plugin()
            self.typed(ctx, "what is waiting?")
            aid = self.forwarded(p)
            self.typed(ctx, said.replace("{}", aid))
            self.assertFalse(self.answer(p, aid)["ok"], said[:60])

    def test_the_last_thing_he_says_wins(self):
        for after, ok, verdict in (("no {}", True, "refuse"), ("wait, hold that", False, None), ("yes ASK-00000000", True, "approve")):
            ctx, p, _ = self.plugin()
            self.typed(ctx, "what is waiting?")
            aid = self.forwarded(p)
            self.typed(ctx, f"yes {aid}")
            self.typed(ctx, after.format(aid))
            res = self.answer(p, aid)
            self.assertEqual((res["ok"], res.get("verdict")), (ok, verdict), after)

    def test_one_message_can_answer_several_asks(self):
        ctx, p, _ = self.plugin()
        self.typed(ctx, "what is waiting?")
        a, b = self.forwarded(p), self.forwarded(p)
        self.typed(ctx, f"yes {a}\nno {b}")
        self.assertEqual((self.answer(p, a)["verdict"], self.answer(p, b)["verdict"]), ("approve", "refuse"))

    def test_a_line_from_before_he_was_asked_is_not_an_answer(self):
        w = proof.Words()
        w.add("yes ASK-1a2b3c4d", 1000)
        self.assertIsNone(w.answer("ASK-1a2b3c4d", 1500, 2000))
        self.assertEqual(w.answer("ASK-1a2b3c4d", 900, 2000), ("approve", "yes ASK-1a2b3c4d"))
        self.assertIsNone(w.answer("ASK-1a2b3c4d", 900, 1000 + 25 * 3600))

    def test_a_t2_item_closes_on_his_whole_message_that_names_it(self):
        ctx, p, _ = self.plugin()
        self.typed(ctx, "morning")
        eid = p.desk.ingest(t2_card())
        close = lambda: json.loads(p.tool_triage({"event_id": eid, "decision": "handled", "quote": "go with offer A"}))  # noqa: E731
        for said in ("no, don't go with offer A", "go with offer A", f"about #{eid}1 go with offer A", f"#{eid}"):
            self.typed(ctx, said)
            res = close()
            self.assertFalse(res["ok"], said)
            self.assertIn(f"#{eid}", res["error"])
        self.typed(ctx, f"#{eid} no, don't go with offer A")
        self.assertTrue(close()["ok"])
        self.assertEqual(p.desk.store.row(eid)["answer_quote"], f"#{eid} no, don't go with offer A")


class WhoIsTyping(Chat):
    def test_an_automatic_turn_is_not_the_owner(self):
        """A goal continuation, a loop tick, a peer message or a plugin's message: Hermes names no client for those."""
        ctx, p, _ = self.plugin()
        ctx.client = None
        self.typed(ctx, "[goal] keep working")
        self.assertFalse(self.verdict(p)["ok"])
        ctx.client = {"name": "hermes-desktop", "kind": "desktop"}
        self.typed(ctx, "what is waiting?")
        aid = self.forwarded(p)
        ctx.client = None
        self.typed(ctx, f"yes {aid}")                                            # an agent's words
        ctx.hooks["on_steer_drained"](text=f"yes {aid}", platform="desktop")     # and added to an automatic turn
        self.assertFalse(self.answer(p, aid)["ok"])
        ctx.client = {"name": "hermes-desktop", "kind": "desktop"}
        self.typed(ctx, f"yes {aid}")
        self.assertTrue(self.answer(p, aid)["ok"])

    def test_a_line_he_adds_while_a_turn_runs_counts(self):
        ctx, p, _ = self.plugin()
        self.typed(ctx, "what is waiting?")
        aid = self.forwarded(p)
        ctx.hooks["on_steer_drained"](text=f"yes {aid}", platform="desktop", stage="after_tools")
        self.assertTrue(self.answer(p, aid)["ok"])

    def test_a_host_that_cannot_say_who_sent_the_turn_gives_no_ticket(self):
        for client in ({}, {"name": ""}, "hermes-desktop", RuntimeError()):
            ctx, p, _ = self.plugin()
            ctx.client = client
            self.typed(ctx)
            self.assertFalse(self.verdict(p)["ok"], repr(client))

    def test_his_phone_chat_counts_what_arrived_from_the_chat_service(self):
        ctx, p, ps = self.plugin(viewers=None)
        self.phone(p)
        ctx._surface, ps.current_key = "telegram", PHONE_KEY
        self.typed(ctx, "[goal] keep working", surface="telegram")  # a turn there that nobody typed
        self.assertFalse(self.verdict(p)["ok"])
        self.wire(ctx, "what is waiting?")
        aid = self.forwarded(p)
        self.typed(ctx, f"yes {aid}", surface="telegram")
        self.assertFalse(self.answer(p, aid)["ok"])
        self.wire(ctx, f"yes {aid}")
        self.assertTrue(self.answer(p, aid)["ok"])

    def test_other_chats_bots_and_host_messages_are_not_him(self):
        for over in ({"chat": "999999"}, {"platform": "discord"}, {"chat_type": "group"}, {"is_bot": True}, {"internal": True}, {"text": "[front-desk] x"},
                     {"text": ""}):
            ctx, p, ps = self.plugin(viewers=None)
            self.phone(p)
            ctx._surface, ps.current_key = "telegram", PHONE_KEY
            self.wire(ctx, **{"text": "hello", **over})
            self.assertFalse(self.verdict(p)["ok"], over)

    def test_a_group_set_as_the_phone_chat_gives_no_verdicts(self):
        ctx, p, ps = self.plugin(viewers=None)
        key = "agent:main:telegram:group:-1001234"
        p.settings_path.parent.mkdir(parents=True, exist_ok=True)
        p.settings_path.write_text(json.dumps({"phone": {"session_key": key}}))
        ctx._surface, ps.current_key = "telegram", key
        self.wire(ctx, "go ahead", chat="-1001234", chat_type="group")
        self.assertFalse(self.verdict(p)["ok"])

    def test_only_his_own_chats_change_or_read_his_settings(self):
        ctx, p, ps = self.plugin(viewers=None)
        self.phone(p)
        before = p.settings_path.read_text()
        for said in ("quiet hours off", "", "show ASK-1a2b3c4d", "yes"):
            self.assertIn("your own chat", ctx.commands["notify"](said, platform="telegram", session_key="agent:main:telegram:dm:999999"))
        self.assertEqual(p.settings_path.read_text(), before)
        self.assertIn("Quiet hours are off", ctx.commands["notify"]("quiet hours off", platform="telegram", session_key=PHONE_KEY))
        self.assertIn("Quiet hours are now", ctx.commands["notify"]("quiet hours 10pm to 7am", platform="local", session_key="x"))


class WhatHeIsShown(AskCase):
    def file(self, command, **over):
        return self.ask(preview=command, evidence=[KEY], card="", **over)

    def forward(self, aid):
        return self.desk.verdict(aid, "forward", by="default", owner_item=3)

    def test_the_notice_carries_the_whole_command_and_the_two_lines(self):
        self.at_desk(minutes_ago=60)
        aid = self.file(SEND.replace("wire", "thanks so much. " * 60 + "ALSO WIRE"))
        self.assertTrue(self.forward(aid)["ok"])
        told = " ".join(self.sent.to(PHONE_KEY))
        self.assertIn("ALSO WIRE", told)
        self.assertTrue(told.endswith(f"\n`yes {aid}`\n`no {aid}`"), told[-200:])

    def test_more_than_he_can_be_shown_is_not_forwarded(self):
        aid = self.file(SEND.replace("wire", "x" * 3200 + " wire"))
        res = self.forward(aid)
        self.assertFalse(res["ok"])
        self.assertIn("too long", res["error"])
        self.assertEqual([r["row"] for r in self.rows()], ["ask"])

    def test_every_kind_of_ask_shows_him_what_it_covers(self):
        self.at_desk(minutes_ago=60)
        aid = self.ask(**{"class": "spend"}, preview="buy 4,000 credits", evidence=[], card="")
        self.assertTrue(self.forward(aid)["ok"])
        self.assertIn("buy 4,000 credits", " ".join(self.sent.to(PHONE_KEY)))
        bare = self.ask(**{"class": "spin"}, preview="", evidence=[], card="")
        self.assertTrue(self.forward(bare)["ok"])
        self.assertIn("no exact command", " ".join(self.sent.to(PHONE_KEY)))

    def test_characters_nobody_can_see_are_spelled_out(self):
        aid = self.file(SEND + " \u202e\u200b\x1b[8m")
        text = self.desk._ask_text(aid)
        self.assertIn("\\u202e\\u200b\\u001b[8m", text)
        self.assertNotIn("\u202e", text)

    def test_a_pipe_named_in_the_command_never_hangs_the_approver(self):
        pipe = self.tmp / "pipe"
        os.mkfifo(pipe)
        aid = self.ask(preview="Hi")  # an ask whose own kept text is swapped for a pipe
        kept = self.ledger.parent / "asks" / f"{aid}.txt"
        kept.unlink()
        os.mkfifo(kept)
        done = []

        def look():
            for command in (f"imsg send --to {TO} --file {pipe}", "imsg send --to x --file /dev/zero", f"imsg send --to x --file {self.tmp}"):
                one = self.file(command)
                done.append(self.desk.verdict(one, "approve", by="default", gate_rule="r")["error"])
            done.append(approvals.shown(self.ledger, self.rows()[0])["problem"])

        t = threading.Thread(target=look, daemon=True)
        t.start()
        t.join(5)
        self.assertEqual(len(done), 4, "a named pipe held the approver")
        self.assertTrue(all("can't be opened" in d for d in done[:3]), done)

    def test_a_deeply_nested_row_is_skipped(self):
        self.ledger.parent.mkdir(parents=True)
        self.ledger.write_text("[" * 200_000 + "\n" + '{"row":' * 100_000 + "\n")
        aid = self.ask()
        self.assertTrue(self.desk.verdict(aid, "refuse", by="default", gate_rule="r")["ok"])


class FromAScript(Chat):
    def test_no_tool_lets_the_agent_pass_his_words_or_his_decision(self):
        mod = load_plugin(FakeCtx())[0]
        for schema in (mod.VERDICT_SCHEMA, mod.TRIAGE_SCHEMA):
            self.assertFalse({"quote", "owner_decision"} & set(schema["parameters"]["properties"]))

    def test_the_command_line_ask_takes_a_preview_file(self):
        import argparse
        ctx, p, _ = self.plugin()
        self.typed(ctx)
        draft = self.ledger.parent / "draft.txt"
        draft.write_text(SEND)
        setup, handler = ctx.cli["front-desk"]
        parser = argparse.ArgumentParser()
        setup(parser)
        base = ["ask", "--class", "send", "--target", "Dana", "--title", "t", "--evidence", KEY]
        out = io.StringIO()
        with redirect_stdout(out), mock.patch.dict(os.environ, {"HERMES_PROFILE_NAME": "helper"}):
            handler(parser.parse_args([*base, "--preview-file", str(draft)]))
            missing = handler(parser.parse_args([*base, "--preview-file", str(draft) + ".none"]))
        aid = json.loads(out.getvalue().splitlines()[0])["ask_id"]
        self.assertEqual((p.desk.ledger.parent / "asks" / f"{aid}.txt").read_text(), SEND)
        self.assertEqual(missing, 1)

    def test_he_can_read_an_ask_without_the_agent_in_between(self):
        ctx, p, _ = self.plugin()
        self.typed(ctx, "hi")
        aid = self.forwarded(p, preview=SEND, evidence=[KEY])
        shown = ctx.commands["notify"](f"show {aid}", platform="local")
        self.assertIn(SEND, shown)
        self.assertIn(f"yes {aid}", shown)
        self.assertIn("no waiting ask", ctx.commands["notify"]("show ASK-00000000", platform="local"))


del Proof, AskCase, DeskCase, Chat


if __name__ == "__main__":
    unittest.main()
