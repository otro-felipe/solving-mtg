import json
import unittest

from solving_mtg.decision_analytics import decision_matchup_stats, decision_stats


PUSH = {"id": "option-1", "type": "card", "card": "Fatal Push", "zone": "hand"}
PASS = {"id": "option-2", "type": "pass", "value": False}
LAND = {"id": "option-3", "type": "card", "card": "Swamp", "zone": "hand"}
CHOICES = [
    {"label": "Push", "option": {"type": "card", "card": "Fatal Push", "zone": "hand"}},
    {"label": "Pass", "option": {"type": "pass"}},
]


def prompt(number, options, chosen, *, seat=0, rule=None, guard=False, source=None, controller="opponent",
           decision="priority", step="BEGIN_COMBAT", has_card=True):
    return {
        "id": number, "seat": seat, "decision": decision, "turn": 3, "step": step,
        "rule_id": rule, "fallback": rule is None, "guarded": guard,
        "options": options, "chosen": chosen,
        "observation": {
            "source_card": source, "own_hand": ["private fixture hand"],
            "battlefield": ([{"card": "Sunspine Lynx", "controller": controller}]
                            if has_card else []),
        },
    }


def game(identifier, winner, decisions, *, status="complete"):
    return {"id": identifier, "game_number": 1, "winner": winner, "status": status,
            "request": {"first": 0, "seed": 428163}, "decisions": decisions}


def archive():
    games = [
        game("g1", 0, [prompt(1, [PUSH, PASS], PASS, source="Bolt"),
                       prompt(2, [PUSH, PASS], PUSH, rule="use-push", source="Bolt"),
                       prompt(3, [PUSH, PASS], PUSH, seat=1, rule="rival-only")]),
        game("g2", 1, [prompt(1, [PUSH, {**PUSH, "id": "copy"}], PUSH, rule="copies-only"),
                       prompt(2, [PASS], PASS),
                       prompt(3, [PUSH, PASS], PUSH, rule="use-push", source="Bolt")]),
        game("g3", None, [prompt(1, [PUSH, PASS, LAND], LAND)]),
        game("g4", 1, [prompt(1, [PUSH, PASS], PASS, guard=True),
                       prompt(2, [PUSH, PASS], PUSH, rule="use-push")]),
        game("g5", None, [prompt(1, [PUSH, PASS], PUSH, rule="use-push")], status="turn_limit"),
        game("g6", 1, [prompt(1, [PUSH, PASS], PUSH, seat=1, rule="rival-only")]),
        game("g7", 0, [prompt(1, [PUSH, PASS], PASS, source="Bolt", controller="self")]),
    ]
    return {
        "round": 2, "status": "closed", "rulesets": {
            "waste-not": {"archetype": "waste-not", "version": 2},
            "mono-red": {"archetype": "mono-red", "version": 2},
        },
        "confrontations": [{"bots": ["waste-not", "mono-red"], "matches": [
            {"id": f"m{i}", "games": [item]} for i, item in enumerate(games, 1)
        ]}],
    }


class DecisionAnalyticsTest(unittest.TestCase):
    def test_matchup_win_rates_use_distinct_games_and_actual_opponents(self):
        source = archive()
        source["rulesets"]["red-second"] = {"archetype": "mono-red", "version": 1}
        for match in source["confrontations"][0]["matches"]:
            for record in match["games"][0]["decisions"]:
                record["observation"].pop("source_card", None)
        later_push = {**PUSH, "id": "option-7"}
        source["confrontations"][0]["matches"][0]["games"][0]["decisions"].append(
            prompt(4, [later_push, PASS], later_push, rule="use-push"))
        source["confrontations"].append({"bots": ["waste-not", "red-second"], "matches": [
            {"id": "x1", "games": [game("x-g1", 0, [prompt(4, [PUSH, PASS], PUSH, rule="use-push")])]},
            {"id": "x2", "games": [game("x-g2", 1, [prompt(4, [PUSH, PASS], PASS)])]},
        ]})
        report = decision_matchup_stats(source, bot_id="waste-not", rule_id="use-push")
        first, second = report["rows"]
        self.assertEqual([item["opponent_bot_id"] for item in report["rows"]], ["mono-red", "red-second"])
        self.assertEqual((first["activations"], first["games"], first["incomplete"]), (5, 3, 1))
        self.assertAlmostEqual(first["win_rate"], 1 / 3, places=3)
        self.assertEqual(len({example["game_id"] for example in first["examples"]}), len(first["examples"]))
        self.assertEqual((second["win_rate"], second["matchup_win_rate"], second["delta_win_rate"]), (1, .5, .5))
        self.assertEqual(second["chosen"]["card"], "Fatal Push")
        self.assertNotIn("id", first["chosen"])
        self.assertNotIn("private fixture hand", json.dumps(report))
        self.assertNotIn("428163", json.dumps(report))
        filtered = decision_matchup_stats(source, bot_id="waste-not", rule_id="use-push", min_games=2)
        self.assertEqual([item["opponent_bot_id"] for item in filtered["rows"]], ["mono-red"])
        page = decision_matchup_stats(source, bot_id="waste-not", rule_id="use-push", limit=1, example_limit=0)
        self.assertEqual(page["rows"][0]["examples"], [])
        self.assertEqual(page["total_rows"], 2)
        second_page = decision_matchup_stats(source, bot_id="waste-not", rule_id="use-push", limit=1,
                                             example_limit=0, cursor=page["next_cursor"])
        self.assertEqual(second_page["rows"][0]["opponent_bot_id"], "red-second")
        self.assertIsNone(second_page["next_cursor"])
        with self.assertRaisesRegex(ValueError, "cursor"):
            decision_matchup_stats(source, bot_id="waste-not", rule_id="use-push",
                                   sort="activations", cursor=page["next_cursor"])
        specific = decision_matchup_stats(source, bot_id="waste-not", chosen_card="Fatal Push",
                                          filters={"opponent_bot_id": "red-second"})
        self.assertEqual([item["opponent_bot_id"] for item in specific["rows"]], ["red-second"])

    def test_discretionary_prompts_rank_by_frequency_and_keep_own_trace_only(self):
        report = decision_stats(archive(), bot_id="waste-not")
        self.assertEqual(report["association"], "descriptive")
        self.assertEqual(report["coverage"], {
            "eligible_games": 7, "traced_games": 6, "missing_trace_games": 1,
            "recorded_prompts": 10, "matching_prompts": 10,
            "discretionary_prompts": 8, "discretionary_games": 6,
        })
        self.assertEqual(report["total_groups"], 3)
        self.assertEqual([(r["source"], r["rule_id"], r["decisions"], r["games"])
                          for r in report["groups"]],
                         [("rule", "use-push", 4, 4), ("fallback", None, 3, 3), ("guard", None, 1, 1)])
        self.assertEqual(len(report["groups"][0]["examples"]), 3)
        self.assertEqual(report["groups"][0]["examples"][0]["game_id"], "g1")
        self.assertEqual(report["groups"][0]["examples"][0]["decision_id"], 2)
        self.assertNotIn("private fixture hand", json.dumps(report))
        self.assertNotIn("428163", json.dumps(report))
        self.assertNotIn("rival-only", json.dumps(report))
        self.assertEqual(len(decision_stats(archive(), bot_id="waste-not", limit=1)["groups"]), 1)

    def test_cohorts_share_legal_options_and_take_only_first_decision_per_game(self):
        report = decision_stats(archive(), bot_id="waste-not", choices=CHOICES, opponent_card="Sunspine Lynx")
        compare = report["comparison"]
        self.assertEqual((compare["qualifying_prompts"], compare["qualifying_games"],
                          compare["ambiguous_prompts"]), (7, 5, 0))
        cohorts = {group["label"]: group for group in compare["choices"]}
        self.assertEqual([(e["game_id"], e["decision_id"]) for e in cohorts["Pass"]["examples"]], [("g1", 1)])
        self.assertEqual(cohorts["Pass"]["outcomes"]["win_rate"], 1)
        self.assertEqual(cohorts["Push"]["outcomes"], {
            "games": 1, "attempted": 2, "wins": 0, "draws": 0, "losses": 1,
            "incomplete": 1, "win_rate": 0,
        })
        self.assertEqual(compare["guard"]["outcomes"]["losses"], 1)
        self.assertEqual(compare["other"]["outcomes"]["draws"], 1)
        self.assertEqual(compare["other"]["examples"][0]["chosen"]["card"], "Swamp")

    def test_filters_and_other_seat_work_in_archived_training(self):
        source = {**archive(), "round": 0, "stage": "training", "training_id": "t-fixture"}
        result = decision_stats(source, bot_id="waste-not", filters={"play_draw": "play"}, decision="priority",
                                step="BEGIN_COMBAT", source_card="Bolt", opponent_card="Sunspine Lynx",
                                choices=CHOICES, limit=1)
        self.assertEqual(result["training_id"], "t-fixture")
        self.assertEqual(result["coverage"]["matching_prompts"], 3)
        self.assertEqual(result["comparison"]["qualifying_games"], 2)
        rival = decision_stats(source, bot_id="mono-red", filters={"play_draw": "draw"})
        self.assertEqual(rival["coverage"]["traced_games"], 2)
        self.assertEqual(rival["groups"][0]["rule_id"], "rival-only")
        self.assertEqual(rival["groups"][0]["games"], 2)

    def test_counts_repeated_decisions_without_recounting_the_game(self):
        source = archive()
        first = source["confrontations"][0]["matches"][0]["games"][0]
        first["decisions"].extend([
            prompt(4, [PUSH, PASS], PUSH, rule="use-push"),
            prompt(5, [PASS, {"id": "stop", "type": "stop"}], PASS),
            prompt(6, [PASS, {"id": "other-pass", "type": "pass"}], PASS),
        ])
        result = decision_stats(source, bot_id="waste-not")
        self.assertEqual(result["coverage"]["recorded_prompts"], 13)
        self.assertEqual(result["coverage"]["discretionary_prompts"], 9)
        group = result["groups"][0]
        self.assertEqual((group["rule_id"], group["decisions"], group["games"]), ("use-push", 5, 4))

    def test_turn_owner_and_revolt_filters_keep_unknown_observations_out(self):
        source = archive()
        first = source["confrontations"][0]["matches"][0]["games"][0]
        first["decisions"][0]["observation"].update(your_turn=False, revolt=False)
        first["decisions"][1]["observation"].update(your_turn=False, revolt=True)
        without_revolt = decision_stats(source, bot_id="waste-not", choices=CHOICES, your_turn=False, revolt=False)
        with_revolt = decision_stats(source, bot_id="waste-not", choices=CHOICES, your_turn=False, revolt=True)
        self.assertEqual(without_revolt["comparison"]["qualifying_games"], 1)
        self.assertEqual(without_revolt["comparison"]["choices"][1]["examples"][0]["decision_id"], 1)
        self.assertEqual(with_revolt["comparison"]["qualifying_games"], 1)
        self.assertEqual(with_revolt["comparison"]["choices"][0]["examples"][0]["decision_id"], 2)
        self.assertEqual(decision_stats(source, bot_id="waste-not", your_turn=True)["coverage"]["matching_prompts"], 0)
        with self.assertRaisesRegex(ValueError, "revolt"):
            decision_stats(source, bot_id="waste-not", revolt=0)

    def test_cost_filters_separate_ward_from_an_unrelated_choice_with_the_same_cost(self):
        source = archive()
        first = source['confrontations'][0]['matches'][0]['games'][0]
        for index, reason in enumerate(('ward', 'effect')):
            first['decisions'][index]['observation']['choice_context'] = {
                'reason': reason, 'costs': [{'kind': 'discard', 'amount': 1}],
            }
        params = {'bot_id': 'waste-not', 'choice_reason': 'ward', 'cost_kind': 'discard'}
        stats = decision_stats(source, **params)
        self.assertEqual(stats['coverage']['matching_prompts'], 1)
        report = decision_matchup_stats(source, **params)
        row, = report['rows']
        self.assertEqual(row['examples'][0]['decision_id'], 1)
        self.assertEqual(decision_matchup_stats(source, **{**params, 'cost_kind': 'sacrifice'})['rows'], [])

    def test_overlapping_selectors_and_boolean_value_are_handled_explicitly(self):
        source = archive()
        overlap = [{"label": "Card", "option": {"type": "card"}}, CHOICES[0]]
        comparison = decision_stats(source, bot_id="waste-not", choices=overlap)["comparison"]
        self.assertEqual(comparison["qualifying_games"], 0)
        self.assertEqual(comparison["ambiguous_prompts"], 1)
        numeric_false = [{"label": "Numeric", "option": {"value": 0}}, CHOICES[0]]
        self.assertEqual(decision_stats(source, bot_id="waste-not", choices=numeric_false)
                         ["comparison"]["qualifying_games"], 0)
        yes, no = {"type": "yes", "value": True}, {"type": "decline", "value": False}
        source["confrontations"][0]["matches"][0]["games"][0]["decisions"] = [
            prompt(4, [yes, no], no, decision="yes_no", source="Extinction Event")]
        parity = [{"label": "Impar", "option": {"value": True}}, {"label": "Par", "option": {"value": False}}]
        results = decision_stats(source, bot_id="waste-not", source_card="Extinction Event", choices=parity)
        self.assertEqual(results["comparison"]["choices"][1]["outcomes"]["wins"], 1)

    def test_rejects_open_archive_malformed_selectors_and_unknown_filters(self):
        source = archive()
        with self.assertRaisesRegex(ValueError, "closed"):
            decision_stats({**source, "status": "running"}, bot_id="waste-not")
        for kwargs, message in [({"limit": False}, "limit"), ({"decision": ""}, "decision"),
                                ({"filters": {"seed": 1}}, "filter"), ({"choices": [CHOICES[0]]}, "choices"),
                                ({"choices": [CHOICES[0], CHOICES[0]]}, "label"),
                                ({"choices": [CHOICES[0], {"label": "alt", "option": {"id": "option-1"}}]}, "option")]:
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(ValueError, message):
                decision_stats(source, bot_id="waste-not", **kwargs)
