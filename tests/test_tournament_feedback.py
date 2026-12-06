import io
import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

from solving_mtg.mcp import Server, serve
from solving_mtg.tournament import Tournament


def unused_engine():
    raise AssertionError("Feedback must not start the tournament engine")


def finding(**changes):
    return {
        "reporter": "greasefang-agent", "category": "replay", "bot_id": "greasefang", "round_number": 1,
        "title": "The ability appears before its cost",
        "expected": "The replay shows tapped creatures once the activation has been paid.",
        "observed": "The stack has the ability before the creatures appear tapped.",
        "evidence": {"game_id": "r1-c2-m2-g1", "decision_id": 145, "frame": 175},
        **changes,
    }


class TournamentFeedbackTest(unittest.TestCase):
    def setUp(self):
        run = TemporaryDirectory()
        self.addCleanup(run.cleanup)
        self.run = Path(run.name)
        self.server = Server(Tournament(self.run), unused_engine)

    def test_an_agent_can_report_and_read_replay_evidence_over_mcp_stdio(self):
        incoming = io.StringIO("\n".join(map(json.dumps, [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
                "name": "report_tournament_feedback", "arguments": finding(),
            }},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {
                "name": "list_tournament_feedback", "arguments": {"round_number": 1},
            }},
        ])))
        outgoing = io.StringIO()
        serve(self.server, incoming, outgoing)
        _, catalog, filed, listed = map(json.loads, outgoing.getvalue().splitlines())
        self.assertTrue({"report_tournament_feedback", "list_tournament_feedback", "review_tournament_feedback"}
                        <= {tool["name"] for tool in catalog["result"]["tools"]})
        result = filed["result"]["structuredContent"]
        self.assertEqual(result["status"], "open")
        self.assertFalse(result["duplicate"])
        self.assertEqual(listed["result"]["structuredContent"]["rows"][0]["evidence"], {
            **finding()["evidence"], "replay_path": "/replay/r1-c2-m2-g1?round=1&frame=175",
        })
        self.assertEqual((self.run / "feedback.sqlite3").stat().st_mode & 0o777, 0o600)
        self.assertFalse((self.run / "tournament.json").exists())

    def test_retries_are_idempotent_across_independent_callers(self):
        def report(index):
            title = "Same broad symptom" if index < 6 else f"Independent symptom {index}"
            return Server(Tournament(self.run), unused_engine).call("report_tournament_feedback", finding(title=title))

        with ThreadPoolExecutor(max_workers=8) as pool:
            reports = list(pool.map(report, range(12)))
        self.assertEqual(len({report["feedback_id"] for report in reports[:6]}), 1)
        self.assertEqual(sum(report["duplicate"] for report in reports), 5)
        self.assertEqual(len(self.server.call("list_tournament_feedback", {})["rows"]), 7)

    def test_review_filters_and_keyset_pagination_keep_results_small(self):
        report = lambda **changes: self.server.call("report_tournament_feedback", finding(**changes))
        first = report(title="First")
        second = report(title="Second")
        discarded = report(title="Third", category="ruleset")
        filters = {"category": "replay", "status": "open", "bot_id": "greasefang", "round_number": 1, "limit": 1}
        page = self.server.call("list_tournament_feedback", filters)
        self.assertEqual([row["feedback_id"] for row in page["rows"]], [first["feedback_id"]])
        cursor = page["next_cursor"]
        page = self.server.call("list_tournament_feedback", {**filters, "cursor": cursor})
        self.assertEqual([row["feedback_id"] for row in page["rows"]], [second["feedback_id"]])
        self.assertIsNone(page["next_cursor"])
        with self.assertRaisesRegex(ValueError, "cursor"):
            self.server.call("list_tournament_feedback", {**filters, "status": "resolved", "cursor": cursor})

        update = {"feedback_id": first["feedback_id"], "reviewer": "organizer", "status": "resolved",
                  "expected_status": "open", "resolution": "Verified the fix with the archived position.",
                  "follow_up": "tests/test_replay.py:21"}
        review = self.server.call("review_tournament_feedback", update)
        self.assertEqual(review["status"], "resolved")
        self.assertEqual(self.server.call("review_tournament_feedback", update), review)
        with self.assertRaisesRegex(ValueError, "status"):
            self.server.call("review_tournament_feedback", {**update, "status": "dismissed"})
        result = self.server.call("list_tournament_feedback", {"status": "resolved"})
        self.assertEqual(result["rows"][0]["review"]["follow_up"], "tests/test_replay.py:21")
        self.assertEqual({row["feedback_id"] for row in self.server.call("list_tournament_feedback", {
            "status": "open",
        })["rows"]}, {second["feedback_id"], discarded["feedback_id"]})

    def test_validates_scope_and_uses_only_allowlisted_evidence(self):
        self.assertEqual(self.server.call("list_tournament_feedback", {}), {"rows": [], "next_cursor": None})
        self.assertFalse((self.run / "feedback.sqlite3").exists())
        cases = (
            (finding(evidence={"game_id": "r1-c2-m2-g1", "raw_log": "Private content"}), "evidence"),
            (finding(evidence={"game_id": "https://bad.test/replay?state=value"}), "game_id"),
            (finding(evidence={"frame": 175}), "game_id"),
            (finding(evidence={"tool_name": "read_game"}), "call_id"),
            (finding(evidence={"game_id": "r2-c2-m2-g1", "decision_id": 145}), "round_number"),
            (finding(training_id="training-xyz"), "round_number"),
            (finding(observed="x\ny"), "observed"),
            (finding(title="x" * 121), "title"),
        )
        for arguments, message in cases:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                self.server.call("report_tournament_feedback", arguments)
        self.assertFalse((self.run / "feedback.sqlite3").exists())
        self.server.call("report_tournament_feedback", finding(
            category="mcp", round_number=None, training_id="training-xyz",
            evidence={"tool_name": "read_game", "call_id": "call_1234"},
        ))
        self.assertEqual(self.server.call("list_tournament_feedback", {"training_id": "training-xyz"})["rows"][0][
            "evidence"], {"tool_name": "read_game", "call_id": "call_1234"})


if __name__ == "__main__":
    unittest.main()
