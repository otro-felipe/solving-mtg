import unittest

from solving_mtg.league_repairs import check_action, validate_repairs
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

    def test_sol_ac_102_checks_selected_and_offered_action_on_own_seat(self):
        action = {'type': 'card', 'card': 'Professor of Symbology', 'action_kind': 'cast_spell'}
        record = {'id': 6, 'seat': 0, 'chosen': action, 'options': [action]}
        self.assertTrue(check_action([record], 0, self.repair))
        self.assertFalse(check_action([{**record, 'options': []}], 0, self.repair))
        self.assertFalse(check_action([{**record, 'chosen': {'type': 'pass'}}], 0, self.repair))
        self.assertFalse(check_action([record], 1, self.repair))

    def test_sol_ac_105_accepts_named_groups_from_a_ruleset_delta(self):
        groups = {'lands': ['Temple Garden', 'Starting Town', 'Brushland']}
        value = _expand_ruleset_changes({'rules': []}, {'card_groups': groups}, 2)
        self.assertEqual(value['card_groups'], groups)
        self.assertIn('model_reasoning_effort="high"', launch_command('codex', 'reply.txt'))
