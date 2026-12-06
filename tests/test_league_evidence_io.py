from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from solving_mtg.league_evidence import card_winrate, sample_judge_matches
from solving_mtg.league_review import packets
from solving_mtg.tournament import Tournament
from test_tournament import DECKS, ScriptedGames, game, ruleset


class LeagueEvidenceIoTest(TestCase):
    def test_SOL_AC_AR_01_judge_scans_unsampled_games_once_within_scope(self):
        with TemporaryDirectory() as directory:
            decks = {**DECKS, 'green': {'main': {'Forest': 60}, 'sideboard': {}}}
            tournament = Tournament.create(Path(directory), name='Fixture', decks=decks,
                                            matches_per_round=3, seed=42, practice_rounds=5)
            for bot in decks:
                tournament.publish_ruleset(1, bot, ruleset(bot))
            tournament.run_round(1, ScriptedGames(*[game(0)] * 18))
            archive = tournament.read_round(1)
            with patch.object(tournament, 'archived_match', wraps=tournament.archived_match) as load:
                sample = sample_judge_matches(archive, bot_id='burn', seed=9)
                self.assertEqual(len(sample['matches']), 2)
                load.assert_not_called()
                _, packet = next(packets(archive, ['burn'], 9))
                self.assertEqual(len(packet['games']), 4)
                self.assertEqual(packet['action_signals']['coverage']['eligible_games'], 12)
                self.assertCountEqual([call.args[1]['id'] for call in load.call_args_list],
                                      [f'r1-c{cross}-m{match}' for cross in (1, 2) for match in range(1, 4)])
                load.reset_mock()
                reply = card_winrate(archive, bot_id='burn', filters={'opponent_bot_id': 'uw'}, exposure='in_main')
                self.assertEqual({row['opponent_bot_id'] for row in reply['rows']}, {'uw'})
                self.assertEqual([call.args[1]['id'] for call in load.call_args_list], ['r1-c1-m1', 'r1-c1-m2', 'r1-c1-m3'])
