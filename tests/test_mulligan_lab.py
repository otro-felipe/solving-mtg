import json
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from solving_mtg.mulligan_lab import mulligan_lab
from solving_mtg.tournament import Tournament


class MulliganLabTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tournament = Tournament.create(directory.name, decks={
            "a": {"main": {"Mountain": 58, "Burn Spell": 2}, "sideboard": {"Graveyard Hate": 2, "Artifact Hate": 1}},
            "b": {"main": {"Private Rival Card": 60}},
        }, matches_per_round=1, seed=111)
        self.requirements = [{"cards": ["Graveyard Hate", "Artifact Hate"], "min_copies": 1}]
        fake = patch("solving_mtg.mulligan_lab._probabilities", side_effect=lambda main, *_: {
            "hits": main.get("Graveyard Hate", 0) + main.get("Artifact Hate", 0),
        })
        self.math = fake.start()
        self.addCleanup(fake.stop)

    @staticmethod
    def plan(identifier, incoming, outgoing, when=None):
        return {"id": identifier, "in": incoming, "out": outgoing, **({"when": when} if when else {})}

    def stage(self, plans):
        self.tournament.publish_ruleset(1, "a", {"id": "burn", "version": "v1", "archetype": "burn", "rules": [], "sideboard": plans})
        self.tournament.publish_ruleset(1, "b", {"id": "rival", "version": "v1", "archetype": "control", "rules": []})

    def close(self):
        def quick_game(_):
            return {"status": "complete", "winner": 0, "turns": 1, "seen": [[], []], "decisions": [], "hands": []}
        self.tournament.run_round(1, quick_game)

    def test_preboard_and_candidates_before_round_one_use_independent_main_decks(self):
        candidates = [self.plan("one", {"Graveyard Hate": 1}, {"Burn Spell": 1}),
                      self.plan("two", {"Graveyard Hate": 2}, {"Burn Spell": 2})]
        with patch.object(self.tournament, "_round", side_effect=AssertionError("avoid reading any round")):
            result = mulligan_lab(self.tournament, bot_id="a", requirements=self.requirements, turns=[2],
                                  max_mulligans=3, sideboard_plans=candidates)
        self.assertEqual([entry["id"] for entry in result["scenarios"]], ["preboard", "one", "two"])
        self.assertEqual([entry["source"] for entry in result["scenarios"]], ["registered_main", "candidate_sideboard", "candidate_sideboard"])
        self.assertEqual([entry["probabilities"]["hits"] for entry in result["scenarios"]], [0, 1, 2])
        self.assertTrue(all(call.args[1:] == (self.requirements, [2], 3) for call in self.math.call_args_list))
        self.assertNotIn("Private Rival Card", json.dumps(result))

    def test_frozen_plans_use_only_assumed_archetype_and_list_unmet_evidence(self):
        self.stage([
            self.plan("wrong", {"Artifact Hate": 1}, {"Burn Spell": 1}, {"opponent_is_archetype": "aggro"}),
            self.plan("conditioned", {"Artifact Hate": 1}, {"Burn Spell": 1}, {"opponent_has_played": ["Observed Artifact"]}),
            self.plan("first", {"Graveyard Hate": 2}, {"Burn Spell": 2}, {"opponent_is_archetype": "CONTROL"}),
            self.plan("second", {"Artifact Hate": 1}, {"Burn Spell": 1}),
        ])
        self.close()
        round_file = self.tournament.path / "round-1.json"
        before = round_file.read_bytes()
        result = mulligan_lab(self.tournament, bot_id="a", requirements=self.requirements, round_number=1, opponent_bot_id="b")
        self.assertEqual(result["opponent_archetype"], "control")
        self.assertEqual(result["frozen_ruleset"], {"id": "burn", "version": "v1"})
        self.assertEqual(result["first_applicable_frozen_plan"], "first")
        self.assertEqual([entry["id"] for entry in result["scenarios"]], ["preboard", "first", "second"])
        self.assertEqual([entry["probabilities"]["hits"] for entry in result["scenarios"]], [0, 2, 1])
        self.assertEqual([(entry["id"], entry["reason"]) for entry in result["skipped_frozen_plans"]],
                         [("wrong", "archetype_mismatch"), ("conditioned", "missing_public_evidence")])
        self.assertEqual(round_file.read_bytes(), before)

    def test_draft_round_has_no_frozen_matchup_preboard_still_works(self):
        self.stage([self.plan("draft", {"Artifact Hate": 1}, {"Burn Spell": 1})])
        result = mulligan_lab(self.tournament, bot_id="a", requirements=self.requirements, round_number=1, opponent_bot_id="b")
        self.assertEqual(result["frozen_status"], "not_frozen")
        self.assertEqual([entry["id"] for entry in result["scenarios"]], ["preboard"])

    def test_candidate_validation_rejects_illegal_source_quantity_and_never_calculates(self):
        with self.assertRaisesRegex(ValueError, "candidate sideboard plan.*registered main and sideboard"):
            mulligan_lab(self.tournament, bot_id="a", requirements=self.requirements,
                         sideboard_plans=[self.plan("bad", {"Burn Spell": 1}, {"Mountain": 1})])
        self.math.assert_not_called()

    def test_unknown_bots_and_incomplete_matchup_are_clear_errors(self):
        for fields in ({"bot_id": "missing"}, {"opponent_bot_id": "missing", "round_number": 1}, {"opponent_bot_id": "b"}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                mulligan_lab(self.tournament, requirements=self.requirements, **{"bot_id": "a", **fields})
