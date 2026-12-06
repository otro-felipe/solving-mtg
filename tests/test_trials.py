from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from solving_mtg.tournament import Tournament
from solving_mtg.trials import run_trial


def ruleset(bot, version=1):
    return {"id": bot, "version": version, "archetype": bot, "rules": [], "sideboard": []}


def game(winner, status="complete"):
    return {"status": status, "winner": winner, "turns": 10, "seen": [[], []], "hands": [None, None], "decisions": []}


class TrialTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        decks = {"burn": {"main": {"Mountain": 60}, "sideboard": {}},
                 "uw": {"main": {"Island": 60}, "sideboard": {}}}
        self.tournament = Tournament.create(self.path, decks=decks, matches_per_round=2, seed=801)
        for bot in decks:
            self.tournament.publish_ruleset(1, bot, ruleset(bot))
        self.tournament.run_round(1, lambda _: game(0))

    def test_trial_pairs_decks_seeds_and_starting_seats_against_frozen_uw(self):
        requests = []

        @contextmanager
        def factory():
            def play(request):
                requests.append(deepcopy(request))
                return game(0 if request["rulesets"][0]["version"] == 2 else 1)
            yield play

        old_files = {p.name: p.read_bytes() for p in self.path.glob("*.json")}
        result = run_trial(self.tournament, factory, round_number=1, bot_id="burn",
                           candidate=ruleset("burn", 2), matches_per_arm=4, seed=137)
        self.assertEqual([request["open_archetypes"] for request in requests[1::2]], [True] * 8)
        paired_starts = {1: [], 2: []}
        for request in requests[::2]:
            self.assertEqual(request["rulesets"][1], ruleset("uw"))
            self.assertEqual(request["decks"], [
                {"main": {"Mountain": 60}, "sideboard": {}}, {"main": {"Island": 60}, "sideboard": {}},
            ])
            self.assertFalse(request["open_archetypes"])
            paired_starts[request["rulesets"][0]["version"]].append((request["seed"], request["first"]))
        self.assertEqual(paired_starts[1], paired_starts[2])
        self.assertEqual([first for _, first in paired_starts[1]], [0, 1, 0, 1])
        self.assertEqual(result["baseline"]["losses"], 4)
        self.assertEqual(result["candidate"]["wins"], 4)
        self.assertEqual(result["comparison"]["delta_win_rate"], 1)
        self.assertIsNone(result["comparison"]["ci95_win_rate"])
        self.assertEqual(result["comparison"]["interval_reason"], "no_observed_block_variation")
        self.assertEqual({p.name: p.read_bytes() for p in self.path.glob("*.json")}, old_files)

    def test_one_technical_failure_excludes_its_entire_paired_block(self):
        first_failed = False

        @contextmanager
        def factory():
            def play(request):
                nonlocal first_failed
                if request["rulesets"][0]["version"] == 2 and not first_failed:
                    first_failed = True
                    return game(None, status="turn_limit")
                return game(0)
            yield play

        result = run_trial(self.tournament, factory, round_number=1, bot_id="burn",
                           candidate=ruleset("burn", 2), matches_per_arm=4, seed=137)
        self.assertEqual(result["baseline"]["wins"], 4)
        self.assertEqual(result["candidate"]["wins"], 3)
        self.assertEqual(result["candidate"]["draws"], 0)
        self.assertEqual(result["candidate"]["incomplete"], 1)
        self.assertEqual(result["comparison"]["complete_blocks"], 1)
        self.assertEqual(result["comparison"]["incomplete_blocks"], 1)
        self.assertEqual(result["comparison"]["delta_win_rate"], 0)
        self.assertIsNone(result["comparison"]["ci95_win_rate"])

    def test_trial_rejects_odd_or_excessive_counts_and_unpublished_rounds(self):
        def factory():
            self.fail("invalid trials must not start the engine")

        arguments = {"round_number": 1, "bot_id": "burn", "candidate": ruleset("burn", 2), "seed": 137}
        for count in (True, 0, 3, 1002):
            with self.subTest(count=count), self.assertRaisesRegex(ValueError, "matches_per_arm"):
                run_trial(self.tournament, factory, matches_per_arm=count, **arguments)
        with self.assertRaises(ValueError):
            run_trial(self.tournament, factory, matches_per_arm=2, **{**arguments, "round_number": 2})
        with self.assertRaises(ValueError):
            run_trial(self.tournament, factory, matches_per_arm=2, **{**arguments, "candidate": ruleset("uw", 2)})
