from fractions import Fraction
from itertools import combinations
from math import comb
import unittest

from solving_mtg.probabilities import analyze_probabilities


def exact(event):
    return Fraction(int(event["favorable"]), int(event["total"]))


class ProbabilityTests(unittest.TestCase):
    def test_exact_opening_and_on_play_and_draw(self):
        result = analyze_probabilities({"Shock": 4, "Mountain": 56}, [{"cards": ["Shock"]}], [1, 3], 1)

        self.assertEqual(result["deck_size"], 60)
        self.assertEqual(result["opening"]["total"], str(comb(60, 7)))
        self.assertEqual(exact(result["opening"]), 1 - Fraction(comb(56, 7), comb(60, 7)))
        for row, play, draw in zip(result["natural_draws"], (7, 9), (8, 10)):
            for side, cards_seen in (("play", play), ("draw", draw)):
                event = row[side]
                self.assertEqual(event["cards_seen"], cards_seen)
                self.assertEqual(exact(event), 1 - Fraction(comb(56, cards_seen), comb(60, cards_seen)))
        miss = 1 - exact(result["opening"])
        deepest = result["london"][-1]
        self.assertEqual(exact(deepest["reach_depth"]), miss)
        self.assertEqual(exact(deepest["keep_at_depth"]), miss)
        self.assertEqual(exact(deepest["forced_keep_without_requirements"]), miss**2)
        self.assertEqual(exact(deepest["cumulative_find"]), 1 - miss**2)
        self.assertEqual(sum(exact(row["keep_at_depth"]) for row in result["london"]), 1)

    def test_overlapping_groups_can_be_met_by_one_physical_card(self):
        result = analyze_probabilities(
            {"Shock": 1, "Torch the Tower": 1, "Mountain": 6},
            [{"cards": ["Shock", "Shock", "Missing"]}, {"cards": ["Shock", "Torch the Tower"]}], [1], 6,
        )
        self.assertEqual(exact(result["opening"]), Fraction(7, 8))
        self.assertEqual(result["requirements"][0]["available_copies"], 1)
        self.assertEqual(result["requirements"][0]["absent_cards"], ["Missing"])
        self.assertEqual(result["london"][6]["hand_size"], 1)
        self.assertEqual(exact(result["london"][6]["favorable_openings"]), Fraction(7, 8))
        self.assertFalse(result["post_mulligan"]["available"])
        self.assertEqual(result["post_mulligan"]["reason"], "multiple_requirement_groups")

    def test_three_group_sample_and_exact_london_keep_match_brute_force(self):
        deck = {"A": 1, "B": 2, "C": 2, "Other": 4}
        groups = [{"cards": ["A", "B"], "min_copies": 2, "max_copies": 3},
                  {"cards": ["B", "C"], "min_copies": 1},
                  {"cards": ["A", "C"], "min_copies": 1}]
        physical = [card for card, count in deck.items() for _ in range(count)]

        def qualifies(hand):
            counts = [sum(card in group["cards"] for card in hand) for group in groups]
            return all(group["min_copies"] <= count <= group.get("max_copies", len(hand))
                       for count, group in zip(counts, groups))

        result = analyze_probabilities(deck, groups, [1, 2], 6)
        open_hands = list(combinations(physical, 7))
        for k, row in enumerate(result["london"]):
            eligible = sum(any(qualifies(keep) for keep in combinations(hand, 7 - k)) for hand in open_hands)
            self.assertEqual(exact(row["favorable_openings"]), Fraction(eligible, len(open_hands)))
        for row in result["natural_draws"]:
            for side in ("play", "draw"):
                event = row[side]
                count = event["cards_seen"]
                favorable = sum(qualifies(hand) for hand in combinations(physical, count))
                self.assertEqual(exact(event), Fraction(favorable, comb(len(physical), count)))

    def test_zero_copies_and_too_many_required_are_exact(self):
        deck = {"Shock": 1, "Mountain": 7}
        no_shock = analyze_probabilities(deck, [{"cards": ["Shock"], "min_copies": 0, "max_copies": 0}], [1], 1)
        self.assertEqual(exact(no_shock["opening"]), Fraction(1, 8))
        self.assertEqual(exact(no_shock["natural_draws"][0]["draw"]), 0)
        self.assertEqual(exact(no_shock["london"][1]["favorable_openings"]), 1)
        self.assertEqual(exact(no_shock["london"][1]["cumulative_find"]), 1)
        self.assertFalse(no_shock["post_mulligan"]["available"])
        self.assertEqual(no_shock["post_mulligan"]["reason"], "upper_bound_not_supported")

        absent = analyze_probabilities(deck, [{"cards": ["After sideboard"], "min_copies": 50}], [], 0)
        self.assertEqual(exact(absent["opening"]), 0)
        self.assertEqual(exact(absent["london"][0]["forced_keep_without_requirements"]), 1)
        self.assertEqual(exact(absent["post_mulligan"]["opening"]), 0)

    def test_single_group_draw_conditions_on_the_hand_kept_or_forced(self):
        result = analyze_probabilities({"Key": 1, "Other": 7}, [{"cards": ["Key"]}], [1], 1)
        post = result["post_mulligan"]
        self.assertTrue(post["available"])
        self.assertEqual(exact(post["opening"]), Fraction(63, 64))
        self.assertEqual(exact(post["natural_draws"][0]["play"]), Fraction(63, 64))
        self.assertEqual(exact(post["natural_draws"][0]["draw"]), 1)

    def test_draw_after_unseen_library_uses_the_documented_bottom_order(self):
        result = analyze_probabilities({"Key": 7, "Other": 1}, [{"cards": ["Key"], "min_copies": 7}], [1, 2], 1)
        post = result["post_mulligan"]
        self.assertEqual(exact(post["opening"]), Fraction(1, 8))
        self.assertEqual(exact(post["natural_draws"][0]["draw"]), Fraction(57, 64))
        self.assertEqual(exact(post["natural_draws"][1]["draw"]), 1)

    def test_invalid_inputs_are_explicit(self):
        deck, groups = {"Mountain": 60}, [{"cards": ["Mountain"]}]
        for bad_deck, bad_groups, turns, depth in (
            ({"Mountain": 6}, groups, [1], 0), ({"Mountain": True}, groups, [1], 0),
            (deck, [], [1], 0), (deck, groups * 4, [1], 0),
            (deck, [{"cards": []}], [1], 0), (deck, [{"cards": ["A"], "min_copies": 0}], [1], 0),
            (deck, [{"cards": ["A"], "min_copies": 2, "max_copies": 1}], [1], 0),
            (deck, groups, [0], 0), (deck, groups, [13], 0), (deck, groups, [1], 7),
        ):
            with self.subTest(deck=bad_deck, groups=bad_groups, turns=turns, depth=depth), self.assertRaises(ValueError):
                analyze_probabilities(bad_deck, bad_groups, turns, depth)
