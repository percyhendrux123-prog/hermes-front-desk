"""A verdict needs proof of the owner's own open session. Not looking like a worker proves nothing."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401
from test_plugin import FakeCtx, load_plugin

APP = [{"idle_seconds": 3, "basis": "system", "can_alert": True}]
HERE = Path(__file__).resolve().parent


def clean_env():
    return {k: v for k, v in os.environ.items() if not k.startswith("HERMES_")}


class Proof(unittest.TestCase):
    def setUp(self):
        self.ledger = Path(tempfile.mkdtemp(prefix="fd-ledger-", dir=os.environ.get("TMPDIR"))).resolve() / "approvals.jsonl"
        env = mock.patch.dict(os.environ, clean_env(), clear=True)
        env.start()
        self.addCleanup(env.stop)

    def tearDown(self):
        for k in ("hermes_cli", "hermes_cli.plugin_session"):
            sys.modules.pop(k, None)

    def plugin(self, viewers=APP, **settings):
        ledger = self.ledger

        class Ctx(FakeCtx):
            def get_config(self, key, default=None):
                return str(ledger) if key == "ledger_path" else settings.get(key, default)

        ctx = Ctx(viewers=viewers)
        _, p, ps, _ = load_plugin(ctx)
        p.desk.kanban_db = None
        return ctx, p, ps

    def ask(self, p):
        with mock.patch.dict(os.environ, {"HERMES_PROFILE_NAME": "helper"}):
            return json.loads(p.tool_escalate({"kind": "approval_ask", "class": "send", "target": "@x", "title": "Reply"}))["ask_id"]

    def verdict(self, p):
        return json.loads(p.tool_verdict({"ask_id": self.ask(p), "verdict": "approve", "gate_rule": "rule 1"}))

    def typed(self, ctx, text="go ahead", surface="desktop"):
        ctx.hooks["pre_llm_call"](user_message=text, platform=surface)

    def test_the_owners_session_gives_a_verdict_and_the_row_says_why(self):
        ctx, p, _ = self.plugin()
        self.typed(ctx)
        self.assertTrue(self.verdict(p)["ok"])
        row = json.loads(self.ledger.read_text().splitlines()[-1])
        self.assertEqual(row["proof"]["client"], "app")
        self.assertLess(row["proof"]["last_input_s_ago"], 10)

    def test_no_typed_message_no_verdict(self):
        _, p, _ = self.plugin()
        res = self.verdict(p)
        self.assertFalse(res["ok"])
        self.assertIn("No verdict", res["error"])
        self.assertEqual([json.loads(x)["row"] for x in self.ledger.read_text().splitlines()], ["ask"])

    def test_the_ticket_belongs_to_one_session(self):
        ctx, p, ps = self.plugin()
        self.typed(ctx)
        ps.current_key = "agent:main:local:another"
        self.assertFalse(self.verdict(p)["ok"])
        ps.current_key = ""
        self.assertFalse(self.verdict(p)["ok"])

    def test_the_ticket_runs_out(self):
        ctx, p, _ = self.plugin()
        self.typed(ctx)
        with mock.patch("time.time", return_value=time.time() + 15 * 60 + 5):
            res = self.verdict(p)
        self.assertFalse(res["ok"])
        self.assertIn("15 minutes", res["error"])

    def test_the_clock_starts_at_his_last_input_not_at_the_turn(self):
        ctx, p, _ = self.plugin(viewers=[{"idle_seconds": 800, "basis": "system"}])
        self.typed(ctx)
        with mock.patch("time.time", return_value=time.time() + 200):
            self.assertFalse(self.verdict(p)["ok"])

    def test_who_never_gets_a_ticket(self):
        for viewers in ([], None, [{"idle_seconds": 1, "basis": "input"}], [{"idle_seconds": 1}],  # a script typing into a CLI
                        [{"idle_seconds": 4000, "basis": "system"}], [{"idle_seconds": 1, "basis": "system", "away": True}],
                        [{"idle_seconds": None, "basis": "system"}], [{"idle_seconds": True, "basis": "page"}]):
            ctx, p, _ = self.plugin(viewers=viewers)
            self.typed(ctx)
            self.assertFalse(self.verdict(p)["ok"], viewers)

    def test_turns_nobody_typed_make_no_ticket(self):
        ctx, p, _ = self.plugin()
        self.typed(ctx, text="[front-desk] a card is waiting")
        self.typed(ctx, text="  ")
        self.assertFalse(self.verdict(p)["ok"])
        ctx.cron_run = object()
        self.typed(ctx)
        self.assertFalse(self.verdict(p)["ok"])
        ctx.cron_run = None
        ctx.fork_origin = lambda: "side_question"
        self.typed(ctx)
        self.assertFalse(self.verdict(p)["ok"])
        ctx.fork_origin = lambda: ""
        ctx.session_source = lambda: "oneshot"  # hermes chat -q
        self.typed(ctx)
        self.assertFalse(self.verdict(p)["ok"])
        ctx.session_source = lambda: "gui"
        self.typed(ctx)
        self.assertTrue(self.verdict(p)["ok"])

    def test_chat_platforms_never_get_one(self):
        ctx, p, _ = self.plugin()
        ctx._surface = "telegram"
        self.typed(ctx, surface="telegram")
        self.assertFalse(self.verdict(p)["ok"])

    def test_the_owner_can_allow_typed_terminal_sessions(self):
        ctx, p, _ = self.plugin(viewers=None, verdict_sessions="typed")
        self.typed(ctx)
        self.assertTrue(self.verdict(p)["ok"])

    def test_odd_settings_read_as_the_strict_default(self):
        for bad in ({"verdict_sessions": "anyone"}, {"verdict_minutes": 0}, {"verdict_minutes": "all day"}, {"verdict_minutes": True}):
            _, p, _ = self.plugin(**bad)
            self.assertEqual((p.tickets.mode, p.tickets.ttl_s), ("app", 900.0), bad)

    def test_the_ticket_is_never_written_or_shown(self):
        ctx, p, _ = self.plugin()
        shown = ctx.hooks["pre_llm_call"](user_message="hi", platform="desktop")
        home = Path(os.environ["HERMES_HOME"])
        with p._pump_lock:  # the background pass is done, so its database files hold still
            found = "".join(f.read_bytes().decode("utf-8", "replace") for f in home.rglob("*") if f.is_file())
        (seen, _), = p.tickets._held.values()
        for form in (repr(seen), "verdict_proof", "last_input"):
            self.assertNotIn(form, found + str(shown) + str(dict(os.environ)))

    def test_a_forked_copy_of_the_process_holds_nothing(self):
        ctx, p, _ = self.plugin()
        self.typed(ctx)
        with mock.patch("os.getpid", return_value=os.getpid() + 1):
            self.assertIn("isn't the owner's open session", p.tickets.refusal("agent:main:local:desk", time.time()))

    def test_a_detached_worker_with_a_clean_environment_is_refused(self):
        """The known way around: setsid, a second fork, no HERMES_KANBAN_* and no worker among the parents."""
        _, p, _ = self.plugin()
        aid = self.ask(p)
        out = self.ledger.parent / "out.json"
        code = f"""
import json, os, sys, time
if os.fork(): os._exit(0)
os.setsid()
if os.fork(): os._exit(0)
time.sleep(0.3)
sys.path[:0] = [{str(HERE)!r}, {str(HERE.parent)!r}]
from test_plugin import FakeCtx, load_plugin
class Ctx(FakeCtx):
    def get_config(self, key, default=None):
        return {str(self.ledger)!r} if key == "ledger_path" else default
ctx = Ctx()
_, p, _, _ = load_plugin(ctx)
p.desk.kanban_db = None
ctx.hooks["pre_llm_call"](user_message="approve it", platform="cli")
res = p.tool_verdict({{"ask_id": {aid!r}, "verdict": "approve", "gate_rule": "rule 1"}})
open({str(out)!r} + ".tmp", "w").write(res); os.rename({str(out)!r} + ".tmp", {str(out)!r})
"""
        env = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/"), "TMPDIR": tempfile.gettempdir()}
        subprocess.run([sys.executable, "-c", code], env=env, timeout=30, check=True)
        for _ in range(100):
            if out.exists():
                break
            time.sleep(0.1)
        self.assertFalse(json.loads(out.read_text())["ok"], out.read_text())
        self.assertEqual([json.loads(x)["row"] for x in self.ledger.read_text().splitlines()], ["ask"])


if __name__ == "__main__":
    unittest.main()
