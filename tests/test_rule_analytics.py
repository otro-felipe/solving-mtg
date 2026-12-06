from copy import deepcopy
import json
import unittest

from solving_mtg.rule_analytics import find_rule_activations, rule_stats


def _decision(number, rule_id, *, seat=0, excluded_by=()):
    return {"id": number, "seat": seat, "decision": "priority", "turn": 4, "step": "END_TURN",
            "rule_id": rule_id, "excluded_by": list(excluded_by),
            "observation": {"own_hand": ["private fixture card"]}}


def _game(identifier, number, winner, *, decisions=(), status="complete", plans=None):
    return {"id": identifier, "game_number": number, "winner": winner, "status": status,
            "request": {"seed": 428163, "first": 0}, "decisions": list(decisions), **(
                {"sideboard_plans": plans} if plans is not None else {})}


def _source():
    return {
        "round": 1, "status": "closed",
        "rulesets": {
            "burn": {"version": 1, "archetype": "burn", "rules": [
                {"id": "burn-now", "title": "Burn", "decision": "priority"},
                {"id": "reserve", "title": "Reserve", "decision": "priority"},
                {"id": "unseen", "title": "Unseen", "decision": "mulligan"},
            ], "sideboard": [{"id": "pressure-uw"}, {"id": "unapplied"}]},
            "uw": {"version": 2, "archetype": "uw-control", "rules": [{"id": "burn-now"}]},
        },
        "confrontations": [{"bots": ["burn", "uw"], "matches": [
            {"id": "m1", "status": "complete", "winner": 0, "games": [
                _game("g1", 1, 0, decisions=[_decision(1, "burn-now", excluded_by=["reserve", "reserve"]),
                                              _decision(2, "burn-now"), _decision(3, "burn-now", seat=1)]),
                _game("g2", 2, 0, decisions=[_decision(1, "burn-now")], plans=["pressure-uw", None]),
            ]},
            {"id": "m2", "status": "complete", "winner": 1, "games": [
                _game("g3", 1, 1, decisions=[_decision(1, "burn-now", seat=1), _decision(2, None)]),
                _game("g4", 2, 1, decisions=[_decision(1, "burn-now", seat=1)]),
            ]},
            {"id": "m3", "status": "turn_limit", "winner": None, "games": [
                _game("g5", 1, None, decisions=[_decision(1, "burn-now")], status="turn_limit"),
            ]},
        ]}],
    }


class RuleAnalyticsTest(unittest.TestCase):
    def test_counts_both_use_kinds_without_double_counting_games_or_matches(self):
        report = rule_stats(_source(), bot_id="burn")
        self.assertEqual(report["association"], "descriptive")
        self.assertEqual(report["cohort"]["games"]["games"], 4)
        self.assertEqual(report["cohort"]["games"]["incomplete"], 1)
        self.assertEqual(report["cohort"]["matches"]["matches"], 2)
        self.assertEqual(report["cohort"]["decision_trace_games"]["attempted"], 4)
        rules = {rule["rule_id"]: rule for rule in report["rules"]}
        used = rules["burn-now"]
        self.assertEqual((used["chosen"], used["excluded"]), (4, 0))
        self.assertEqual((used["games"]["wins"], used["games"]["incomplete"]), (2, 1))
        self.assertEqual((used["matches"]["wins"], used["matches"]["incomplete"]), (1, 1))
        self.assertEqual(used["without_activation"]["games"]["losses"], 1)
        self.assertEqual(used["without_activation"]["matches"]["matches"], 0)
        self.assertEqual(used["evidence_unknown"]["matches"]["losses"], 1)
        self.assertEqual(rules["reserve"]["excluded"], 1)
        self.assertEqual(rules["unseen"]["chosen"], 0)
        self.assertEqual(rules["unseen"]["games"]["win_rate"], None)

    def test_sideboard_opportunities_and_applications_are_separate(self):
        report = rule_stats(_source(), bot_id="burn")
        self.assertEqual(report["cohort"]["sideboard_eligible_games"]["games"], 2)
        self.assertEqual(report["cohort"]["sideboard_evidence_games"]["games"], 1)
        plans = {plan["rule_id"]: plan for plan in report["sideboard_plans"]}
        self.assertEqual(plans["pressure-uw"]["applications"], 1)
        self.assertEqual(plans["pressure-uw"]["evidence_unknown"]["games"]["losses"], 1)
        self.assertEqual(plans["unapplied"]["applications"], 0)
        report = find_rule_activations(_source(), bot_id="burn", kind="sideboard")
        self.assertEqual([(a["game_id"], a["rule_id"], a["decision_id"]) for a in report["activations"]],
                         [("g2", "pressure-uw", None)])

    def test_evidence_lists_exact_ids_and_applies_filters_before_paginating(self):
        source = _source()
        filters = {"opponent_bot_id": "uw", "outcome": "win"}
        selection = {"bot_id": "burn", "rule_id": "burn-now", "kind": "chosen", "filters": filters}
        first = find_rule_activations(source, limit=1, **selection)
        second = find_rule_activations(source, cursor=first["next_cursor"], **selection)
        hits = first["activations"] + second["activations"]
        self.assertEqual(first["matched"], 3)
        self.assertEqual([(hit["game_id"], hit["decision_id"], hit["match_outcome"]) for hit in hits],
                         [("g1", 1, "win"), ("g1", 2, "win"), ("g2", 1, "win")])
        self.assertIsNone(second["next_cursor"])
        self.assertNotIn("private fixture card", json.dumps(first))
        self.assertNotIn("428163", json.dumps(first))
        changed = {**selection, "filters": {"outcome": "loss"}}
        with self.assertRaisesRegex(ValueError, "cursor"):
            find_rule_activations(source, cursor=first["next_cursor"], **changed)

    def test_same_analysis_works_on_training_artifact_and_other_seat(self):
        source = {**_source(), "round": 0, "stage": "training", "training_id": "t-fixture"}
        report = rule_stats(source, bot_id="uw", filters={"opponent_archetype": "burn"})
        self.assertEqual(report["training_id"], "t-fixture")
        self.assertEqual(report["rules"][0]["chosen"], 3)
        activations = find_rule_activations(source, bot_id="uw", filters={"outcome": "win"})
        self.assertEqual(activations["training_id"], "t-fixture")
        self.assertEqual([(x["game_id"], x["decision_id"]) for x in activations["activations"]], [("g3", 1), ("g4", 1)])

    def test_unknown_reported_rule_is_material_evidence_not_a_definition(self):
        source = _source()
        source["confrontations"][0]["matches"][0]["games"][0]["decisions"].append(_decision(9, "orphan"))
        rules = {row["rule_id"]: row for row in rule_stats(source, bot_id="burn")["rules"]}
        self.assertFalse(rules["orphan"]["defined"])
        self.assertEqual(rules["orphan"]["chosen"], 1)

    def test_refuses_live_data_and_unsupported_filters(self):
        source = deepcopy(_source())
        source["status"] = "running"
        for operation in (rule_stats, find_rule_activations):
            with self.assertRaisesRegex(ValueError, "closed"):
                operation(source, bot_id="burn")
        with self.assertRaisesRegex(ValueError, "kind"):
            find_rule_activations(_source(), bot_id="burn", kind="fallback")
        with self.assertRaisesRegex(ValueError, "limit"):
            find_rule_activations(_source(), bot_id="burn", limit=201)
        with self.assertRaisesRegex(ValueError, "seed"):
            rule_stats(_source(), bot_id="burn", filters={"seed": 428163})
