import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from solving_mtg.league_repairs import (_locate_position, _terminal_veto, check_action,
                                        collect_confirmed_findings, validate_repairs)
from solving_mtg.league_sessions import _expand_ruleset_changes, launch_command


class LeagueRepairRequirements(unittest.TestCase):
    finding = {
        'finding_id': 'defect-one', 'game_id': 'r1-c1-m1-g1',
        'decision_id': 7, 'episode_decision_ids': [6, 7],
    }
    expected = {'type': 'choose', 'card': 'Professor of Symbology', 'action_kind': 'cast_spell'}
    repair = {'finding_id': 'defect-one', 'decision_id': 6, 'expected': expected}

    def test_sol_ac_101_requires_every_finding_and_episode_anchor(self):
        self.assertEqual(validate_repairs([self.finding], [self.repair])[0]['game_id'], self.finding['game_id'])
        for repairs in ([], [{**self.repair, 'decision_id': 8}], [{**self.repair, 'finding_id': 'foreign'}]):
            with self.subTest(repairs=repairs), self.assertRaises(ValueError):
                validate_repairs([self.finding], repairs)

    def test_sol_ac_101_platform_defects_cannot_skip_the_repair_gate(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            report = root / 'judges/r1/example/matchups/other/attempt-01/review.json'
            report.parent.mkdir(parents=True)
            report.write_text(json.dumps({'findings': [
                {**self.finding, 'severity': 'blunder', 'layer': 'engine'},
                {**self.finding, 'finding_id': 'dsl', 'severity': 'mistake', 'layer': 'dsl'},
                {**self.finding, 'finding_id': 'tool-hypothesis', 'severity': 'tooling', 'layer': 'dsl'},
            ]}))
            self.assertEqual([item['finding_id'] for item in collect_confirmed_findings(root, 1, 'example')],
                             ['defect-one', 'dsl'])

    def test_sol_ac_102_checks_selected_and_offered_action_on_own_seat(self):
        action = {'type': 'card', 'card': 'Professor of Symbology', 'action_kind': 'cast_spell'}
        record = {'id': 6, 'seat': 0, 'chosen': action, 'options': [action]}
        self.assertTrue(check_action([record], 0, self.repair))
        self.assertFalse(check_action([{**record, 'options': []}], 0, self.repair))
        self.assertFalse(check_action([{**record, 'chosen': {'type': 'pass'}}], 0, self.repair))
        self.assertFalse(check_action([record], 1, self.repair))

    def test_sol_ac_102_engine_revisions_can_move_an_equivalent_decision(self):
        board = [{'card': 'Brushland', 'controller': 'self', 'permanent_id': 12, 'tapped': False}]
        anchor = {'id': 6, 'seat': 0, 'turn': 4, 'step': 'PRECOMBAT_MAIN', 'decision': 'priority',
                  'observation': {'own_life': 1, 'battlefield': board, 'own_hand': ['Enduring Innocence']}}
        rearranged = {**anchor, 'id': 8, 'observation': {
            **anchor['observation'], 'battlefield': [{**board[0], 'permanent_id': 24}],
        }}
        different = {**rearranged, 'id': 9, 'observation': {**rearranged['observation'], 'own_life': 2}}
        self.assertEqual(_locate_position(anchor, [different, rearranged]), rearranged)
        self.assertIsNone(_locate_position(anchor, [different]))
        self.assertIsNone(_locate_position(anchor, [rearranged, {**rearranged, 'id': 10}]))

    def test_sol_ac_102_a_proven_terminal_veto_removes_the_bad_action(self):
        original = {'chosen': {'type': 'card', 'action_kind': 'cast_spell', 'card': 'Enduring Innocence'}}
        safe = {'chosen': {'type': 'card', 'action_kind': 'cast_spell', 'card': 'Professor of Symbology'},
                'policy_exclusions': [{'card': 'Enduring Innocence', 'reason': 'terminal_mana_payment'}]}
        self.assertTrue(_terminal_veto(original, safe))
        self.assertFalse(_terminal_veto(original, {**safe, 'chosen': original['chosen']}))
        self.assertFalse(_terminal_veto(original, {**safe, 'policy_exclusions': []}))
        land = {'card': 'Mutavault', 'controller': 'opponent', 'types': ['land'], 'tapped': True}
        anchor = {**original, 'seat': 0, 'id': 7, 'turn': 4, 'step': 'PRECOMBAT_MAIN',
                  'decision': 'priority', 'observation': {'own_life': 1, 'battlefield': [land]}}
        moved = {**safe, **{key: anchor[key] for key in ('seat', 'turn', 'step', 'decision')},
                 'id': 8, 'observation': {'own_life': 1, 'battlefield': [{**land, 'tapped': False}]}}
        self.assertEqual(_locate_position(anchor, [moved]), moved)
        self.assertIsNone(_locate_position(anchor, [{**moved, 'policy_exclusions': []}]))


    def test_sol_ac_105_accepts_named_groups_from_a_ruleset_delta(self):
        groups = {'lands': ['Temple Garden', 'Starting Town', 'Brushland']}
        value = _expand_ruleset_changes({'rules': []}, {'card_groups': groups}, 2)
        self.assertEqual(value['card_groups'], groups)
        self.assertIn('model_reasoning_effort="high"', launch_command('codex', 'reply.txt'))
