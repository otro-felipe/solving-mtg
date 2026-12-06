import json
import unittest

from solving_mtg.mana_analytics import query_matches


def source(card, *mana, restriction="unrestricted"):
    return {"card": card, "options": [{"mana": vector, "restriction": restriction} for vector in mana]}


def checkpoint(decision_id, turn, *, drawn=0, played=0, untapped=0, mana=(), unsupported=(), pool=None):
    return {
        "id": decision_id, "seat": 0, "decision": "priority", "step": "PRECOMBAT_MAIN", "turn": turn * 2 - 1,
        "observation": {"your_turn": True, "own_hand": ["Private hand"],
                        "manabase": {
                            "version": 1, "own_turn": turn, "coverage": "partial" if unsupported else "exact",
                            "opening_lands": 2, "lands_seen": 2 + drawn, "lands_drawn": drawn,
                            "lands_played": played, "lands_entered_untapped": untapped,
                            "land_cards_seen": {"Swamp": 2 + drawn},
                            "land_cards_drawn": {"Swamp": drawn} if drawn else {},
                            "land_cards_entered_untapped": {"Swamp": untapped} if untapped else {},
                            "pool": pool or dict.fromkeys("WUBRGC", 0), "sources": list(mana),
                            "unsupported_sources": list(unsupported),
                        }},
    }


BLACK = [0, 0, 1, 0, 0, 0]
COLORLESS = [0, 0, 0, 0, 0, 1]


def sample_archive():
    black = source("Swamp", BLACK)
    # Enough total mana and enough black are possible separately, using different options of this one source.
    flex = source("One source", BLACK, [0, 0, 0, 0, 0, 2])
    neutral = source("Field of Ruin", COLORLESS)
    restricted = source("For creature spells", BLACK, restriction="creature_spell")
    def game(identifier, winner, decisions, *, turns=6, status="complete", first=0, number=1):
        return {"id": identifier, "winner": winner, "status": status, "game_number": number,
                "request": {"first": first, "decks": [{"main": {"Private deck": 60}}, {}]},
                "turns": turns, "decisions": decisions}

    return {
        "round": 2, "status": "closed",
        "rulesets": {"waste": {"version": 3, "archetype": "mono-black-control"},
                     "burn": {"version": 1, "archetype": "mono-red-aggro"}},
        "confrontations": [{"bots": ["waste", "burn"], "matches": [
            {"id": "m1", "winner": 0, "status": "complete", "games": [
                game("g1", 0, [
                    checkpoint(1, 2, drawn=1),
                    checkpoint(2, 3, drawn=2, played=2, untapped=1, mana=[black, neutral]),
                    checkpoint(3, 3, drawn=2, played=3, untapped=2, mana=[black, neutral, neutral]),
                    checkpoint(4, 3, drawn=2, played=3, untapped=2, mana=[]),
                    checkpoint(5, 4, drawn=3),
                ]),
                game("g2", 1, [checkpoint(6, 3, drawn=1, played=3, untapped=2, mana=[flex, neutral, restricted])],
                     number=2),
            ]},
            {"id": "m2", "winner": 1, "status": "complete", "games": [
                game("g3", 1, [
                    checkpoint(7, 3, drawn=3, played=3, untapped=1, mana=[black, neutral], unsupported=["Select source"]),
                    checkpoint(8, 3, drawn=3, played=3, untapped=1, mana=[black, neutral]),
                ]),
                game("g4", 1, [{**checkpoint(9, 3, mana=[black, black, black]), "seat": 1}], number=2),
            ]},
            {"id": "m3", "winner": 1, "status": "complete", "games": [
                game("g5", 1, [], turns=5, first=1),
                game("g6", 1, [checkpoint(10, 3, played=3, mana=[black, neutral],
                                           unsupported=["Other possible source"],
                                           pool={**dict.fromkeys("WUBRGC", 0), "C": 1})], number=2),
            ]},
            {"id": "m4", "winner": None, "status": "turn_limit", "games": [
                game("g7", None, [], turns=None, status="turn_limit"),
            ]},
        ]}],
    }


class ManaAnalyticsTest(unittest.TestCase):
    def setUp(self):
        self.archive = sample_archive()

    def query(self, **kwargs):
        return query_matches(self.archive, bot_id="waste", turn=3, **kwargs)

    def test_reports_coverage_and_counts_bo3_once_per_group(self):
        report = self.query(mana_cost="{2}{B}", group_by=["can_pay"])
        coverage = report["coverage"]
        self.assertEqual(coverage["eligible_games"], 7)
        self.assertEqual(coverage["reached_turn_games"], 5)
        self.assertEqual(coverage["not_reached_turn_games"], 1)
        self.assertEqual(coverage["unknown_reach_games"], 1)
        self.assertEqual(coverage["observed_games"], 4)
        self.assertEqual(coverage["missing_checkpoint_games"], 1)
        self.assertEqual(coverage["metric_known_games"]["lands_drawn"], 4)
        self.assertEqual([coverage[key] for key in ("payable_games", "not_payable_games", "unknown_payability_games")],
                         [2, 1, 4])
        cohorts = {row["key"]["can_pay"]: row for row in report["rows"]}
        self.assertEqual(cohorts[True]["games"]["games"], 2)
        self.assertEqual(cohorts[True]["games"]["win_rate"], 0.5)
        self.assertEqual(cohorts[True]["matches"]["matches"], 2)
        self.assertEqual(cohorts[True]["matches"]["win_rate"], 0.5)
        self.assertEqual(cohorts[False]["matches"]["win_rate"], 1)
        self.assertEqual(cohorts[None]["matches"]["attempted"], 3)
        self.assertEqual(cohorts[None]["games"]["incomplete"], 1)
        self.assertEqual(report["total"]["matches"]["attempted"], 4)
        self.assertEqual(self.query(mana_cost="{2}{B}")["rows"][0]["key"],
                         {"opponent_bot_id": "burn", "opponent_archetype": "mono-red-aggro"})

    def test_filters_use_peak_valid_windows_and_leave_legacy_unknown(self):
        known = self.query(mana_cost="{2}{B}", view="games",
                           mana_filters={"can_pay": True, "lands_drawn_at_most": 2, "lands_played_at_least": 3})
        self.assertEqual([row["game_id"] for row in known["rows"]], ["g1", "g6"])
        self.assertEqual(known["rows"][0]["decision_id"], 3)
        self.assertEqual(known["rows"][0]["lands_entered_untapped"], 2)
        selected = self.query(view="games", filters={"game_number": 2},
                              mana_filters={"lands_drawn_at_most": 0, "seen_cards": ["Swamp"]})
        self.assertEqual([row["game_id"] for row in selected["rows"]], ["g6"])
        self.assertIsNone(selected["mana_cost"])
        self.assertNotIn("can_pay", selected["rows"][0])
        self.assertNotIn("Private", json.dumps(known))
        self.assertNotIn("Other possible source", json.dumps(known))

    def test_sunken_citadel_only_contributes_its_extra_mana_to_land_abilities(self):
        first_game = self.archive["confrontations"][0]["matches"][0]["games"][0]
        citadel = source("Sunken Citadel", BLACK)
        citadel["options"] += source("Sunken Citadel", [0, 0, 2, 0, 0, 0],
                                     restriction="land_ability")["options"]
        first_game["decisions"] = [checkpoint(4, 3, mana=[citadel, source("Swamp", BLACK)])]
        options = {"view": "games", "mana_cost": "{2}{B}", "filters": {"match_id": "m1"}, "limit": 1}
        default = self.query(**options)
        self.assertEqual(default["mana_purpose"], "unrestricted")
        self.assertFalse(default["rows"][0]["can_pay"])
        creature = self.query(**options, mana_purpose="creature_spell")
        self.assertFalse(creature["rows"][0]["can_pay"])
        land = self.query(**options, mana_purpose="land_ability")
        self.assertEqual(land["mana_purpose"], "land_ability")
        self.assertTrue(land["rows"][0]["can_pay"])
        with self.assertRaisesRegex(ValueError, "cursor"):
            self.query(**options, mana_purpose="land_ability", cursor=default["next_cursor"])

    def test_creature_spell_mana_only_counts_for_creature_costs(self):
        options = {"view": "games", "mana_cost": "{2}{B}", "filters": {"game_number": 2, "match_id": "m1"}}
        self.assertFalse(self.query(**options)["rows"][0]["can_pay"])
        self.assertTrue(self.query(**options, mana_purpose="creature_spell")["rows"][0]["can_pay"])
        self.assertFalse(self.query(**options, mana_purpose="land_ability")["rows"][0]["can_pay"])

    def test_examples_and_scope_are_paginated_independently_of_denominators(self):
        self.archive["training_id"] = "batch-1"
        first = self.query(view="games", limit=2)
        self.assertEqual(first["training_id"], "batch-1")
        second = self.query(view="games", limit=2, cursor=first["next_cursor"])
        self.assertEqual([r["game_id"] for r in first["rows"] + second["rows"]], ["g1", "g2", "g3", "g4"])
        self.assertEqual(first["total"], second["total"])
        with self.assertRaisesRegex(ValueError, "cursor"):
            self.query(view="games", cursor=first["next_cursor"], filters={"outcome": "win"})
        with self.assertRaisesRegex(ValueError, "cursor"):
            self.query(view="games", cursor=first["next_cursor"], mana_cost="{B}")

    def test_legacy_trace_with_extra_turns_takes_precedence_over_cadence(self):
        archive_game = self.archive["confrontations"][0]["matches"][1]["games"][1]
        # Two extra opposing turns leave the observed seat on its second turn after six global turns.
        archive_game["decisions"] = [
            {"id": number, "turn": number, "seat": 0, "observation": {"your_turn": number in {1, 5}}}
            for number in range(1, 7)
        ]
        report = self.query(view="games")
        rows = {row["game_id"]: row for row in report["rows"]}
        self.assertEqual(rows["g4"]["manabase_status"], "turn_not_reached")
        self.assertEqual(rows["g4"]["turn_reach_basis"], "turns_in_trace")
        self.assertEqual(rows["g5"]["turn_reach_basis"], "inferred_alternating_turns")
        self.assertEqual(report["coverage"]["inferred_reach_games"], 1)
        self.assertIsNone(rows["g4"]["lands_drawn"])

    def test_invalid_query_cannot_silently_change_the_denominator(self):
        for query in (
            {"mana_filters": {"can_pay": False}},
            {"mana_filters": {"lands_drawn_at_most": True}},
            {"mana_cost": "{X}{B}"},
            {"mana_cost": "{25}"},
            {"mana_cost": "{" + "9" * 5000 + "}"},
            {"mana_purpose": "unrestricted"},
            {"mana_purpose": "land_ability"},
            {"mana_cost": "{B}", "mana_purpose": "artifact_spell"},
            {"group_by": ["can_pay"]},
            {"view": "all"},
            {"limit": 51},
        ):
            with self.subTest(query=query), self.assertRaises(ValueError):
                self.query(**query)
        with self.assertRaisesRegex(ValueError, "turn"):
            query_matches(self.archive, bot_id="waste", turn=151)


if __name__ == "__main__":
    unittest.main()
