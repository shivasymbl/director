import json
import subprocess
import unittest
from unittest.mock import patch

from director import orca_app

NOW = 1_800_000_000
MS = NOW * 1000


def agent(pane="tab-a:leaf-a", **fields):
    return {"orcaSessionId": "sess-" + pane, "kind": "terminal", "agent": "claude", "state": "done",
            "worktreeId": "wt-1", "workspace": "feature", "repo": "demo", "paneKey": pane,
            "title": "Claude Code", "lastAssistantMessage": "Tests pass. Ship it?", "updatedAt": MS - 600_000,
            **fields}


def terminal(pane="tab-a:leaf-a", handle=None, **fields):
    tab, leaf = pane.split(":")
    return {"handle": handle or "term_" + tab, "tabId": tab, "leafId": leaf, "worktreeId": "wt-1",
            "worktreePath": "/repo", "title": "claude", "connected": True, "writable": True, **fields}


def collect(agents, terminals=None, **kw):
    live = orca_app.terminals({"terminals": terminals if terminals is not None else [
        terminal(a["paneKey"]) for a in agents if isinstance(a, dict) and a.get("paneKey")]})
    return orca_app.collect(agents, live, "term_self", NOW, **kw)


class OrcaTests(unittest.TestCase):
    def test_terminals_map_pane_keys_to_handles_and_reject_bad_rows(self):
        live = orca_app.terminals({"terminals": [terminal(), terminal("tab-b:leaf-b", exitCause={"kind": "exit"})]})
        self.assertEqual(live, {"tab-a:leaf-a": {"handle": "term_tab-a", "project": "/repo", "exited": False},
                                "tab-b:leaf-b": {"handle": "term_tab-b", "project": "/repo", "exited": True}})
        self.assertEqual(orca_app.terminals({"terminals": []}), {})
        for invalid in ({}, {"terminals": [None]}, {"terminals": [{"handle": "term_x", "tabId": "t"}]}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                orca_app.terminals(invalid)

    def test_only_stopped_terminal_agents_with_open_terminals_are_candidates(self):
        agents = [agent("self:leaf"), agent("busy:leaf", state="working"), agent("asleep:leaf"),
                  agent("chat:leaf", kind="chat"), agent("new:leaf", orcaSessionId=None),
                  agent("wait:leaf", state="waiting"), agent("block:leaf", state="blocked"), agent("done:leaf")]
        terminals = [terminal(a["paneKey"]) for a in agents if a["paneKey"] != "asleep:leaf"]
        terminals[0]["handle"] = "term_self"
        rows, skipped, errors, dropped = collect(agents, terminals)
        self.assertEqual({r["id"] for r in rows}, {"term_wait", "term_block", "term_done"})
        self.assertEqual(skipped + errors, [])
        self.assertEqual(dropped, {"chat": 1, "unnamed": 1, "self": 1, "closed": 1, "running": 1, "old": 0})
        waiting = next(r for r in rows if r["id"] == "term_wait")
        self.assertTrue(waiting["pending_interaction"])
        self.assertFalse(next(r for r in rows if r["id"] == "term_done")["pending_interaction"])
        self.assertEqual(waiting["title"], "demo · feature · claude")
        self.assertEqual(waiting["review_key"], "orca:claude:sess-wait:leaf")
        self.assertEqual((waiting["project"], waiting["idle_min"]), ("/repo", 10))
        self.assertTrue(waiting["ends_with_question"])
        self.assertEqual(waiting["last_agent_msg"], "Tests pass. Ship it?")

    def test_exited_terminal_overrides_the_last_hook_state(self):
        rows, _, _, dropped = collect([agent(state="working")], [terminal(exitCause={"kind": "exit", "code": 0})])
        self.assertEqual([r["status"] for r in rows], ["exited"])
        self.assertFalse(rows[0]["pending_interaction"])
        self.assertEqual(dropped["running"], 0)

    def test_recent_status_change_is_treated_as_possible_human_input(self):
        for age, excluded in [(179.99, True), (180, False), (600, False)]:
            with self.subTest(age=age):
                rows, skipped, errors, _ = collect([agent(updatedAt=MS - age * 1000)])
                self.assertEqual(skipped, ["term_tab-a"] if excluded else [])
                self.assertEqual(bool(rows), not excluded)
                self.assertEqual(errors, [])
        rows, _, _, _ = collect([agent()])
        self.assertTrue(rows[0]["input_history_known"])
        self.assertIsNone(rows[0]["user_at_ms"])
        self.assertEqual(rows[0]["input_bound_ms"], MS - 600_000)

    def test_hours_filter_uses_the_last_status_change(self):
        rows, _, _, dropped = collect([agent("a:1", updatedAt=MS - 7_200_000), agent("b:1")], hours=1)
        self.assertEqual([r["id"] for r in rows], ["term_b"])
        self.assertEqual(dropped["old"], 1)

    def test_malformed_agent_is_reported_without_hiding_others(self):
        rows, _, errors, _ = collect([agent("bad:1", state="sleeping"), agent("bad:2", updatedAt="soon"),
                                      None, agent("fine:1")])
        self.assertEqual([r["id"] for r in rows], ["term_fine"])
        self.assertEqual([e["id"] for e in errors], ["bad:1", "bad:2", None])
        self.assertTrue(all(e["error"] == "ValueError" for e in errors))
        with self.assertRaises(ValueError):
            collect({"agents": []}, [])

    def test_state_tracks_status_session_update_and_reply(self):
        live = {"handle": "term_a", "project": "/repo", "exited": False}
        base = orca_app.state(agent(), live)
        self.assertEqual(base, orca_app.state(agent(), live))
        self.assertEqual(base, orca_app.state(agent(title="renamed"), live))
        for changed in (agent(state="waiting"), agent(orcaSessionId="other"), agent(updatedAt=MS),
                        agent(lastAssistantMessage="Done.")):
            self.assertNotEqual(base, orca_app.state(changed, live))
        self.assertNotEqual(base, orca_app.state(agent(), {**live, "exited": True}))

    def test_cli_envelope_is_unwrapped_and_failures_are_errors(self):
        def run(stdout, code=0):
            return subprocess.CompletedProcess([], code, stdout=stdout, stderr="")
        envelope = json.dumps({"id": "1", "ok": True, "result": {"agents": []}, "_meta": {"runtimeId": "r"}})
        with patch("subprocess.run", return_value=run(envelope)) as called:
            self.assertEqual(orca_app.orca("agent", "list"), {"agents": []})
        self.assertEqual(called.call_args.args[0], ["orca", "agent", "list", "--json"])
        for stdout, code in ((envelope, 1), (json.dumps({"ok": False, "error": {"code": "x"}}), 0), ("[]", 0)):
            with self.subTest(stdout=stdout, code=code), patch("subprocess.run", return_value=run(stdout, code)):
                with self.assertRaises((RuntimeError, ValueError)):
                    orca_app.orca("agent", "list")

    def test_scan_reads_orca_only_and_reports_truncated_listings(self):
        calls = []

        def fake(*args):
            calls.append(args)
            if args == ("agent", "list"):
                return {"agents": [agent()], "truncated": True}
            return {"terminals": [terminal()], "totalCount": 1, "truncated": False}
        with patch("director.orca_app.orca", side_effect=fake):
            rows, skipped, errors, extras = orca_app.scan("term_self", NOW)
        self.assertEqual([r["id"] for r in rows], ["term_tab-a"])
        self.assertEqual(skipped, [])
        self.assertEqual(errors, [{"id": None, "error": "Truncated", "detail": "orca agent list is incomplete"}])
        self.assertEqual((extras["terminals"], extras["listed"]), (1, 1))
        self.assertEqual(calls, [("agent", "list"), ("terminal", "list")])


if __name__ == "__main__":
    unittest.main()
