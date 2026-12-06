from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event, Lock, get_ident
import unittest

from solving_mtg.tournament import Tournament, play_match, rank_confrontations, score_confrontation


DECKS = {
    "burn": {"main": {"Mountain": 59, "Bolt": 1}, "sideboard": {"Artifact Hate": 1, "Graveyard Hate": 1}},
    "uw": {"main": {"Island": 60}, "sideboard": {}},
}


def ruleset(bot, *, version=1, sideboard=()):
    return {"id": bot, "version": version, "archetype": bot, "rules": [], "sideboard": list(sideboard)}


def game(winner, *, seen=None, status="complete", profiles=None):
    result = {"turns": 7, "status": status, "winner": winner, "seen": seen or [[], []], "hands": [], "decisions": []}
    if profiles is not None:
        result["profiles"] = profiles
    return result


class ScriptedGames:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.requests = []

    def __call__(self, request):
        self.requests.append(deepcopy(request))
        response = next(self.responses)
        if isinstance(response, BaseException):
            raise response
        return response


class MatchTests(unittest.TestCase):
    def play(self, adapter, rules=None, **kwargs):
        return play_match(
            decks=list(DECKS.values()), rulesets=rules or [ruleset("burn"), ruleset("uw")],
            seed=792, first=1, play_game=adapter, **kwargs,
        )

    def test_bo3_carries_visible_evidence_and_swaps_after_g1(self):
        burn = ruleset("burn", sideboard=[{
            "id": "spot-artifact", "when": {"opponent_has_played": ["Artifact"]},
            "in": {"Artifact Hate": 1}, "out": {"Bolt": 1},
        }])
        adapter = ScriptedGames(game(0, seen=[["Artifact"], ["Bolt"]]), game(None, seen=[["Cantrip"], []]), game(1), game(0))

        result = self.play(adapter, [burn, ruleset("uw")])

        self.assertEqual((result["status"], result["winner"], result["wins"]), ("complete", 0, [2, 1]))
        self.assertEqual([item["game_number"] for item in result["games"]], [1, 2, 3, 4])
        self.assertEqual([request["first"] for request in adapter.requests], [1, 1, 1, 0])
        self.assertEqual(adapter.requests[0]["prior_seen"], [[], []])
        self.assertFalse(adapter.requests[0]["open_archetypes"])
        self.assertEqual(adapter.requests[0]["decks"][0], DECKS["burn"])
        for request in adapter.requests[1:]:
            self.assertEqual(request["decks"][0], {
                "main": {"Mountain": 59, "Artifact Hate": 1}, "sideboard": {"Graveyard Hate": 1, "Bolt": 1},
            })
        self.assertEqual(adapter.requests[2]["prior_seen"], [["Artifact", "Cantrip"], ["Bolt"]])
        self.assertEqual(result["games"][1]["sideboard_plans"], ["spot-artifact", None])
        self.assertEqual(result["games"][2]["sideboard_plans"], [None, None])
        self.assertEqual(len({request["seed"] for request in adapter.requests}), 4)

    def test_blind_g1_reveals_archetype_before_sideboard_and_mulligan_of_each_later_game(self):
        burn = ruleset("burn", sideboard=[{
            "id": "spot-artifact", "when": {"opponent_has_played": ["Artifact"]},
            "in": {"Graveyard Hate": 1}, "out": {"Bolt": 1},
        }, {
            "id": "uw-tech", "when": {"opponent_is_archetype": "uw"},
            "in": {"Artifact Hate": 1}, "out": {"Bolt": 1},
        }])
        adapter = ScriptedGames(game(0), game(1), game(0))

        result = self.play(adapter, [burn, ruleset("uw")])

        self.assertEqual([request["open_archetypes"] for request in adapter.requests], [False, True, True])
        self.assertTrue(all(request["prior_seen"] == [[], []] for request in adapter.requests))
        self.assertEqual([entry["sideboard_plans"][0] for entry in result["games"]], [None, "uw-tech", None])
        self.assertIn("Artifact Hate", result["games"][1]["request"]["decks"][0]["main"])

    def test_legacy_running_round_sideboard_uses_inference(self):
        burn = ruleset("burn", sideboard=[{
            "id": "uw-tech", "when": {"opponent_is_archetype": "uw"},
            "in": {"Artifact Hate": 1}, "out": {"Bolt": 1},
        }])
        adapter = ScriptedGames(
            game(0, profiles=[{"archetype": "uw", "basis": "unknown"}, {"archetype": None, "basis": "unknown"}]),
            game(1, profiles=[{"archetype": "uw", "basis": "inferred"}, {"archetype": None, "basis": "unknown"}]),
            game(0),
        )

        result = self.play(adapter, [burn, ruleset("uw")], postboard_archetypes=False)

        self.assertIsNone(result["games"][1]["sideboard_plans"][0])
        self.assertEqual(result["games"][2]["sideboard_plans"][0], "uw-tech")
        self.assertEqual([request["open_archetypes"] for request in adapter.requests], [False, False, False])

    def test_open_sideboard_can_use_declared_archetype_after_game_one(self):
        burn = ruleset("burn", sideboard=[{
            "id": "uw-tech", "when": {"opponent_is_archetype": "uw"},
            "in": {"Artifact Hate": 1}, "out": {"Bolt": 1},
        }])
        adapter = ScriptedGames(game(0), game(0))
        result = self.play(adapter, [burn, ruleset("uw")], open_archetypes=True)
        self.assertEqual([entry["sideboard_plans"][0] for entry in result["games"]], [None, "uw-tech"])
        self.assertEqual([request["open_archetypes"] for request in adapter.requests], [True, True])

    def test_infeasible_plan_does_not_change_the_registered_card_pool(self):
        burn = ruleset("burn", sideboard=[
            {"id": "cannot-in", "in": {"Bolt": 1}, "out": {"Mountain": 1}},
            {"id": "can-in", "in": {"Artifact Hate": 1}, "out": {"Bolt": 1}},
        ])
        result = self.play(ScriptedGames(game(0), game(0)), [burn, ruleset("uw")])
        self.assertEqual(result["games"][1]["sideboard_plans"][0], "can-in")

    def test_yorion_remains_the_declared_companion_of_postboard_lists(self):
        deck = {"main": {"Island": 80}, "sideboard": {"Yorion, Sky Nomad": 1, "Counter": 1},
                "companion": "Yorion, Sky Nomad"}
        plans = [
            {"id": "would-shrink", "in": {"Counter": 1}, "out": {"Island": 2}},
            {"id": "would-use-companion", "in": {"Yorion, Sky Nomad": 1}, "out": {"Island": 1}},
            {"id": "legal", "in": {"Counter": 1}, "out": {"Island": 1}},
        ]
        adapter = ScriptedGames(game(0), game(0))
        match = play_match(decks=[deck, DECKS["burn"]], rulesets=[ruleset("uw", sideboard=plans), ruleset("burn")],
                           seed=18, first=0, play_game=adapter)
        self.assertEqual(match["games"][1]["sideboard_plans"][0], "legal")
        for request in adapter.requests:
            self.assertEqual(request["decks"][0]["companion"], "Yorion, Sky Nomad")
            self.assertEqual(request["decks"][0]["sideboard"]["Yorion, Sky Nomad"], 1)
            self.assertEqual(sum(request["decks"][0]["main"].values()), 80)

    def test_invalid_declaration_is_rejected_before_play(self):
        for main, side, companion in ((79, {"Yorion, Sky Nomad": 1}, "Yorion, Sky Nomad"),
                                      (80, {}, "Yorion, Sky Nomad"),
                                      (80, {"Lurrus of the Dream-Den": 1}, "Lurrus of the Dream-Den")):
            deck = {"main": {"Island": main}, "sideboard": side, "companion": companion}
            with self.subTest(companion=companion, main=main), self.assertRaisesRegex(ValueError, "companion"):
                play_match(decks=[deck, DECKS["burn"]], rulesets=[ruleset("uw"), ruleset("burn")], seed=9, first=0,
                           play_game=lambda _: self.fail("played an invalid declaration"))

    def test_turn_limit_and_maximum_game_count_remain_technical(self):
        turn_limit = self.play(ScriptedGames(game(0), game(None, status="turn_limit")))
        game_limit = self.play(ScriptedGames(game(None), game(None)), game_cap=2)
        self.assertEqual((turn_limit["status"], turn_limit["winner"], turn_limit["wins"]), ("turn_limit", None, [1, 0]))
        self.assertEqual((game_limit["status"], game_limit["winner"], game_limit["wins"]), ("game_limit", None, [0, 0]))


class ScoringTests(unittest.TestCase):
    def test_exact_draw_band_includes_edges_with_half_points(self):
        for burn, uw, draws, winner in [(501, 499, 0, None), (499, 501, 0, None), (502, 498, 0, 0), (498, 502, 0, 1), (500, 498, 2, None), (501, 498, 1, 0)]:
            with self.subTest(burn=burn, uw=uw, draws=draws):
                matches = [{"status": "complete", "winner": seat} for seat in [0] * burn + [1] * uw + [None] * draws]
                score = score_confrontation(matches, 1_000)
                self.assertEqual((score["status"], score["winner"], score["draws"]), ("complete", winner, draws))

    def test_incomplete_match_does_not_become_a_draw_or_close_a_confrontation(self):
        score = score_confrontation([{"status": "complete", "winner": 0}, {"status": "turn_limit", "winner": None}], 2)
        self.assertEqual((score["status"], score["winner"], score["draws"], score["incomplete"]), ("pending", None, 0, 1))

    def test_exact_percentages_are_not_classified_using_display_rounding(self):
        for winners, expected in [([0] * 5010 + [1] * 4989 + [None], 0), ([0] * 4989 + [1] * 5010 + [None], 1)]:
            score = score_confrontation([{"status": "complete", "winner": winner} for winner in winners], 10_000)
            self.assertEqual(score["winner"], expected)

    def test_final_minitable_counts_direct_wins_and_can_share_first(self):
        def cross(pair, winner):
            return {"bots": pair, "score": {"status": "complete", "winner": winner}}

        tied = [cross(["a", "b"], 0), cross(["b", "c"], 0), cross(["a", "c"], 1)]
        self.assertEqual([(row["bot_id"], row["position"]) for row in rank_confrontations(["a", "b", "c"], tied)], [("a", 1), ("b", 1), ("c", 1)])
        broken = [cross(["a", "b"], 0), cross(["a", "c"], 1), cross(["b", "c"], 0), cross(["a", "d"], 0), cross(["b", "d"], 0), cross(["c", "d"], 1)]
        self.assertEqual([(row["bot_id"], row["position"]) for row in rank_confrontations(["a", "b", "c", "d"], broken)], [("a", 1), ("b", 2), ("d", 3), ("c", 4)])


class TournamentTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        self.tournament = Tournament.create(self.path, decks=DECKS, matches_per_round=2, seed=23)

    def publish(self, round_number, *, version=1):
        self.tournament.publish_ruleset(round_number, "burn", ruleset("burn", version=version))
        self.tournament.publish_ruleset(round_number, "uw", ruleset("uw"))

    def test_eight_bots_play_five_practice_rounds_then_a_manual_final(self):
        tournament = Tournament.create(self.path / "six", name="Eight bots", matches_per_round=1,
                                       practice_rounds=5, seed=42)
        bots = [f"bot-{seat}" for seat in range(8)]
        for bot in bots:
            tournament.register_bot(bot_id=bot, name=bot, archetype=bot, deck=DECKS["burn"])
            tournament.publish_ruleset(1, bot, ruleset(bot))
        with self.assertRaisesRegex(ValueError, "previous round"):
            tournament.run_round(2, lambda _: self.fail("started without closing its predecessor"))
        self.assertEqual(tournament.snapshot()["practice_rounds"], 5)
        for number in range(1, 7):
            result = tournament.run_round(number, lambda request: game(1 if number == 6 else 0))
            self.assertEqual(result["status"], "closed")
            self.assertEqual(result["stage"], "final" if number == 6 else "practice")
            self.assertEqual(len(result["confrontations"]), 28)
            snapshot = tournament.snapshot()
            if number < 6:
                self.assertEqual(snapshot["standings"], [])
                self.assertEqual(snapshot["rounds"][number]["status"], "draft")
        self.assertEqual(snapshot["standings"][0]["bot_id"], bots[-1])
        with self.assertRaises(ValueError):
            tournament.run_round(7, lambda _: self.fail("started after the final"))

    def test_round_deck_and_ruleset_are_one_immutable_version(self):
        tournament = Tournament.create(self.path / "versions", name="Deck revisions", decks=DECKS,
                                       matches_per_round=1, seed=23)
        for bot in DECKS:
            tournament.publish_ruleset(1, bot, ruleset(bot))
        tournament.run_round(1, lambda _: game(0))
        changed = {"main": {"Mountain": 59, "New Threat": 1}, "sideboard": {"Bolt": 1}}
        with self.assertRaisesRegex(ValueError, "immutable"):
            tournament.publish_ruleset(2, "burn", ruleset("burn"), deck=changed)
        with self.assertRaisesRegex(ValueError, "registered count"):
            tournament.publish_ruleset(2, "burn", ruleset("burn", version=2, sideboard=[{
                "id": "old-pool", "in": {"Artifact Hate": 1}, "out": {"Mountain": 1},
            }]), deck=changed)
        revised = ruleset("burn", version=2)
        tournament.publish_ruleset(2, "burn", revised, deck=changed)
        self.assertEqual(tournament.decks_for_round(2)["burn"], changed)
        with self.assertRaisesRegex(ValueError, "immutable"):
            tournament.publish_ruleset(2, "burn", revised, deck=DECKS["burn"])
        interrupted = ScriptedGames(game(0), OSError("temporary failure"))
        self.assertEqual(tournament.run_round(2, interrupted)["status"], "running")
        with self.assertRaisesRegex(ValueError, "frozen"):
            tournament.publish_ruleset(2, "burn", ruleset("burn", version=3), deck=changed)
        resumed = ScriptedGames(game(0))
        reopened = Tournament(tournament.path)
        self.assertEqual(reopened.run_round(2, resumed)["status"], "closed")
        self.assertEqual(resumed.requests, [interrupted.requests[1]])
        self.assertEqual(resumed.requests[0]["decks"][0], changed)
        reopened.run_round(3, lambda _: game(0))
        self.assertEqual(reopened.read_round(3)["rulesets"]["burn"], revised)
        self.assertEqual(reopened.decks_for_round(3)["burn"], changed)
        self.assertEqual(reopened.read_round(1)["settings"]["decks"], DECKS)
        self.assertEqual(reopened.settings()["decks"], DECKS)

    def test_long_league_keeps_only_results_in_the_round_index_and_reads_private_checkpoints(self):
        tournament = Tournament.create(self.path / "indexed", name="Indexed", decks=DECKS,
                                       matches_per_round=1, practice_rounds=5, seed=23)
        for bot in DECKS:
            tournament.publish_ruleset(1, bot, ruleset(bot))
        played = {**game(0), "decisions": [{"id": 12, "seat": 0, "private": "UNPUBLISHED_TRACE"}]}
        tournament.run_round(1, ScriptedGames(played, OSError("retry requested")))
        index_path = tournament.path / "round-1.json"
        self.assertNotIn("UNPUBLISHED_TRACE", index_path.read_text())
        reopened = Tournament(tournament.path)
        self.assertEqual(reopened.run_round(1, ScriptedGames(played))["status"], "closed")
        self.assertNotIn("UNPUBLISHED_TRACE", index_path.read_text())
        matches = reopened.read_round(1)["confrontations"][0]["matches"]
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["games"][1]["decisions"][0]["private"], "UNPUBLISHED_TRACE")
        request = reopened.game_request(1, "r1-c1-m1-g2", "burn", 12)
        self.assertEqual(request, matches[0]["games"][1]["request"])
        self.assertNotIn("UNPUBLISHED_TRACE", json.dumps(reopened.snapshot()))
        self.assertIn("UNPUBLISHED_TRACE", json.dumps(reopened.snapshot(include_private=True)))

    def test_local_roster_freezes_and_unchanged_rulesets_follow_to_the_next_round(self):
        path = self.path / "local"
        tournament = Tournament.create(path, name="Pioneer local", matches_per_round=1, seed=23)
        local_id = tournament.snapshot()["local_id"]
        with self.assertRaisesRegex(ValueError, "at least two"):
            tournament.run_round(1, lambda _: self.fail("an empty roster started"))

        burn = {"bot_id": "burn", "name": "Mono Red", "archetype": "burn", "deck": DECKS["burn"]}
        opponent = {"bot_id": "uw", "name": "Azorius", "archetype": "uw", "deck": DECKS["uw"]}
        tournament.register_bot(**burn)
        with self.assertRaisesRegex(ValueError, "at least two"):
            tournament.run_round(1, lambda _: self.fail("a one-bot roster started"))
        tournament.register_bot(**opponent)
        reopened = Tournament.create(path, name="Pioneer local", matches_per_round=1, seed=23)
        self.assertEqual(reopened.snapshot()["local_id"], local_id)
        self.assertEqual(reopened.snapshot()["bots"]["burn"], {"name": "Mono Red", "archetype": "burn"})

        with self.assertRaisesRegex(ValueError, "archetype"):
            reopened.publish_ruleset(1, "burn", {**ruleset("burn"), "archetype": "uw"})
        with self.assertRaisesRegex(ValueError, "already exists"):
            reopened.register_bot(**{**burn, "name": "Another name"})
        with self.assertRaisesRegex(ValueError, "already exists"):
            reopened.register_bot(**{**opponent, "bot_id": "copy", "name": "mOnO rEd"})
        with self.assertRaisesRegex(ValueError, "bot id"):
            reopened.register_bot(**{**opponent, "bot_id": "../unsafe"})

        for bot in DECKS:
            reopened.publish_ruleset(1, bot, ruleset(bot))
        first = ScriptedGames(OSError("engine interrupted"))
        self.assertEqual(reopened.run_round(1, first)["status"], "running")
        with self.assertRaisesRegex(ValueError, "frozen"):
            reopened.register_bot(**{**opponent, "bot_id": "third", "name": "Third bot"})
        self.assertEqual(reopened.register_bot(**burn)["bot_id"], "burn")
        self.assertEqual(reopened.run_round(1, ScriptedGames(game(0), game(0)))["status"], "closed")

        reopened.publish_ruleset(2, "uw", ruleset("uw", version=2))
        practice = ScriptedGames(game(1), game(1))
        reopened.run_round(2, practice)
        self.assertEqual([item["version"] for item in practice.requests[0]["rulesets"]], [1, 2])
        final = ScriptedGames(game(1), game(1))
        reopened.run_round(3, final)
        self.assertEqual([item["version"] for item in final.requests[0]["rulesets"]], [1, 2])
        self.assertEqual(reopened.snapshot()["standings"][0]["bot_id"], "uw")
        self.assertEqual(reopened.read_round(1)["rulesets"]["uw"]["version"], 1)

    def test_local_round_keeps_invalid_ruleset_editable_before_playing(self):
        tournament = Tournament.create(self.path / "draft", name="Draft", decks=DECKS,
                                       matches_per_round=1, seed=23, engine_version="fixture")
        tournament.publish_ruleset(1, "burn", {**ruleset("burn"), "rules": [{"invalid": True}]})
        tournament.publish_ruleset(1, "uw", ruleset("uw"))

        def engine(request):
            if "validate_ruleset" in request:
                return {"valid": not request["validate_ruleset"]["rules"], "error": "invalid option"}
            return game(0)

        with self.assertRaisesRegex(ValueError, "burn.*invalid option"):
            tournament.run_round(1, engine, engine_version="fixture")
        self.assertEqual(tournament.snapshot()["rounds"][0]["status"], "draft")
        tournament.publish_ruleset(1, "burn", ruleset("burn", version=2))
        self.assertEqual(tournament.run_round(1, engine, engine_version="fixture")["status"], "closed")

    def test_stages_versions_and_final_standings_use_only_round_three(self):
        with self.assertRaises(ValueError):
            self.tournament.publish_ruleset(2, "burn", ruleset("burn"))
        self.publish(1)
        with self.assertRaises(ValueError):
            self.tournament.publish_ruleset(1, "burn", {**ruleset("burn"), "rules": [{"different": True}]})
        practice_one = ScriptedGames(*[game(0)] * 4)
        first = self.tournament.run_round(1, practice_one)
        self.assertEqual((first["stage"], first["status"]), ("practice", "closed"))
        self.assertFalse((self.path / "replays").exists())
        self.assertEqual([request["first"] for request in practice_one.requests][::2], [0, 1])
        self.assertNotIn("request", first["confrontations"][0]["matches"][0]["games"][0])
        self.assertEqual(self.tournament.run_round(1, lambda _: self.fail("closed round was rerun")), first)
        self.assertEqual(self.tournament.snapshot()["standings"], [])
        self.publish(2, version=2)
        practice_two = ScriptedGames(*[game(0)] * 4)
        self.tournament.run_round(2, practice_two)
        self.publish(3, version=3)
        replayable = {**game(1), "decisions": [{"id": 1, "seat": 0}, {"id": 2, "seat": 1}]}
        final_engine = ScriptedGames(replayable, replayable, *[game(1)] * 2)
        final = self.tournament.run_round(3, final_engine)
        self.assertEqual((final["stage"], final["status"]), ("final", "closed"))
        self.assertEqual(self.tournament.snapshot()["standings"][0]["bot_id"], "uw")
        requests = practice_one.requests + practice_two.requests + final_engine.requests
        self.assertEqual(len({request["seed"] for request in requests}), len(requests))
        fixture = final["confrontations"][0]["matches"][0]["games"][0]
        self.assertEqual(self.tournament.game_request(3, fixture["id"], "burn", 1), final_engine.requests[0])
        postboard = final["confrontations"][0]["matches"][0]["games"][1]
        postboard_request = self.tournament.game_request(3, postboard["id"], "burn", 1)
        self.assertEqual(postboard_request, final_engine.requests[1])
        self.assertTrue(postboard_request["open_archetypes"])
        with self.assertRaises(PermissionError):
            self.tournament.game_request(3, fixture["id"], "burn", 2)

    def test_parallel_matches_keep_deterministic_order_and_run_each_game_once(self):
        self.publish(1)
        rendezvous = Barrier(2, timeout=3)
        requests = []
        starting_threads = set()
        requests_lock = Lock()
        seen = [["Visible Card"], ["Visible Card"]]

        def simultaneous_game(request):
            starting = request["prior_seen"] == [[], []]
            with requests_lock:
                requests.append(request["seed"])
                if starting:
                    starting_threads.add(get_ident())
            if starting:
                rendezvous.wait()
            return game(0, seen=seen)

        parallel = self.tournament.run_round(1, simultaneous_game, workers=2)
        self.assertEqual(parallel["status"], "closed")
        self.assertEqual(len(starting_threads), 2)
        self.assertEqual(len(requests), 4)
        self.assertEqual(len(set(requests)), 4)
        self.assertEqual(self.tournament.run_round(1, simultaneous_game, workers=2), parallel)
        self.assertEqual(len(requests), 4)

        with TemporaryDirectory() as other_directory:
            sequential = Tournament.create(other_directory, decks=DECKS, matches_per_round=2, seed=23)
            for bot in DECKS:
                sequential.publish_ruleset(1, bot, ruleset(bot))
            self.assertEqual(sequential.run_round(1, lambda _: game(0, seen=seen)), parallel)
            self.assertEqual(sequential.read_round(1), self.tournament.read_round(1))

    def test_workers_run_other_pairings_while_an_earlier_pair_is_blocked_then_resume_only_the_failed_game(self):
        decks = {**DECKS, "third": {"main": {"Swamp": 60}}}
        tournament = Tournament.create(self.path / "global", decks=decks, matches_per_round=1,
                                       practice_rounds=5, engine_version="frozen", seed=23)
        for bot in decks:
            tournament.publish_ruleset(1, bot, ruleset(bot))
        another_pair_played_g2 = Event()
        failed = []
        seen_trace = "PRIVATE_TRACE_IN_A_CHECKPOINT"

        def play(request):
            pair = tuple(request["archetypes"])
            if pair == ("uw", "third") and request["open_archetypes"]:
                another_pair_played_g2.set()
            if pair == ("burn", "uw"):
                self.assertTrue(another_pair_played_g2.wait(2), "another pairing must progress during a slow match")
                if request["open_archetypes"]:
                    failed.append(deepcopy(request))
                    raise OSError("retry only this game")
            return {**game(0), "decisions": [{"id": 1, "seat": 0, "private": seen_trace}]}

        partial = tournament.run_round(1, play, engine_version="frozen", workers=2)
        self.assertEqual(partial["status"], "running")
        self.assertEqual(len(failed), 1, "another pairing must play both games before the slow pairing can proceed")
        self.assertEqual([row["matches"][0]["status"] for row in partial["confrontations"]],
                         ["error", "complete", "complete"])
        with self.assertRaisesRegex(ValueError, "frozen"):
            tournament.run_round(1, lambda _: self.fail("a different engine cannot resume"), engine_version="different", workers=2)
        resume = ScriptedGames(game(0))
        final = tournament.run_round(1, resume, engine_version="frozen", workers=2)
        self.assertEqual(resume.requests, failed)
        self.assertEqual(final["status"], "closed")
        self.assertEqual([row["bots"] for row in final["confrontations"]], [["burn", "uw"], ["burn", "third"], ["uw", "third"]])
        self.assertEqual([row["matches"][0]["id"] for row in final["confrontations"]], ["r1-c1-m1", "r1-c2-m1", "r1-c3-m1"])
        self.assertNotIn(seen_trace, (tournament.path / "round-1.json").read_text())
        archive = tournament.read_round(1)["confrontations"][1]["matches"][0]
        self.assertEqual(archive["games"][0]["decisions"][0]["private"], seen_trace)

    def test_workers_must_be_an_integer_in_bounds(self):
        for invalid in (0, 9, True, 1.5):
            with self.subTest(workers=invalid), self.assertRaisesRegex(ValueError, "workers"):
                self.tournament.run_round(1, lambda _: self.fail("invalid worker count started a game"), workers=invalid)

    def test_resume_after_engine_error_retries_same_game_and_keeps_previous_games(self):
        self.publish(1)
        first = ScriptedGames(game(0), OSError("adapter restarted"), game(1), game(1))
        pending = self.tournament.run_round(1, first)
        self.assertEqual(pending["status"], "running")
        self.assertEqual(pending["confrontations"][0]["score"]["incomplete"], 1)
        with self.assertRaises(ValueError):
            self.tournament.publish_ruleset(2, "uw", ruleset("uw"))
        resumed_game = ScriptedGames(game(0))
        reopened = Tournament(self.path)
        final = reopened.run_round(1, resumed_game)
        self.assertEqual(final["status"], "closed")
        self.assertEqual(resumed_game.requests, [first.requests[1]])
        self.assertTrue(resumed_game.requests[0]["open_archetypes"])
        matches = final["confrontations"][0]["matches"]
        self.assertEqual([match["winner"] for match in matches], [0, 1])

    def test_running_round_with_historical_settings_keeps_old_visibility_when_resumed(self):
        self.publish(1)
        round_path = self.path / "round-1.json"
        round_data = json.loads(round_path.read_text())
        settings = json.loads((self.path / "tournament.json").read_text())
        settings.pop("postboard_archetypes", None)
        round_data.update(status="running", settings=settings)
        round_path.write_text(json.dumps(round_data))
        adapter = ScriptedGames(*[game(1)] * 4)

        self.tournament.run_round(1, adapter)

        self.assertEqual([request["open_archetypes"] for request in adapter.requests], [False] * 4)
        self.assertNotIn("postboard_archetypes", self.tournament.read_round(1)["settings"])

    def test_process_interrupt_preserves_the_last_atomic_checkpoint(self):
        self.publish(1)
        interruption = ScriptedGames(game(0), KeyboardInterrupt())
        with self.assertRaises(KeyboardInterrupt):
            self.tournament.run_round(1, interruption)
        resumed = ScriptedGames(game(0), game(1), game(1))
        result = Tournament(self.path).run_round(1, resumed)
        self.assertEqual(result["status"], "closed")
        self.assertEqual(resumed.requests[0], interruption.requests[1])
        self.assertTrue(all(request != interruption.requests[0] for request in resumed.requests))

    def test_replaced_draft_version_cannot_be_published_with_different_content(self):
        self.publish(1)
        self.publish(1, version=2)
        with self.assertRaises(ValueError):
            self.tournament.publish_ruleset(1, "burn", {**ruleset("burn"), "rules": [{"different": True}]})
        self.tournament.publish_ruleset(1, "burn", ruleset("burn"))

    def test_reserved_rounds_and_command_game_requests_require_a_closed_round(self):
        self.assertNotIn("seed", self.tournament.snapshot())
        with self.assertRaises(ValueError):
            self.tournament.game_request(3, "unpublished", "burn", 1)


if __name__ == "__main__":
    unittest.main()
