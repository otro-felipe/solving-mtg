from contextlib import contextmanager
from copy import deepcopy
import json
from tempfile import TemporaryDirectory
from unittest import TestCase

from solving_mtg.mana_trial import run_manabase_trial
from solving_mtg.tournament import Tournament, _write_json
from solving_mtg.training import read_training
from test_mana_analytics import BLACK, checkpoint, source
from test_tournament import ruleset


class ManabaseTrialTest(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tournament = Tournament.create(directory.name, decks={
            "waste": {"main": {"Swamp": 60}},
            "uw": {"main": {"Island": 60}},
            "rock": {"main": {"Forest": 60}},
        }, matches_per_round=1, engine_version="engine-frozen", seed=17)
        self.frozen_decks = {
            "waste": {"main": {"Swamp": 59, "Mutavault": 1}, "sideboard": {}},
            "uw": {"main": {"Island": 59, "Private rival deck": 1}, "sideboard": {}},
            "rock": {"main": {"Forest": 60}, "sideboard": {}},
        }
        for bot, deck in self.frozen_decks.items():
            self.tournament.publish_ruleset(1, bot, ruleset(bot), deck=deck)
        self.requests = []
        self.engines = []
        with self.engine(revision="engine-frozen") as adapter:
            self.tournament.run_round(1, adapter)
        self.requests.clear()
        self.engines.clear()
        self.tournament.publish_ruleset(2, "uw", ruleset("uw", version=2),
                                        deck={"main": {"Plains": 60}})
        self.candidate = {"main": {"Swamp": 58, "Mutavault": 2}, "sideboard": {}}

    @contextmanager
    def engine(self, *, revision="engine-active"):
        fixture = self
        self.engines.append(revision)

        class FakeEngine:
            def version(self):
                return revision

            def __call__(self, request):
                if "validate_deck" in request or "validate_ruleset" in request:
                    return {"valid": True}
                fixture.requests.append(deepcopy(request))
                candidate = request["decks"][0]["main"].get("Mutavault") == 2
                available = [source("Swamp", BLACK)] * (3 if candidate else 2)
                observed = checkpoint(1, 3, drawn=2 if candidate else 1,
                                      played=len(available), untapped=len(available), mana=available)
                observed["turn"] += int(request["first"] != 0)
                return {"status": "complete", "winner": 0 if candidate else 1, "turns": 6,
                        "seen": [[], []], "hands": [], "decisions": [observed]}

        yield FakeEngine()

    def run_trial(self, **overrides):
        return run_manabase_trial(self.tournament, self.engine, archived_engine_factory=self.engine, **{
            "bot_id": "waste", "round_number": 1, "candidate_deck": self.candidate, "seed": 31,
            "query": {"turn": 3, "mana_cost": "{1}{B}{B}"}, **overrides,
        })

    def test_trials_share_frozen_inputs_and_seeds_per_rival(self):
        path = self.tournament.path / "round-1.json"
        original = path.read_bytes()
        result = self.run_trial(opponents=[{"bot_id": "rock", "matches": 2}, {"bot_id": "uw", "matches": 2}])
        self.assertEqual(result["engine_version"], "engine-frozen")
        self.assertNotIn("prepared_for_round", result)
        self.assertEqual([row["bot_id"] for row in result["opponents"]], ["rock", "uw"])
        all_seeds = []
        for row in result["opponents"]:
            rival = row["bot_id"]
            baseline, candidate = [read_training(self.tournament, row[key]) for key in ("baseline_id", "candidate_id")]
            all_seeds.append(baseline["training_seed"])
            self.assertEqual(baseline["training_seed"], candidate["training_seed"])
            self.assertEqual(baseline["rulesets"], candidate["rulesets"])
            self.assertEqual(baseline["rulesets"], {bot: ruleset(bot) for bot in ("waste", rival)})
            baseline_matches, candidate_matches = [arm["confrontations"][0]["matches"] for arm in (baseline, candidate)]
            for old, new in zip(baseline_matches, candidate_matches, strict=True):
                before, after = old["games"][0]["request"], new["games"][0]["request"]
                self.assertEqual(before["decks"], [self.frozen_decks["waste"], self.frozen_decks[rival]])
                self.assertEqual(after, {**before, "decks": [self.candidate, self.frozen_decks[rival]]})
            self.assertEqual(row["bo3"]["comparison"]["delta_win_rate"], 1)
            self.assertEqual(row["mana"]["baseline"]["coverage"]["not_payable_games"], 4)
            self.assertEqual(row["mana"]["candidate"]["coverage"]["payable_games"], 4)
        self.assertEqual(len(set(all_seeds)), 2)
        self.assertEqual(path.read_bytes(), original)
        self.assertNotIn("Private", json.dumps(result))

    def test_omitted_opponents_use_all_rivals_and_prepared_draft_engine(self):
        settings = self.tournament.settings()
        settings.update(engine_version="engine-active", engine_transitions=[{
            "round_number": 2, "previous_engine_version": "engine-frozen", "engine_version": "engine-active",
        }])
        _write_json(self.tournament.path / "tournament.json", settings)

        result = self.run_trial()

        self.assertEqual(result["prepared_for_round"], 2)
        self.assertEqual(result["engine_version"], "engine-active")
        self.assertEqual({row["bot_id"]: row["matches"] for row in result["opponents"]}, {"uw": 4, "rock": 4})
        self.assertEqual(self.engines, ["engine-active"] * 4)
        self.assertEqual(self.tournament.read_round(1)["settings"]["engine_version"], "engine-frozen")

    def test_invalid_opponents_or_query_are_rejected_before_starting_any_arm(self):
        valid = {"bot_id": "uw", "matches": 2}
        cases = (
            {"opponents": []},
            {"opponents": [valid, valid]},
            {"opponents": [valid, {"bot_id": "rock", "matches": True}]},
            {"opponents": [valid, {"bot_id": "rock", "matches": 101}]},
            {"opponents": [valid, {"bot_id": "rock"}]},
            {"opponents": [valid, {"bot_id": "missing", "matches": 2}]},
            {"opponents": [valid, {"bot_id": "waste", "matches": 2}]},
            {"matches_per_opponent": 101},
            {"query": {"turn": 0}},
            {"query": {"turn": 3, "view": "games"}},
            {"query": {"turn": 3, "unknown": True}},
            {"query": {"turn": 3, "bot_id": "uw"}},
            {"candidate_deck": self.frozen_decks["waste"]},
            {"round_number": 2},
        )
        for fields in cases:
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.run_trial(**fields)
        self.assertEqual(self.engines, [])
        self.assertEqual(self.requests, [])
        self.assertFalse((self.tournament.path / "training").exists())
