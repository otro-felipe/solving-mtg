from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from solving_mtg.league_iteration import iterate


class LeagueIterationTest(unittest.TestCase):
    def test_sol_ac_ar_05_iterative_judges_request_one_match_per_outcome(self):
        with TemporaryDirectory() as folder:
            calls = []
            iterate(Path(folder), 2, ['a', 'b'], lead='a', seed=13, execute=lambda *args: calls.append(args))
        review = calls[0]
        self.assertEqual(review[0], 'solving_mtg.league_review')
        self.assertIn('--by-matchup', review)
        self.assertEqual(review[review.index('--per-outcome') + 1], '1')

    def test_sol_ac_104_the_lead_must_pass_before_the_other_authors(self):
        with TemporaryDirectory() as folder:
            calls = []
            def run(*args):
                calls.append(args)
                if args[0] == 'solving_mtg.league_trials':
                    raise ValueError('lead blocked')

            with self.assertRaisesRegex(ValueError, 'lead blocked'):
                iterate(Path(folder), 2, ['a', 'b', 'c'], lead='a', seed=13, execute=run)
            self.assertEqual([call[0] for call in calls], [
                'solving_mtg.league_review', 'solving_mtg.league_sessions', 'solving_mtg.league_trials',
            ])
            self.assertIn('a', calls[-1])
            self.assertNotIn('b', calls[-1])
