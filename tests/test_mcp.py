import io
import json
from math import comb
from pathlib import Path
import unittest
from contextlib import nullcontext, redirect_stdout
from tempfile import TemporaryDirectory
from unittest.mock import patch

from solving_mtg.__main__ import main
from solving_mtg.mcp import Server, serve
from solving_mtg.native_replay import PortableReplay
from solving_mtg.tournament import Tournament


class ClosedTournament:
    def snapshot(self):
        return {"state": "ready", "matches_per_round": 2}

    def publish_ruleset(self, round_number, bot_id, ruleset):
        return {"round_number": round_number, "bot_id": bot_id, "version": ruleset["version"]}


class ProtocolTests(unittest.TestCase):
    def test_cli_and_mcp_register_a_bot_with_the_local_deck_validator(self):
        class LocalEngine:
            def version(self):
                return "local-fixture"

            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

            def __call__(self, request):
                return {"valid": request["validate_deck"]["main"] == {"Mountain": 60},
                        "error": "Unknown card"}

        with TemporaryDirectory() as directory:
            root = Path(directory)
            run = root / "run"
            deck = root / "deck.json"
            deck.write_text('{"main":{"Mountain":60},"sideboard":{}}')
            output = io.StringIO()
            with patch("solving_mtg.__main__.Engine", LocalEngine), redirect_stdout(output):
                with patch("sys.argv", ["solving_mtg", "--run", str(run), "init", "--name", "Pioneer", "--matches", "1"]):
                    self.assertEqual(main(), 0)
                with patch("sys.argv", ["solving_mtg", "--run", str(run), "register-bot", "burn", "--name", "Burn",
                                        "--archetype", "mono-red", "--deck", str(deck)]):
                    self.assertEqual(main(), 0)
            server = Server(Tournament(run), LocalEngine)
            state = server.call("tournament_status", {})
            self.assertTrue(state["save_replays"])
            self.assertEqual(state["bots"], {"burn": {"name": "Burn", "archetype": "mono-red"}})
            self.assertNotIn("decks", state)
            server.dispatch({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
            catalog = server.dispatch({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            self.assertIn("register_bot", [tool["name"] for tool in catalog["result"]["tools"]])
            with self.assertRaisesRegex(ValueError, "Unknown card"):
                server.call("register_bot", {"bot_id": "falso", "name": "Falso", "archetype": "unknown",
                                             "deck": {"main": {"Invalid": 60}}})
            self.assertNotIn("falso", server.call("tournament_status", {})["bots"])

            class DifferentEngine(LocalEngine):
                def version(self):
                    return "different-fixture"

            with self.assertRaisesRegex(ValueError, "binario"):
                Server(Tournament(run), DifferentEngine).call("register_bot", {
                    "bot_id": "another", "name": "Another", "archetype": "mono-red",
                    "deck": {"main": {"Mountain": 60}},
                })

    def test_capture_opt_in_plays_once_per_game_and_reuses_completed_checkpoint(self):
        class RecordingEngine:
            def __init__(self):
                self.requests = []
                self.fail_g2 = True

            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

            def version(self):
                return "recording-fixture"

            def __call__(self, _):
                raise AssertionError("The recording round sent a second simulation request")

            def stream_replay(self, request):
                self.requests.append(request)
                names = request["native_replay_names"]
                players = [{"playerId": f"P{seat}", "name": name} for seat, name in enumerate(names)]
                views = [{"myPlayerId": f"P{seat}", "myHand": {}, "players": players} for seat in range(2)]
                yield {"native_frame": {"cursor": 0, "t": 0, "kind": "opening", "views": views}}
                if self.fail_g2 and request["native_replay_id"].endswith("-g2"):
                    self.fail_g2 = False
                    raise OSError("archive interrupted")
                decisions = [
                    {"id": seat + 1, "seat": seat, "turn": 1, "decision": "priority", "fallback": True,
                     "chosen": {"type": "pass"}, "options": [{"type": "pass"}],
                     "observation": {"own_hand": [f"Private {seat}"]}} for seat in range(2)
                ]
                for cursor in (1, 2):
                    yield {"native_frame": {"cursor": cursor, "t": 300 * cursor, "kind": "decision",
                                            "decision_id": cursor, "views": views}}
                yield {"native_frame": {"cursor": 3, "t": 900, "kind": "final", "views": views}}
                yield {"status": "complete", "winner": 0, "turns": 1, "seen": [[], []],
                       "hands": [{}, {}], "decisions": decisions, "native_replay": {"version": 1}}

        with TemporaryDirectory() as directory:
            path = Path(directory) / "run"
            fixture = RecordingEngine()
            stdout = io.StringIO()
            with patch("solving_mtg.__main__.Engine", lambda: fixture), redirect_stdout(stdout), patch("sys.argv", [
                "solving_mtg", "--run", str(path), "init", "--matches", "1", "--save-replays",
            ]):
                self.assertEqual(main(), 0)
            self.assertTrue(json.loads((path / "tournament.json").read_text())["save_replays"])
            tournament = Tournament(path)
            for bot in ("burn", "uw"):
                tournament.publish_ruleset(1, bot, {"id": bot, "version": "v1", "archetype": bot, "rules": []})
            server = Server(tournament, lambda: fixture)
            self.assertEqual(server.call("run_round", {"round_number": 1})["status"], "running")
            archive = path / "replays"
            game_one = archive / "r1-c1-m1-g1.playmat-replay.zip"
            game_two = archive / "r1-c1-m1-g2.playmat-replay.zip"
            first_saved = game_one.read_bytes()
            self.assertFalse(game_two.exists())
            pending = json.loads((path / "round-1-checkpoints" / "r1-c1-m1.json").read_text())
            self.assertEqual([row["status"] for row in pending["games"]], ["complete", "error"])

            reopened = Server(Tournament(path), lambda: fixture)
            self.assertEqual(reopened.call("run_round", {"round_number": 1})["status"], "closed")
            self.assertEqual([request["native_replay_id"] for request in fixture.requests], [
                "r1-c1-m1-g1", "r1-c1-m1-g2", "r1-c1-m1-g2",
            ])
            self.assertEqual(fixture.requests[1], fixture.requests[2])
            self.assertEqual(game_one.read_bytes(), first_saved)
            portable = PortableReplay(game_two)
            self.assertEqual(portable.game["id"], "r1-c1-m1-g2")
            self.assertEqual(portable.evaluator_page(2, 1)["events"][0]["decision"]["actor"], "uw")
            detail = reopened.call("read_game", {"round_number": 1, "bot_id": "burn", "game_id": "r1-c1-m1-g2"})
            self.assertIn("Private 0", json.dumps(detail))
            self.assertNotIn("Private 1", json.dumps(detail))
            self.assertNotIn("playmat-replay.zip", json.dumps(detail))

    def test_discovery_and_real_tool_dispatch_over_stdio(self):
        messages = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "tournament_status"}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {
                "name": "submit_ruleset", "arguments": {"round_number": 2, "bot_id": "burn", "ruleset": {"version": "v2"}}
            }},
        ]
        incoming = io.StringIO("\n".join(map(json.dumps, messages)) + "\n")
        outgoing = io.StringIO()
        serve(Server(ClosedTournament(), lambda: nullcontext()), incoming, outgoing)
        first, catalog, status, submission = map(json.loads, outgoing.getvalue().splitlines())
        self.assertEqual(first["result"]["protocolVersion"], "2025-11-25")
        names = {tool["name"] for tool in catalog["result"]["tools"]}
        self.assertTrue({"query_round", "read_game", "submit_ruleset", "run_round", "mulligan_lab"}.issubset(names))
        self.assertEqual(status["result"]["structuredContent"]["matches_per_round"], 2)
        self.assertEqual(submission["result"]["structuredContent"]["version"], "v2")

    def test_rejects_unknown_arguments_and_does_not_answer_notifications(self):
        server = Server(ClosedTournament(), lambda: nullcontext())
        server.dispatch({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}})
        self.assertIsNone(server.dispatch({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        result = server.dispatch({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
            "name": "tournament_status", "arguments": {"path": "/unrelated"}
        }})
        self.assertTrue(result["result"]["isError"])

    def test_mulligan_lab_works_over_stdio_without_loading_the_engine(self):
        with TemporaryDirectory() as path:
            tournament = Tournament.create(path, matches_per_round=1, seed=2, decks={
                "a": {"main": {"Mountain": 60}, "sideboard": {"Answer": 4}},
                "b": {"main": {"Island": 60}},
            })

            def engine():
                self.fail("Probability queries should not start the game engine")

            messages = [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
                    "name": "mulligan_lab", "arguments": {
                        "bot_id": "a", "requirements": [{"cards": ["Answer"]}], "turns": [2],
                        "sideboard_plans": [{"id": "bring-answer", "in": {"Answer": 4}, "out": {"Mountain": 4}}],
                    },
                }},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
                    "name": "mulligan_lab", "arguments": {"bot_id": "a", "requirements": [{"cards": []}]},
                }},
            ]
            outgoing = io.StringIO()
            serve(Server(tournament, engine), io.StringIO("\n".join(map(json.dumps, messages))), outgoing)
            _, report, invalid = map(json.loads, outgoing.getvalue().splitlines())
            self.assertIn("structuredContent", report["result"], report)
            payload = report["result"]["structuredContent"]
            main, candidate = payload["scenarios"]
            self.assertEqual((main["id"], candidate["id"]), ("preboard", "bring-answer"))
            self.assertEqual(main["probabilities"]["opening"]["favorable"], "0")
            opening = candidate["probabilities"]["opening"]
            self.assertEqual((opening["favorable"], opening["total"]),
                             (str(comb(60, 7) - comb(56, 7)), str(comb(60, 7))))
            self.assertNotIn("Island", json.dumps(payload))
            self.assertTrue(invalid["result"]["isError"])

    def test_rule_analytics_use_exactly_one_round_or_training_source(self):
        class ArchiveTournament(ClosedTournament):
            def read_round(self, number):
                return {"round": number}

        from solving_mtg.mcp import TOOLS
        self.assertTrue({"run_training", "rule_stats", "find_rule_activations", "decision_stats"} <= TOOLS.keys())
        server = Server(ArchiveTournament(), nullcontext)
        with patch("solving_mtg.rule_analytics.rule_stats", return_value={"rules": []}) as report:
            self.assertEqual(server.call("rule_stats", {"bot_id": "a", "round_number": 1}), {"rules": []})
            report.assert_called_once_with({"round": 1}, bot_id="a")
            with patch("solving_mtg.training.read_training", return_value={"round": 0}) as training:
                server.call("rule_stats", {"bot_id": "a", "training_id": "t-x"})
                training.assert_called_once_with(server.tournament, "t-x")
                report.assert_called_with({"round": 0}, bot_id="a")
            for source in ({}, {"round_number": 1, "training_id": "t-x"}):
                with self.assertRaisesRegex(ValueError, "exactly one"):
                    server.call("rule_stats", {"bot_id": "a", **source})

    def test_decision_matchup_cursor_pages_across_independent_mcp_connections(self):
        chosen = {"id": "option-1", "type": "card", "card": "Fatal Push", "zone": "hand"}
        alternatives = [chosen, {"id": "option-2", "type": "pass"}]
        games = [
            {"id": f"g{index}", "game_number": 1, "winner": winner, "status": "complete",
             "request": {"first": 0}, "decisions": [
                 {"id": 1, "seat": 0, "decision": "priority", "step": "BEGIN_COMBAT",
                  "rule_id": rule, "options": alternatives, "chosen": chosen,
                  "observation": {"source_card": "Source", "own_hand": ["private"]}},
             ]} for index, (winner, rule) in enumerate([(1, "expensive"), (0, "efficient")], 1)
        ]
        archive = {
            "round": 1, "status": "closed",
            "rulesets": {name: {"archetype": name, "version": 1} for name in ("a", "b")},
            "confrontations": [{"bots": ["a", "b"], "matches": [
                {"id": f"m{index}", "games": [game]} for index, game in enumerate(games, 1)
            ]}],
        }

        class ArchiveTournament(ClosedTournament):
            def read_round(self, number):
                self.asserted_number = number
                return archive

        arguments = {"bot_id": "a", "round_number": 1, "limit": 1, "example_limit": 0,
                     "source_card": "Source", "chosen_card": "Fatal Push"}

        def read_page(**args):
            server = Server(ArchiveTournament(), nullcontext)
            server.dispatch({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
            result = server.dispatch({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
                "name": "decision_matchup_stats", "arguments": {**arguments, **args},
            }})["result"]
            self.assertNotIn("isError", result, result)
            self.assertEqual(server.tournament.asserted_number, 1)
            return result["structuredContent"]

        first = read_page()
        self.assertEqual(first["rows"][0]["rule_id"], "expensive")
        self.assertEqual(first["rows"][0]["examples"], [])
        second = read_page(cursor=first["next_cursor"])
        self.assertEqual(second["rows"][0]["rule_id"], "efficient")
        self.assertIsNone(second["next_cursor"])
        self.assertNotIn("private", json.dumps(second))

    def test_compare_lines_reuses_training_and_round_archives_over_stdio(self):
        training_id = "t-" + "a" * 24
        request = {"seed": 428163, "rulesets": [{"version": "archived"}], "first": 1}
        game = {"id": "g1", "decisions": [{"id": 3, "seat": 0}, {"id": 4, "seat": 1}], "request": request}
        archive = {"status": "closed", "settings": {"engine_version": "archived-engine"},
                   "confrontations": [{"bots": ["a", "b"], "matches": [{"games": [game]}]}]}

        class ReplayEngine:
            def __init__(self):
                self.requests = []
                self.fingerprint = "archived-engine"

            def version(self):
                return self.fingerprint

            def __call__(self, replay_request):
                self.requests.append(replay_request)
                applied = "override" in replay_request
                return {"status": "complete", "winner": int(applied), "turns": 7 + int(applied),
                        "override_applied": applied, "private_request": replay_request}

        with TemporaryDirectory() as path:
            root = Path(path)
            (root / "round-1.json").write_text(json.dumps({**archive, "round": 1}), encoding="utf-8")
            (root / "training").mkdir()
            training = root / "training" / f"{training_id}.json"
            training.write_text(json.dumps({**archive, "round": 0, "stage": "training", "training_id": training_id}),
                                encoding="utf-8")
            original_archive = training.read_bytes()
            engine = ReplayEngine()
            server = Server(Tournament(root), lambda: nullcontext(engine))
            args = {"bot_id": "a", "game_id": "g1", "decision_id": 3, "alternatives": [{"type": "pass"}]}
            calls = [
                {**args, "training_id": training_id}, {**args, "round_number": 1},
                {**args, "training_id": training_id, "decision_id": 4},
                {**args, "training_id": training_id, "round_number": 1}, args,
                {**args, "training_id": training_id, "bot_id": "observer"},
            ]
            messages = [{"jsonrpc": "2.0", "id": 1, "method": "initialize"}] + [
                {"jsonrpc": "2.0", "id": number, "method": "tools/call",
                 "params": {"name": "compare_lines", "arguments": arguments}}
                for number, arguments in enumerate(calls, 2)
            ]
            outgoing = io.StringIO()
            serve(server, io.StringIO("\n".join(map(json.dumps, messages))), outgoing)
            _, review, official, wrong_seat, both, neither, observer = map(json.loads, outgoing.getvalue().splitlines())
            expected = {"mode": "retrospective_original_seed", "game_id": "g1", "decision_id": 3,
                        "original": {"status": "complete", "winner": 0, "turns": 7},
                        "alternatives": [{"choice": {"type": "pass"}, "applied": True, "status": "complete",
                                          "winner": 1, "turns": 8}]}
            self.assertEqual(review["result"]["structuredContent"], expected)
            self.assertEqual(official["result"]["structuredContent"], expected)
            for failure, reason in [(wrong_seat, "outside"), (both, "exactly one"), (neither, "exactly one"),
                                    (observer, "did not play")]:
                self.assertTrue(failure["result"]["isError"])
                self.assertIn(reason, failure["result"]["content"][0]["text"])
            replayed_pair = [request, {**request, "override": {"decision_id": 3, "then": {"type": "pass"}}}]
            self.assertEqual(engine.requests, replayed_pair * 2)
            self.assertEqual(training.read_bytes(), original_archive)
            self.assertNotIn("428163", outgoing.getvalue())

            engine.fingerprint = "other-engine"
            with self.assertRaisesRegex(ValueError, "mismo binario"):
                server.call("compare_lines", calls[0])
            self.assertEqual(engine.requests, replayed_pair * 2)


if __name__ == "__main__":
    unittest.main()
