from contextlib import contextmanager
from copy import deepcopy
import json
from tempfile import TemporaryDirectory
import unittest

from solving_mtg.analytics import read_game
from solving_mtg.tournament import Tournament
from solving_mtg.training import compare_training, read_training, run_training


class TrainingTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tournament = Tournament.create(directory.name, decks={
            "burn": {"main": {"Mountain": 60}},
            "uw": {"main": {"Island": 60}},
            "greasefang": {"main": {"Swamp": 60}},
            "phoenix": {"main": {"Mountain": 30, "Island": 30}},
        }, matches_per_round=2, engine_version="fixture-v1", seed=131)
        self.bots = ["uw", "burn"]
        self.rulesets = {bot: {"id": bot, "archetype": bot, "version": "candidate-v1", "rules": []} for bot in self.bots}
        self.requests = []
        self.validations = []
        self.engine_version = "fixture-v1"
        self.variant_wins = False

    @contextmanager
    def engine(self):
        fixture = self

        class Stub:
            def version(self):
                return fixture.engine_version

            def __call__(self, request):
                if "validate_deck" in request:
                    return {"valid": True}
                if "validate_ruleset" in request:
                    fixture.validations.append(deepcopy(request["validate_ruleset"]))
                    return {"valid": True}
                fixture.requests.append(deepcopy(request))
                winner = int(fixture.variant_wins and request["rulesets"][1]["version"] == "candidate-v2")
                return {"status": "complete", "winner": winner, "turns": 2, "seen": [[], []],
                        "hands": [{"initial_7": ["Island"]}, {"initial_7": ["Mountain"]}],
                        "decisions": [{"id": 1, "seat": 0, "observation": {"own_hand": ["Island"]}},
                                      {"id": 2, "seat": 1, "observation": {"own_hand": ["Mountain"]}}]}

        yield Stub()

    def run_training(self, **overrides):
        return run_training(self.tournament, self.engine, **{
            "bots": self.bots, "rulesets": self.rulesets, "matches": 2, "seed": 773, **overrides,
        })

    def test_training_precedes_any_round_and_remains_seat_scoped_for_review(self):
        config = self.tournament.path / "tournament.json"
        initial = config.read_bytes()
        summary = self.run_training()
        self.assertEqual(summary["score"]["wins"], [2, 0])
        self.assertEqual(summary["ruleset_versions"], {"uw": "candidate-v1", "burn": "candidate-v1"})
        self.assertNotIn("Island", json.dumps(summary))
        self.assertNotIn("seed", json.dumps(summary))
        self.assertEqual(len(self.validations), 2)
        archive = read_training(self.tournament, summary["training_id"])
        self.assertEqual((archive["round"], archive["stage"], archive["status"]), (0, "training", "closed"))
        self.assertTrue(archive["settings"]["postboard_archetypes"])
        self.assertEqual([request["open_archetypes"] for request in self.requests], [False, True, False, True])
        game = archive["confrontations"][0]["matches"][0]["games"][0]
        detail = read_game(archive, bot_id="uw", game_id=game["id"])
        self.assertEqual(detail["hand"], {"initial_7": ["Island"]})
        self.assertEqual([decision["id"] for decision in detail["decisions"]], [1])
        with self.assertRaisesRegex(ValueError, "not recorded for this seat"):
            read_game(archive, bot_id="uw", game_id=game["id"], decision_id=2)
        self.assertEqual(config.read_bytes(), initial)
        self.assertEqual(list(self.tournament.path.glob("round-*.json")), [])

    def test_variant_repeats_match_seeds_and_play_draw_without_overwriting_baseline(self):
        baseline = self.run_training()
        original = [(request["seed"], request["first"]) for request in self.requests]
        self.requests.clear()
        candidate = deepcopy(self.rulesets)
        candidate["burn"]["version"] = "candidate-v2"
        changed = self.run_training(rulesets=candidate)
        self.assertNotEqual(baseline["training_id"], changed["training_id"])
        self.assertEqual(original, [(request["seed"], request["first"]) for request in self.requests])
        self.assertEqual([original[0][1], original[2][1]], [0, 1])
        self.assertEqual(original[0][0], original[2][0])
        self.assertEqual(read_training(self.tournament, baseline["training_id"])["rulesets"], self.rulesets)

    def test_identical_batch_reuses_archived_result_without_more_games(self):
        before = self.run_training()
        self.requests.clear()
        self.validations.clear()
        after = self.run_training()
        self.assertEqual(after["training_id"], before["training_id"])
        self.assertEqual(self.requests, [])
        self.assertEqual(self.validations, [])

    def test_input_checks_reject_path_traversal_unregistered_pair_and_invalid_bounds(self):
        cases = ({"bots": ["uw", "uw"]}, {"bots": ["uw", "external"]}, {"matches": 0},
                 {"matches": 101}, {"seed": True}, {"workers": 9}, {"rulesets": {"uw": self.rulesets["uw"]}})
        for fields in cases:
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.run_training(**fields)
        with self.assertRaises(ValueError):
            read_training(self.tournament, "../round-1")
        self.assertEqual(self.requests, [])

    def test_mismatched_engine_cannot_publish_training_under_frozen_configuration(self):
        self.engine_version = "different"
        with self.assertRaisesRegex(ValueError, "engine version"):
            self.run_training()
        self.assertEqual(self.requests, [])

    def test_compare_training_uses_complete_paired_arms_and_tracks_rule_edits(self):
        default = self.run_training(matches=3)
        self.variant_wins = True
        variant = deepcopy(self.rulesets)
        variant["burn"]["version"] = "candidate-v2"
        variant["burn"]["rules"] = [{"id": "keep-pressure", "title": "Pressure", "explanation": "Keep", "decision": "mulligan",
                                     "priority": 10, "then": {"type": "keep"}}]
        updated = self.run_training(rulesets=variant, matches=3)
        comparison = compare_training(self.tournament, baseline_id=default["training_id"], candidate_id=updated["training_id"], bot_id="burn")
        self.assertEqual(comparison["baseline"]["wins"], 0)
        self.assertEqual(comparison["candidate"]["wins"], 3)
        self.assertEqual(comparison["comparison"]["delta_win_rate"], 1.0)
        self.assertEqual(comparison["comparison"]["paired_matches_per_arm"], 2)
        self.assertEqual(comparison["comparison"]["unpaired_matches_per_arm"], 1)
        self.assertEqual(comparison["changed_rule_ids"], ["keep-pressure"])

    def test_compare_training_rejects_different_seeds_and_changed_rival(self):
        baseline = self.run_training()["training_id"]
        both = deepcopy(self.rulesets)
        both["burn"]["version"] = both["uw"]["version"] = "candidate-v2"
        updated = self.run_training(rulesets=both)["training_id"]
        both["uw"] = self.rulesets["uw"]
        different_seed = self.run_training(rulesets=both, seed=883)["training_id"]
        with self.assertRaisesRegex(ValueError, "opponent ruleset"):
            compare_training(self.tournament, baseline_id=baseline, candidate_id=updated, bot_id="burn")
        with self.assertRaisesRegex(ValueError, "training conditions"):
            compare_training(self.tournament, baseline_id=baseline, candidate_id=different_seed, bot_id="burn")

    def test_paired_trial_can_change_own_main_and_sideboard_without_changing_rival(self):
        baseline = self.run_training()["training_id"]
        variant_deck = {"main": {"Mountain": 59, "New Threat": 1}, "sideboard": {"Removal": 1}}
        variant = self.run_training(decks={"burn": variant_deck})["training_id"]
        self.assertNotEqual(variant, baseline)
        self.assertEqual(self.requests[-1]["decks"][1], variant_deck)
        self.assertEqual(self.tournament.settings()["decks"]["burn"]["main"], {"Mountain": 60})
        comparison = compare_training(self.tournament, baseline_id=baseline, candidate_id=variant, bot_id="burn")
        self.assertEqual(comparison["comparison"]["paired_matches_per_arm"], 2)
        self.assertEqual(comparison["changed_rule_ids"], [])
        self.assertEqual(comparison["deck_changes"], {
            "main": {"Mountain": -1, "New Threat": 1}, "sideboard": {"Removal": 1},
        })
        with self.assertRaisesRegex(ValueError, "opponent deck"):
            compare_training(self.tournament, baseline_id=baseline, candidate_id=variant, bot_id="uw")
