from unittest import TestCase

from solving_mtg.league_trials import recommended_arm, test_arms as trial_arms, trial_rivals


def control(delta, incomplete=0):
    return {'comparison': {'delta_win_rate': delta, 'incomplete_blocks': incomplete}}


class LeagueTrialTest(TestCase):
    def test_trials_preserve_baseline_when_missing_or_tied_and_ignore_technical_failures(self):
        self.assertIsNone(recommended_arm({'rules': [control(0)], 'bundle': [control(0.1, 1)]}))
        self.assertEqual(recommended_arm({'rules': [control(0.1)], 'bundle': [control(0.1)]}), 'rules')
        self.assertIsNone(recommended_arm({'rules': [control(0.25), control(-0.25)]}))

    def test_rivals_stay_registered_and_distinct(self):
        self.assertEqual(trial_rivals(['unknown', 'red', 'red', 'uw'], 'red', ['red', 'uw', 'black']), ['uw'])
        self.assertEqual(trial_rivals([], 'red', ['red', 'uw']), ['uw'])

    def test_companion_survives_a_main_and_sideboard_candidate(self):
        companion = 'Yorion, Sky Nomad'
        original = {'main': {'Island': 80}, 'sideboard': {companion: 1}, 'companion': companion}
        candidate = {'main': {'Plains': 1, 'Island': 79}, 'sideboard': {companion: 1}}
        prior = {'version': 'r1', 'rules': []}
        arms = trial_arms({'ruleset': {**prior, 'version': 'r2'}, 'deck_candidate': candidate}, prior, original)
        self.assertEqual(arms['deck'][1]['companion'], companion)
        self.assertNotIn('companion', candidate)
