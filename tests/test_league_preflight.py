from unittest import TestCase

from solving_mtg.league_preflight import sideboard_issues


class LeaguePreflightTest(TestCase):
    def test_each_declared_matchup_swaps_registered_copies(self):
        deck = {'main': {'Island': 60}, 'sideboard': {'Negate': 4}}
        plan = {'id': 'control', 'when': {'opponent_is_archetype': 'control'},
                'in': {'Negate': 3}, 'out': {'Island': 3}}
        self.assertEqual(sideboard_issues({'sideboard': [plan]}, deck, ['control']), [])
        self.assertEqual(sideboard_issues({'sideboard': [plan]}, deck, ['control', 'red']), ['missing plan for red'])
        self.assertIn('control exceeds its registered sideboard',
                      sideboard_issues({'sideboard': [{**plan, 'in': {'Negate': 5}}]}, deck, ['control']))

    def test_declared_companion_stays_in_the_sideboard(self):
        deck = {'main': {'Island': 80}, 'sideboard': {'Yorion, Sky Nomad': 1}, 'companion': 'Yorion, Sky Nomad'}
        plan = {'id': 'red', 'when': {'opponent_is_archetype': 'red'},
                'in': {'Yorion, Sky Nomad': 1}, 'out': {'Island': 1}}
        self.assertIn('red consumes the declared companion', sideboard_issues({'sideboard': [plan]}, deck, ['red']))
