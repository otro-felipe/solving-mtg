from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase

from solving_mtg.league_session_mcp import SessionScope, SessionServer
from solving_mtg.tournament_feedback import list_tournament_feedback
from test_analytics import round_fixture


class LeagueMatchupScopeTest(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.run = Path(directory.name)
        archive = round_fixture()
        archive['rulesets']['burn']['id'] = 'burn'
        archive['rulesets']['other'] = {'id': 'other', 'version': 1, 'archetype': 'other-control'}
        archive['settings'] = {'decks': {bot: {'main': {card: 60}, 'sideboard': {}}
                                         for bot, card in [('burn', 'Mountain'), ('uw', 'Island'), ('other', 'Swamp')]}}
        other = deepcopy(archive['confrontations'][0])
        other['bots'][1] = 'other'
        for match in other['matches']:
            match['id'] = 'other-' + match['id']
            for game in match['games']:
                game['id'] = 'other-' + game['id']
        archive['confrontations'].append(other)
        (self.run / 'round-1.json').write_text(json.dumps(archive))

    def judge(self, opponent='uw'):
        return SessionServer(SessionScope(self.run, 'burn', 1, f'judge:burn:{opponent}', opponent_bot_id=opponent))

    def test_judge_aggregate_only_sees_assigned_matchup_and_author_scope_is_unchanged(self):
        judge = self.judge()
        report = judge.call('card_winrate', {'card': 'Lightning Strike'})
        self.assertEqual({row['opponent_bot_id'] for row in report['rows']}, {'uw'})
        self.assertEqual(report, judge.call('card_winrate', {'card': 'Lightning Strike',
                                                            'filters': {'opponent_bot_id': 'uw'}}))
        with self.assertRaisesRegex(ValueError, 'assigned matchup'):
            judge.call('decision_matchup_stats', {'filters': {'opponent_bot_id': 'other'}})
        with self.assertRaisesRegex(ValueError, 'assigned matchup'):
            self.judge('registered-never-played')
        author = SessionServer(SessionScope(self.run, 'burn', 1, 'author:burn'))
        own = author.call('card_winrate', {'card': 'Lightning Strike'})
        self.assertEqual({row['opponent_bot_id'] for row in own['rows']}, {'uw', 'other'})

    def test_read_compact_mulligan_and_feedback_pin_to_same_opponent(self):
        judge = self.judge()
        self.assertEqual(judge.scope.cli_args()[-2:], ['--opponent', 'uw'])
        feedback = {'title': 'Check line', 'category': 'engine', 'expected': 'A', 'observed': 'B'}
        for tool, args in [('read_game', {'game_id': 'other-g1'}),
                           ('compact_game_history', {'game_id': 'other-g1', 'mode': 'focused'}),
                           ('report_tournament_feedback', {**feedback, 'evidence': {'game_id': 'other-g1'}})]:
            with self.subTest(tool=tool), self.assertRaisesRegex(ValueError, 'requested bot and round'):
                judge.call(tool, args)
        self.assertEqual(list_tournament_feedback(self.run)['rows'], [])
        game = judge.call('read_game', {'game_id': 'g1', 'decision_id': 2})
        self.assertEqual(game['game']['opponent_bot_id'], 'uw')
        self.assertNotIn('Other seat', json.dumps(game))
        judge.call('report_tournament_feedback', {**feedback, 'evidence': {'game_id': 'g1', 'decision_id': 2}})
        self.assertEqual(list_tournament_feedback(self.run)['rows'][0]['reporter'], 'judge:burn:uw')
        params = {'requirements': [{'cards': ['Mountain']}], 'turns': []}
        probabilities = judge.call('mulligan_lab', params)
        self.assertEqual(probabilities['opponent_bot_id'], 'uw')
        with self.assertRaisesRegex(ValueError, 'assigned matchup'):
            judge.call('mulligan_lab', {**params, 'opponent_bot_id': 'other'})

    def test_stdio_combines_focused_history_and_matchup_scope(self):
        command = [sys.executable, '-m', 'solving_mtg.league_session_mcp', *self.judge().scope.cli_args()]
        def compact(index, game_id):
            return {'id': index, 'method': 'tools/call', 'params': {'name': 'compact_game_history',
                    'arguments': {'game_id': game_id, 'mode': 'focused', 'turn_min': 3, 'turn_max': 3}}}
        requests = [{'id': 1, 'method': 'initialize'}, compact(2, 'g1'), compact(3, 'other-g1')]
        data = ''.join(json.dumps({'jsonrpc': '2.0', **item}) + '\n' for item in requests)
        result = subprocess.run(command, input=data, cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, timeout=5, check=True)
        _, expected, refused = map(json.loads, result.stdout.splitlines())
        page = expected['result']['structuredContent']
        self.assertEqual(page['game']['opponent_bot_id'], 'uw')
        self.assertEqual([item['id'] for item in page['decisions']], [2])
        self.assertTrue(refused['result']['isError'])
