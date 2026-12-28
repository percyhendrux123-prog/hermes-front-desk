"""signed verdicts carry the send_key, and the orchestrator may approve its own kanban
workers' asks from its own session . Run: python3 -m pytest -q tests/test_signed_verdicts.py"""
import json
import os
import stat
import unittest
from unittest import mock

from test_approvals import AskCase
from front_desk import approvals


class SignedVerdicts(AskCase):
    def test_verdict_is_signed_and_carries_the_send_key(self):
        aid = self.ask(evidence=["send_key:abc123abc123abc123abc123", "card t_abc123"])
        res = self.desk.verdict(aid, "approve", by="default", gate_rule="v3 send line")
        self.assertTrue(res["ok"], res)
        v = [r for r in self.rows() if r["row"] == "verdict"][0]
        key = approvals.load_key(self.ledger)
        self.assertEqual(stat.S_IMODE(os.stat(approvals.key_path(self.ledger)).st_mode), 0o600)
        self.assertEqual(v["sig"], approvals.signature(v, key))
        self.assertEqual(v["send_keys"], ["send_key:abc123abc123abc123abc123"])
        self.assertFalse(v["self_approved"])
        self.assertNotIn(key.decode(), self.ledger.read_text())

    def test_edited_row_no_longer_verifies(self):
        aid = self.ask(evidence=["send_key:abc123abc123abc123abc123"])
        self.desk.verdict(aid, "approve", by="default", gate_rule="v3")
        v = [r for r in self.rows() if r["row"] == "verdict"][0]
        v["send_keys"] = ["send_key:ffffffffffffffffffffffff"]
        self.assertNotEqual(v["sig"], approvals.signature(v, approvals.load_key(self.ledger)))

    def test_forwarded_answer_is_signed(self):
        aid = self.ask(evidence=["send_key:abc123abc123abc123abc123"], owner_item=2)
        self.desk.verdict(aid, "forward", by="default", owner_item=2, gate_rule="rule 2")
        res = self.desk.verdict(aid, "owner_answer", by="default", quote="yes send it", owner_decision="approve")
        self.assertTrue(res["ok"], res)
        a = [r for r in self.rows() if r["row"] == "owner_answer"][0]
        self.assertEqual(a["sig"], approvals.signature(a, approvals.load_key(self.ledger)))
        self.assertEqual(a["send_keys"], ["send_key:abc123abc123abc123abc123"])


class SelfApproval(AskCase):
    def setUp(self):
        super().setUp()
        import sqlite3
        self.kdb = self.tmp / "kanban.db"
        con = sqlite3.connect(self.kdb)
        con.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, assignee TEXT, status TEXT, current_run_id INTEGER)")
        con.execute("CREATE TABLE task_runs (id INTEGER PRIMARY KEY, task_id TEXT, started_at INTEGER, ended_at INTEGER)")
        now = self.clock()
        con.executemany("INSERT INTO tasks VALUES (?,?,?,?)", [
            ("t_a0a0a1", "default", "running", 11),   # a real worker card
            ("t_b0b0b1", "helper", "running", 12),    # another profile's card
            ("t_c0c0c1", "default", "running", 13),   # its run started after the ask
            ("t_d0d0d1", "default", "done", None),    # old finished card
            ("t_e0e0e1", "default", "blocked", None),  # parked on the ask
            ("t_f0f0f1", "default", "blocked", None),  # an old card blocked weeks ago
            ("t_a1a1a2", "default", "todo", None),    # never started
            ("t_b1b1b2", "default", "running", 21),   # on its second run
        ])
        old = now - 86400 * 20
        con.executemany("INSERT INTO task_runs VALUES (?,?,?,?)", [
            (11, "t_a0a0a1", now - 500, None), (12, "t_b0b0b1", now - 500, None), (13, "t_c0c0c1", now + 700, None),
            (14, "t_d0d0d1", now - 500, now + 60), (15, "t_e0e0e1", now - 500, now + 60), (16, "t_f0f0f1", old, old + 600),
            (20, "t_b1b1b2", now - 900, now - 600), (21, "t_b1b1b2", now - 500, None)])
        con.commit()
        con.close()
        self.desk.kanban_db = self.kdb

    RUNS = {"t_a0a0a1": 11, "t_b0b0b1": 12, "t_c0c0c1": 13, "t_d0d0d1": 14, "t_e0e0e1": 15, "t_f0f0f1": 16, "t_b1b1b2": 21}

    def worker_ask(self, task="t_a0a0a1", run=None, **kw):
        run = str(self.RUNS.get(task, 11) if run is None else run)
        kw.setdefault("card", task)
        with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": task, "HERMES_KANBAN_RUN_ID": run}):
            return self.ask(frm="default", evidence=["send_key:abc123abc123abc123abc123"], **kw)

    def self_approve(self, aid):
        return self.desk.verdict(aid, "approve", by="default", gate_rule="v3", self_ok=True)["ok"]

    def test_an_old_card_cannot_back_a_self_approval(self):
        self.assertFalse(self.self_approve(self.worker_ask("t_f0f0f1")))
        self.assertFalse(self.self_approve(self.worker_ask("t_a1a1a2", run=16)))

    def test_only_the_run_that_filed_the_ask_counts(self):
        self.assertFalse(self.self_approve(self.worker_ask("t_b1b1b2", run=20)))  # an earlier run
        self.assertFalse(self.self_approve(self.worker_ask("t_a0a0a1", run="")))
        self.assertFalse(self.self_approve(self.worker_ask("t_a0a0a1", run=21)))  # another card's run
        self.assertTrue(self.self_approve(self.worker_ask("t_b1b1b2")))

    def test_an_ask_that_names_another_card_is_refused(self):
        self.assertFalse(self.self_approve(self.worker_ask(card="t_e0e0e1")))
        self.assertTrue(self.self_approve(self.worker_ask(card="t_a0a0a1")))

    def test_a_day_old_ask_is_refused(self):
        aid = self.worker_ask("t_e0e0e1")
        self.clock.advance(24 * 3600 + 1)
        self.assertFalse(self.self_approve(aid))

    def test_signed_verdictsr2_f4_asker_task_must_be_a_real_default_card(self):
        for task in ("t_ffffff", "t_b0b0b1", "t_c0c0c1", "not-a-task"):
            aid = self.worker_ask(task)
            res = self.desk.verdict(aid, "approve", by="default", gate_rule="v3", self_ok=True)
            self.assertFalse(res["ok"], task)
            self.assertIn("never approves its own ask", res["error"])

    def test_signed_verdictsr2_f4_no_board_means_no_self_approval(self):
        aid = self.worker_ask()
        self.desk.kanban_db = None
        res = self.desk.verdict(aid, "approve", by="default", gate_rule="v3", self_ok=True)
        self.assertFalse(res["ok"])

    def test_worker_ask_approved_from_orchestrator_session(self):
        aid = self.worker_ask()
        self.assertEqual([r for r in self.rows() if r["row"] == "ask"][0]["asker_task"], "t_a0a0a1")
        res = self.desk.verdict(aid, "approve", by="default", gate_rule="v3", self_ok=True)
        self.assertTrue(res["ok"], res)
        v = [r for r in self.rows() if r["row"] == "verdict"][0]
        self.assertTrue(v["self_approved"])
        self.assertEqual(v["asker_task"], "t_a0a0a1")

    def test_never_from_a_worker_session(self):
        aid = self.worker_ask()
        res = self.desk.verdict(aid, "approve", by="default", gate_rule="v3", self_ok=False)
        self.assertFalse(res["ok"])
        self.assertIn("never approves its own ask", res["error"])

    def test_never_its_own_session_ask(self):
        env = {k: v for k, v in os.environ.items() if k != "HERMES_KANBAN_TASK"}
        with mock.patch.dict(os.environ, env, clear=True):
            aid = self.ask(frm="default")  # filed outside any kanban worker
        res = self.desk.verdict(aid, "approve", by="default", gate_rule="v3", self_ok=True)
        self.assertFalse(res["ok"])

    def test_signed_verdictsr3_m3_done_card_cannot_back_a_self_approval(self):
        aid = self.worker_ask("t_d0d0d1")
        res = self.desk.verdict(aid, "approve", by="default", gate_rule="v3", self_ok=True)
        self.assertFalse(res["ok"])
        self.assertIn("never approves its own ask", res["error"])

    def test_signed_verdictsr3_m3_blocked_card_still_backs_a_self_approval(self):
        aid = self.worker_ask("t_e0e0e1")
        res = self.desk.verdict(aid, "approve", by="default", gate_rule="v3", self_ok=True)
        self.assertTrue(res["ok"], res)

    def test_owner_list_still_forward_only(self):
        with mock.patch.dict(os.environ, {"HERMES_KANBAN_TASK": "t_w"}):
            aid = self.ask(frm="default", owner_item=1)
        res = self.desk.verdict(aid, "approve", by="default", gate_rule="v3", self_ok=True)
        self.assertFalse(res["ok"])


class WorkerGuard(unittest.TestCase):
    """a worker's terminal child has TASK stripped; it is still a worker."""

    def setUp(self):
        import sqlite3, tempfile
        from pathlib import Path
        self.tmp = Path(tempfile.mkdtemp())
        self.kdb = self.tmp / "kanban.db"
        con = sqlite3.connect(self.kdb)
        con.execute("CREATE TABLE tasks (id TEXT, status TEXT, worker_pid INTEGER)")
        con.execute("CREATE TABLE task_runs (id INTEGER, status TEXT, worker_pid INTEGER)")
        con.execute("CREATE TABLE task_events (id INTEGER, task_id TEXT, run_id INTEGER, kind TEXT, payload TEXT)")
        con.execute("INSERT INTO tasks VALUES ('t_a0a0a1','running',5001)")
        con.execute("INSERT INTO task_runs VALUES (7,'running',5001)")
        con.execute("INSERT INTO task_events VALUES (1,'t_a0a0a1',7,'worker_bound','{\"pid\": 5002}')")
        con.execute("INSERT INTO task_runs VALUES (6,'done',4001)")
        con.commit()
        con.close()

    def wg(self):
        return _wg()

    def test_signed_verdictsr3_h2_stripped_child_env_is_refused(self):
        env = {"HERMES_KANBAN_DB": "/x/kanban.db", "HERMES_KANBAN_WORKSPACE": "/x/ws", "PATH": "/bin"}
        why = self.wg().is_worker(self.kdb, environ=env, chain=[9, 8])
        self.assertIn("kanban environment present", why)

    def test_signed_verdictsr3_h2_worker_ancestor_is_refused(self):
        for anc in ([9100, 5001, 1381], [9100, 5002, 1381]):
            why = self.wg().is_worker(self.kdb, environ={"PATH": "/bin"}, chain=anc)
            self.assertIn("started by kanban worker pid", why)

    def test_signed_verdictsr3_h2_clean_orchestrator_session_passes(self):
        self.assertEqual(self.wg().is_worker(self.kdb, environ={"PATH": "/bin"}, chain=[9100, 4001, 1381]), "")

    def test_signed_verdictsr3_h2_check_failure_fails_closed(self):
        bad = self.tmp / "notadb"
        bad.write_text("garbage")
        self.assertIn("worker check failed", self.wg().is_worker(bad, environ={}, chain=[1]))

    def test_signed_verdictsr3_h2_ancestors_walks_real_chain(self):
        chain = self.wg().ancestors()
        self.assertEqual(chain[0], os.getpid())
        self.assertIn(os.getppid(), chain)


def _wg():
    import importlib.util, sys
    from pathlib import Path
    name = "front_desk_workerguard_h106r3"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(
        name, Path(__file__).resolve().parent.parent / "front_desk" / "workerguard.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


if __name__ == "__main__":
    unittest.main()
