from copy import deepcopy
import json
import unittest

from solving_mtg.analytics import _decision, find_games, query_round, read_game


def round_fixture():
    def game(identifier, number, first, winner, own_hand, status="complete"):
        next_main = {"Mountain": 20, "Pyroclasm": 1} if number > 1 else {"Mountain": 20, "Shock": 1}
        return {
            "id": identifier,
            "game_number": number,
            "winner": winner,
            "status": status,
            "turns": 11,
            "request": {
                "first": first,
                "seed": 8675309,
                "archetypes": ["burn", "uw-control"],
                "decks": [{"main": next_main}, {"main": {"Other seat deck": 1}}],
                "prior_seen": [[], ["Other seat evidence"]],
            },
            "seen": [["Island"], ["Other seat observation"]],
            "hands": [own_hand, {"initial_7": ["Other seat hand"]}],
            "decisions": [
                {
                    "id": 1, "seat": 1, "decision": "mulligan",
                    "observation": {"own_hand": ["Other seat decision"]},
                },
                {
                    "id": 2, "seat": 0, "decision": "priority", "rule_id": "hold-burn", "turn": 3,
                    "options": [{"id": "pass", "type": "pass", "hidden": "Other seat option"}],
                    "chosen": {"id": "pass", "type": "pass"},
                    "observation": {"own_hand": ["Shock"], "seen_opponent": ["Island"],
                                    "opponent_hand": ["Other seat leak"]},
                },
                {
                    "id": 3, "seat": 0, "decision": "target", "fallback": True, "turn": 4,
                    "observation": {"own_hand": ["Lightning Strike"]},
                },
            ],
        }

    hands = [
        {"initial_7": ["Lightning Strike", "Mountain"], "kept_post_bottom": ["Shock"]},
        {"initial_7": ["Mountain"], "kept_post_bottom": ["Lightning Strike"]},
        {},
        {"initial_7": ["Lightning Strike", "Lightning Strike"], "kept_post_bottom": []},
    ]
    return {
        "round": 1,
        "status": "closed",
        "rulesets": {"burn": {"version": 2, "archetype": "burn"},
                     "uw": {"version": 1, "archetype": "uw-control"}},
        "confrontations": [{
            "bots": ["burn", "uw"],
            "matches": [
                {"id": "m1", "first": 0, "winner": 0, "status": "complete", "games": [
                    game("g1", 1, 0, 0, hands[0]), game("g2", 2, 1, None, hands[1]),
                    game("g3", 3, 1, 0, hands[2]),
                ]},
                {"id": "m2", "first": 1, "winner": 1, "status": "complete", "games": [
                    game("g4", 1, 1, 1, hands[3]), game("g5", 2, 0, 1, hands[1]),
                ]},
                {"id": "m3", "first": 0, "winner": None, "status": "turn_limit", "games": [
                    game("g6", 1, 0, None, hands[2], "turn_limit"),
                ]},
            ],
        }],
    }


class RoundAnalyticsTest(unittest.TestCase):
    def setUp(self):
        self.round = round_fixture()

    def test_round_report_conserves_match_and_game_denominators(self):
        games = query_round(self.round, bot_id="burn")["total"]
        self.assertEqual({k: games[k] for k in ("attempted", "games", "wins", "draws", "losses", "incomplete")},
                         {"attempted": 6, "games": 5, "wins": 2, "draws": 1, "losses": 2, "incomplete": 1})
        self.assertEqual(games["win_rate"], 0.4)
        matches = query_round(self.round, bot_id="burn", unit="match")["total"]
        self.assertEqual({k: matches[k] for k in ("attempted", "matches", "wins", "draws", "losses", "incomplete")},
                         {"attempted": 3, "matches": 2, "wins": 1, "draws": 0, "losses": 1, "incomplete": 1})
        via_other_seat = query_round(self.round, bot_id="uw", filters={"opponent_archetype": "burn", "play_draw": "draw"})
        self.assertEqual(via_other_seat["total"]["wins"], 1)

    def test_opening_hand_groups_are_stage_specific_and_preserve_missing_evidence(self):
        def grouped(stage):
            report = query_round(
                self.round, bot_id="burn", filters={"opponent_archetype": "uw-control", "game_number": 1},
                group_by=[{"hand_stage": stage, "contains": "Lightning Strike", "min_copies": 1}],
                metrics=["games", "wins", "win_rate"],
            )
            return {g["key"]["hand_presence"]: g for g in report["groups"]}

        initial = grouped("initial_7")
        self.assertEqual(initial["contains"]["games"], 2)
        self.assertEqual(initial["contains"]["win_rate"], 0.5)
        self.assertEqual(initial["unknown"]["incomplete"], 1)
        self.assertIsNone(initial["without"]["win_rate"])
        kept = grouped("kept_post_bottom")
        self.assertEqual(kept["without"]["games"], 2)
        self.assertEqual(kept["contains"]["games"], 0)
        self.assertEqual(kept["unknown"]["attempted"], 1)

    def test_hands_filter_counts_copies_and_real_sideboard_changes(self):
        only_double = find_games(self.round, bot_id="burn", filters={"hand": {
            "hand_stage": "initial_7", "contains": "Lightning Strike", "min_copies": 2,
        }})
        self.assertEqual([g["id"] for g in only_double["games"]], ["g4"])
        sideboard = find_games(self.round, bot_id="burn", filters={"sideboarded": True})
        self.assertEqual([g["id"] for g in sideboard["games"]], ["g2", "g3", "g5"])
        self.assertEqual(read_game(self.round, bot_id="burn", game_id="g2")["sideboard_changes"],
                         {"in": {"Pyroclasm": 1}, "out": {"Shock": 1}})

    def test_seeded_sampling_is_reproducible_and_cursor_bound_to_filters_and_perspective(self):
        full = find_games(self.round, bot_id="burn", sample="random", seed=123)
        first = find_games(self.round, bot_id="burn", sample="random", seed=123, limit=2)
        rest = find_games(self.round, bot_id="burn", sample="random", seed=123, cursor=first["next_cursor"])
        self.assertEqual(first["games"] + rest["games"], full["games"])
        self.assertIsNone(rest["next_cursor"])
        with self.assertRaisesRegex(ValueError, "cursor"):
            find_games(self.round, bot_id="burn", sample="random", seed=123, cursor=first["next_cursor"],
                       filters={"outcome": "loss"})
        with self.assertRaisesRegex(ValueError, "cursor"):
            find_games(self.round, bot_id="uw", sample="random", seed=123, cursor=first["next_cursor"])

    def test_game_evidence_contains_only_requested_seat_and_allowlisted_fields(self):
        first = read_game(self.round, bot_id="burn", game_id="g1", limit=1)
        self.assertEqual(first["decisions"][0]["rule_id"], "hold-burn")
        self.assertEqual(first["decisions"][0]["observation"]["own_hand"], ["Shock"])
        self.assertEqual(first["hand"]["initial_7"], ["Lightning Strike", "Mountain"])
        self.assertNotIn("Other seat", json.dumps(first))
        self.assertNotIn("8675309", json.dumps(first))
        second = read_game(self.round, bot_id="burn", game_id="g1", cursor=first["next_cursor"])
        exact = read_game(self.round, bot_id="burn", game_id="g1", decision_id=3)
        self.assertEqual(second["decisions"], exact["decisions"])
        self.assertIsNone(exact["next_cursor"])
        with self.assertRaisesRegex(ValueError, "decision"):
            read_game(self.round, bot_id="burn", game_id="g1", decision_id=1)
        with self.assertRaisesRegex(ValueError, "cursor"):
            read_game(self.round, bot_id="burn", game_id="g2", cursor=first["next_cursor"])

    def test_read_game_projects_strategy_preference_for_the_acting_seat(self):
        game = self.round["confrontations"][0]["matches"][0]["games"][0]
        preference = {"rank": 1, "card_group": "dual-lands", "group_position": 3, "next_option_id": "option-2"}
        game["decisions"][1]["preference"] = {**preference, "private": "Unneeded candidate evidence"}
        veto = {"card": "Enduring Innocence", "reason": "terminal_mana_payment"}
        game["decisions"][1]["policy_exclusions"] = [{**veto, "private": "Unneeded veto evidence"}]
        first, later = read_game(self.round, bot_id="burn", game_id="g1")["decisions"]
        self.assertEqual(first["preference"], preference)
        self.assertEqual(first["policy_exclusions"], [veto])
        self.assertNotIn("preference", later)
        self.assertNotIn("policy_exclusions", later)
        opponent = read_game(self.round, bot_id="uw", game_id="g1")
        self.assertNotIn("preference", opponent["decisions"][0])

    def test_choice_mode_preserves_public_description_and_cost(self):
        game = self.round['confrontations'][0]['matches'][0]['games'][0]
        mode = {'text': 'Sacrifice a nontoken creature', 'additional_mana_cost': '{1}', 'mana_affordable': False}
        game['decisions'][1]['options'] = [{'type': 'mode', 'index': 0, 'mode': {**mode, 'private': 'Other seat'}}]
        decision, = read_game(self.round, bot_id='burn', game_id='g1', decision_id=2)['decisions']
        self.assertEqual(decision['options'][0]['mode'], mode)

    def test_read_game_projects_the_acting_seats_manabase_allowlist(self):
        game = self.round["confrontations"][0]["matches"][0]["games"][0]
        source = {"card": "Sunken Citadel", "options": [
            {"mana": [0, 0, 1, 0, 0, 0], "restriction": "unrestricted"},
            {"mana": [0, 0, 2, 0, 0, 0], "restriction": "land_ability"},
        ]}
        evidence = {
            "version": 1, "own_turn": 3, "opening_lands": 2, "lands_seen": 4, "lands_drawn": 2,
            "lands_played": 3, "lands_entered_untapped": 2, "coverage": "partial",
            "pool": dict.fromkeys("WUBRGC", 0), "sources": [source],
            "unsupported_sources": ["restricted_mana_pool"],
        }
        game["decisions"][0]["observation"]["manabase"] = {
            **evidence, "sources": [{"card": "Other seat positive mana", "options": source["options"]}],
        }
        game["decisions"][1]["observation"]["manabase"] = {
            **evidence, "land_cards_seen": {"Unneeded card evidence": 2},
            "pool": {**evidence["pool"], "private": 4},
            "sources": [{**source, "private": "Unneeded source evidence", "options": [
                {**option, "private": False} for option in source["options"]
            ] + [{"mana": [0, 0, 9], "restriction": "unrestricted"},
                 {"mana": [0, 0, 9, 0, 0, 0], "restriction": "unsupported"}]}],
        }
        page = read_game(self.round, bot_id="burn", game_id="g1")
        checkpoint, other_own_decision = page["decisions"]
        self.assertEqual(checkpoint["observation"]["manabase"], evidence)
        exact, = read_game(self.round, bot_id="burn", game_id="g1", decision_id=2)["decisions"]
        self.assertEqual(exact["observation"]["manabase"], evidence)
        self.assertNotIn("manabase", other_own_decision["observation"])
        self.assertNotIn("manabase", _decision(game["decisions"][1])["observation"])
        self.assertNotIn("Other seat", json.dumps(page))
        with self.assertRaisesRegex(ValueError, "decision"):
            read_game(self.round, bot_id="burn", game_id="g1", decision_id=1)

    def test_rejects_unavailable_round_invalid_scope_and_unimplemented_filters(self):
        opened = deepcopy(self.round)
        opened["status"] = "running"
        for operation, kwargs in [(query_round, {}), (find_games, {}), (read_game, {"game_id": "g1"})]:
            with self.subTest(operation=operation.__name__):
                with self.assertRaisesRegex(ValueError, "closed"):
                    operation(opened, bot_id="burn", **kwargs)
                with self.assertRaisesRegex(ValueError, "bot"):
                    operation(self.round, bot_id="missing", **kwargs)
        with self.assertRaisesRegex(ValueError, "game_number"):
            query_round(self.round, bot_id="burn", unit="match", filters={"game_number": 1})
        with self.assertRaisesRegex(ValueError, "reserved_seed"):
            query_round(self.round, bot_id="burn", filters={"reserved_seed": 100})
        with self.assertRaisesRegex(ValueError, "winrate"):
            query_round(self.round, bot_id="burn", metrics=["winrate"])
        with self.assertRaisesRegex(ValueError, "limit"):
            find_games(self.round, bot_id="burn", limit=0)
        with self.assertRaisesRegex(ValueError, "hand_stage"):
            query_round(self.round, bot_id="burn", group_by=[{"hand_stage": "opponent", "contains": "Island"}])


if __name__ == "__main__":
    unittest.main()
