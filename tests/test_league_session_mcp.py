from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from solving_mtg.league_session_mcp import SessionScope, SessionServer
from solving_mtg.league_sessions import launch_command
from solving_mtg.tournament_feedback import list_tournament_feedback
from test_analytics import round_fixture


ROOT = Path(__file__).resolve().parents[1]


class LeagueSessionMcpTest(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.run = Path(directory.name)
        archive = round_fixture()
        archive['settings'] = {'decks': {'burn': {'main': {'Mountain': 60}, 'sideboard': {}},
                                         'uw': {'main': {'Island': 60}, 'sideboard': {}}}}
        archive['rulesets']['burn'].update(id='burn', rules=[{'id': name} for name in ('hold-burn', 'another')])
        other = deepcopy(archive['confrontations'][0])
        other['bots'] = ['other', 'uw']
        other['matches'][0]['games'][0]['id'] = 'unrelated-game'
        archive['confrontations'].append(other)
        (self.run / 'round-1.json').write_text(json.dumps(archive))
        (self.run / 'round-2.json').write_text(json.dumps({**archive, 'round': 2, 'status': 'draft'}))

    def connection(self, messages, round_number=1, reporter='judge:burn', opponent=None, feedback_only=False):
        command = [sys.executable, '-m', 'solving_mtg.league_session_mcp', '--run', str(self.run),
                   '--bot', 'burn', '--round', str(round_number), '--reporter', reporter]
        if opponent is not None:
            command.extend(['--opponent', opponent])
        if feedback_only:
            command.append('--feedback-only')
        requests = [{'method': 'initialize'}, *messages]
        data = '\n'.join(json.dumps({'id': index, 'jsonrpc': '2.0', **request})
                         for index, request in enumerate(requests)) + '\n'
        return subprocess.run(command, cwd=ROOT, input=data, text=True, capture_output=True, timeout=10)

    def calls(self, *requests, **scope):
        process = self.connection([{'method': 'tools/call', 'params': {'name': tool, 'arguments': args}}
                                   for tool, args in requests], **scope)
        self.assertEqual(process.returncode, 0, process.stderr)
        return [json.loads(line)['result'] for line in process.stdout.splitlines()[1:]]

    def test_stdio_lists_only_fixed_seat_tools_and_accepts_no_scoping_parameters(self):
        process = self.connection([{'method': 'tools/list'}])
        self.assertEqual(process.returncode, 0, process.stderr)
        items = json.loads(process.stdout.splitlines()[1])['result']['tools']
        self.assertEqual({tool['name'] for tool in items}, {
            'card_winrate', 'compact_game_history', 'decision_matchup_stats', 'decision_stats', 'rule_stats',
            'find_rule_activations', 'read_game', 'read_frozen_ruleset', 'mulligan_lab', 'report_tournament_feedback',
            'read_game_batch', 'sample_decision_evidence', 'query_matches', 'action_signals', 'compare_lines', 'read_action_episode',
        })
        for tool in items:
            fields = tool['inputSchema']['properties'].keys()
            self.assertFalse({'round_number', 'bot_id', 'training_id', 'reporter'} & fields)
            self.assertEqual('seed' in fields, tool['name'] == 'sample_decision_evidence')

    def test_sol_ac_103_signals_and_branches_are_scoped_to_the_assigned_seat(self):
        signals, wrong_rival, branch = self.calls(
            ('action_signals', {'limit': 2}),
            ('action_signals', {'opponent_bot_id': 'other'}),
            ('compare_lines', {'game_id': 'unrelated-game', 'decision_id': 2,
                               'alternatives': [{'type': 'pass'}]}),
            opponent='uw',
        )
        self.assertEqual(signals['structuredContent']['filters'], {'opponent_bot_id': 'uw'})
        self.assertTrue(wrong_rival['isError'])
        self.assertTrue(branch['isError'])
        episode, = self.calls(('read_action_episode', {'game_id': 'g1', 'decision_ids': [2, 3]}),
                              opponent='uw')
        rows = episode['structuredContent']['decisions']
        self.assertEqual([row['id'] for row in rows], [2, 3])
        self.assertIn('option_count', rows[0])
        self.assertNotIn('own_hand', rows[0].get('observation', {}))

    def test_sol_ac_103_judge_can_branch_an_assigned_archived_game(self):
        class BranchEngine:
            def __enter__(self):
                return self
            def __exit__(self, *exc):
                return None
            def version(self):
                return 'frozen'
            def __call__(self, request):
                return {'status': 'complete', 'winner': 0, 'turns': 5, 'override_applied': 'override' in request,
                        'decisions': [
                            {'id': 2, 'seat': 0, 'step': 'PRECOMBAT_MAIN'},
                            {'id': 3, 'seat': 1, 'observation': {'own_hand': ['Other seat secret']}},
                            {'id': 4, 'seat': 0, 'step': 'BEGIN_COMBAT', 'observation': {'own_life': 12}},
                        ]}

        server = SessionServer(SessionScope(self.run, 'burn', 1, 'judge:burn:uw', 'uw'))
        server.archive['settings']['engine_version'] = 'frozen'
        server.archived_engine_factory = lambda **_: BranchEngine()
        with patch('solving_mtg.mcp.game_request_from_archive', return_value={}) as request:
            result = server.call('compare_lines', {'game_id': 'g1', 'decision_id': 2,
                                                   'alternatives': [{'type': 'pass'}], 'followup': 1})
        self.assertEqual(request.call_args.args[1:], ('g1', 'burn', 2))
        self.assertTrue(result['alternatives'][0]['applied'])
        self.assertEqual([decision['id'] for decision in result['alternatives'][0]['followup']], [4])
        self.assertNotIn('Other seat secret', json.dumps(result))

    def test_only_authors_can_request_isolated_mana_trials(self):
        process = self.connection([{'method': 'tools/list'}], reporter='author:burn')
        self.assertEqual(process.returncode, 0, process.stderr)
        items = json.loads(process.stdout.splitlines()[1])['result']['tools']
        schema, = [tool['inputSchema'] for tool in items if tool['name'] == 'run_manabase_trial']
        self.assertFalse({'bot_id', 'round_number', 'training_id'} & schema['properties'].keys())
        self.assertEqual(set(schema['required']), {'candidate_deck', 'seed', 'query'})
        rejected, = self.calls(('run_manabase_trial', {'candidate_deck': {}, 'seed': 99, 'query': {'turn': 3}}))
        self.assertTrue(rejected['isError'])

    def training_batch(self, suffix, *, source_round=1, first_bot='burn', status='closed'):
        identifier = f't-{suffix * 24}'
        batch = round_fixture()
        batch.update(round=0, stage='training', status=status, training_id=identifier,
                     source_round=source_round, training_seed=99182736)
        if first_bot != 'burn':
            batch['rulesets'][first_bot] = batch['rulesets'].pop('burn')
            batch['confrontations'][0]['bots'][0] = first_bot
        game = batch['confrontations'][0]['matches'][0]['games'][0]
        game['decisions'][1]['rule_id'] = 'training-only-rule'
        training = self.run / 'training'
        training.mkdir(exist_ok=True)
        (training / f'{identifier}.json').write_text(json.dumps(batch))
        return identifier

    def test_training_id_is_advertised_only_for_unrestricted_author_evidence_tools(self):
        expected = {'query_matches', 'read_game', 'compact_game_history', 'read_game_batch'}
        for reporter, opponent in (('author:burn', None), ('author:burn', 'uw'), ('coach:burn', None),
                                   ('judge:burn', None), ('author:uw', None)):
            with self.subTest(reporter=reporter, opponent=opponent):
                process = self.connection([{'method': 'tools/list'}], reporter=reporter, opponent=opponent)
                self.assertEqual(process.returncode, 0, process.stderr)
                items = json.loads(process.stdout.splitlines()[1])['result']['tools']
                supports_training = {tool['name'] for tool in items
                                     if 'training_id' in tool['inputSchema']['properties']}
                allowed = expected if reporter == 'author:burn' and opponent is None else set()
                self.assertEqual(supports_training, allowed)
                self.assertTrue(all('training_id' not in tool['inputSchema']['required'] for tool in items))

    def test_author_can_reconnect_and_continue_own_training_evidence_without_leaks(self):
        identifier = self.training_batch('a')
        request = {'game_id': 'g1', 'decision_id': 2}
        first, exact, compact, batch, summary, last = self.calls(
            ('read_game', request),
            ('read_game', {**request, 'training_id': identifier}),
            ('compact_game_history', {'game_id': 'g1', 'training_id': identifier, 'limit': 1}),
            ('read_game_batch', {'games': [request, {'game_id': 'g1'}], 'training_id': identifier,
                                 'decision_limit': 1}),
            ('query_matches', {'turn': 3, 'training_id': identifier}),
            ('read_game', request),
            reporter='author:burn',
        )
        self.assertFalse(any(item.get('isError') for item in (first, exact, compact, batch, summary, last)))
        self.assertEqual(first['structuredContent']['decisions'][0]['rule_id'], 'hold-burn')
        self.assertEqual(last['structuredContent'], first['structuredContent'])
        self.assertEqual(exact['structuredContent']['decisions'][0]['rule_id'], 'training-only-rule')
        self.assertEqual(compact['structuredContent']['decisions'][0]['rule_id'], 'training-only-rule')
        self.assertEqual(batch['structuredContent']['games'][0]['decisions'][0]['id'], 2)
        self.assertEqual(summary['structuredContent']['coverage']['eligible_games'], 6)
        for item in (exact, compact, batch, summary):
            value = item['structuredContent']
            self.assertEqual(value['training_id'], identifier)
            serialized = json.dumps(value)
            self.assertNotIn('Other seat', serialized)
            self.assertNotIn('8675309', serialized)
            self.assertNotIn('99182736', serialized)

        continuation = batch['structuredContent']['games'][1]['continue_with']
        self.assertEqual(continuation['training_id'], identifier)
        fresh, = self.calls(('compact_game_history', continuation), reporter='author:burn')
        self.assertEqual(fresh['structuredContent']['decisions'][0]['id'], 3)
        self.training_batch('a', source_round=2)
        moved, = self.calls(('compact_game_history', continuation), reporter='author:burn')
        self.assertTrue(moved.get('isError'))

    def test_training_scope_is_revalidated_across_connections_and_tools(self):
        valid = self.training_batch('a')
        private = self.training_batch('b', first_bot='other')
        other_round = self.training_batch('c', source_round=2)
        open_batch = self.training_batch('d', status='running')
        for identifier in (private, other_round, open_batch, '../round-1', None):
            with self.subTest(identifier=identifier):
                replies = self.calls(
                    ('query_matches', {'turn': 3, 'training_id': identifier}),
                    ('read_game', {'game_id': 'g1', 'training_id': identifier}),
                    ('compact_game_history', {'game_id': 'g1', 'training_id': identifier}),
                    ('read_game_batch', {'games': [{'game_id': 'g1'}], 'training_id': identifier}),
                    reporter='author:burn',
                )
                self.assertTrue(all(reply.get('isError') for reply in replies))
        self.assertTrue(self.calls(('rule_stats', {'training_id': valid}), reporter='author:burn')[0].get('isError'))
        for reporter, opponent in (('author:burn', 'uw'), ('judge:burn', None), ('coach:burn', None)):
            reply, = self.calls(('read_game', {'game_id': 'g1', 'training_id': valid}),
                                reporter=reporter, opponent=opponent)
            self.assertTrue(reply.get('isError'))

    def test_blocks_overrides_and_outside_games_but_allows_own_exact_decision_and_probability(self):
        denial = [('read_game', {'game_id': 'g1', key: value}) for key, value in (
            ('bot_id', 'uw'), ('round_number', 2), ('training_id', 'private'), ('seed', 23), ('limit', 1000),
        )]
        denied = [*denial, ('read_game', {'game_id': 'unrelated-game'}),
                  ('read_game', {'game_id': 'g1', 'decision_id': 1}), ('run_round', {}), ('upload_tournament', {}),
                  ('mulligan_lab', {'requirements': [], 'sideboard_plans': []})]
        rows = self.calls(*denied, ('read_game', {'game_id': 'g1', 'decision_id': 2}),
                          ('mulligan_lab', {'requirements': [{'cards': ['Mountain']}], 'turns': []}))
        self.assertTrue(all(item['isError'] for item in rows[:-2]))
        game = rows[-2]['structuredContent']
        self.assertEqual((game['round'], game['bot_id']), (1, 'burn'))
        self.assertEqual([item['id'] for item in game['decisions']], [2])
        self.assertNotIn('Other seat', json.dumps(game))
        self.assertNotIn('8675309', json.dumps(game))
        self.assertEqual(rows[-1]['structuredContent']['scenarios'][0]['main_size'], 60)
        self.assertEqual(rows[-1]['structuredContent']['round_number'], 1)

    def test_large_request_is_rejected_and_following_request_still_works(self):
        rejected, following = (
            self.connection([{'method': 'tools/call', 'params': {'name': 'read_game',
                             'arguments': {'game_id': 'a' * 30000}}}, {'method': 'tools/list'}]).stdout.splitlines()[1:]
        )
        self.assertIn('error', json.loads(rejected))
        self.assertIn('tools', json.loads(following)['result'])

    def test_rule_reports_page_and_bind_cursor_to_filters(self):
        first, = self.calls(('rule_stats', {'limit': 1}))
        page = first['structuredContent']
        self.assertEqual(len(page['rules']), 1)
        second, rejected = self.calls(('rule_stats', {'cursor': page['next_cursor'], 'limit': 1}),
                                      ('rule_stats', {'cursor': page['next_cursor'], 'filters': {'outcome': 'loss'}}))
        self.assertEqual(len(second['structuredContent']['rules']), 1)
        self.assertTrue(rejected['isError'])

    def test_frozen_rule_text_can_be_read_directly_or_per_page(self):
        first, found, denied, unknown = self.calls(
            ('read_frozen_ruleset', {'limit': 1}),
            ('read_frozen_ruleset', {'rule_id': 'another'}),
            ('read_frozen_ruleset', {'bot_id': 'uw'}),
            ('read_frozen_ruleset', {'rule_id': 'invented'}),
        )
        page = first['structuredContent']
        second, = self.calls(('read_frozen_ruleset', {'cursor': page['next_cursor'], 'limit': 1}))
        self.assertEqual((page['round'], page['bot_id'], page['total_rules']), (1, 'burn', 2))
        self.assertEqual(page['rules'], [{'id': 'hold-burn'}])
        self.assertEqual(second['structuredContent']['rules'], [{'id': 'another'}])
        self.assertEqual(found['structuredContent']['rules'], [{'id': 'another'}])
        self.assertTrue(denied['isError'] and unknown['isError'])

    def test_heavy_history_shortens_pages_without_losing_decisions_or_options(self):
        from solving_mtg.league_session_mcp import RESULT_BYTES

        archive_path = self.run / 'round-1.json'
        archive = json.loads(archive_path.read_bytes())
        game = archive['confrontations'][0]['matches'][0]['games'][0]
        game['decisions'] = [{'id': index, 'seat': 0, 'decision': 'target', 'turn': 8,
                              'chosen': {'type': 'card', 'card': 'chosen'},
                              'observation': {'own_hand': [str(index) + 'a' * 500]},
                              'options': [{'type': 'card', 'card': str(option) + 'b' * 470}
                                          for option in range(12)]}
                             for index in range(1, 13)]
        archive_path.write_text(json.dumps(archive))
        for tool in ('compact_game_history', 'read_game'):
            with self.subTest(tool=tool):
                args = {'game_id': 'g1', 'limit': 8}
                if tool == 'compact_game_history':
                    args.update(option_limit=12, mode='focused', turn_min=8, turn_max=8)
                ids = []
                while True:
                    reply, = self.calls((tool, args))
                    self.assertFalse(reply.get('isError'), reply)
                    page = reply['structuredContent']
                    self.assertLessEqual(len(json.dumps(page, ensure_ascii=False).encode()), RESULT_BYTES)
                    self.assertLess(len(page['decisions']), 8)
                    self.assertTrue(page['decisions'])
                    if tool == 'compact_game_history':
                        self.assertEqual(page['initial_state']['own_hand'], [str(len(ids) + 1) + 'a' * 500])
                    ids.extend(row['id'] for row in page['decisions'])
                    self.assertTrue(all(len(row['options']) == 12 for row in page['decisions']))
                    if not page['next_cursor']:
                        break
                    self.assertLess(len(ids), 12)
                    args['cursor'] = page['next_cursor']
                self.assertEqual(ids, list(range(1, 13)))

    def test_multiple_pages_and_decision_expansion_reuse_one_seat_projection(self):
        from solving_mtg.analytics import _records
        from solving_mtg.league_session_mcp import SessionScope, SessionServer
        server = SessionServer(SessionScope(self.run, 'burn', 1, 'judge:burn'))
        with (patch('solving_mtg.analytics._records', wraps=_records) as load,
              patch('solving_mtg.league_evidence._records', wraps=_records) as compact_load):
            first = server.call('compact_game_history', {'game_id': 'g1', 'limit': 1})
            server.call('compact_game_history', {'game_id': 'g1', 'cursor': first['next_cursor']})
            server.call('read_game', {'game_id': 'g1', 'decision_id': 2})
            self.assertEqual(load.call_count + compact_load.call_count, 1)
            server.call('read_game', {'game_id': 'g2'})
            server.call('read_game', {'game_id': 'g1'})
            self.assertEqual(load.call_count + compact_load.call_count, 3)

    def test_bulk_evidence_reads_exact_decisions_and_resumes_each_game(self):
        requests = [{'game_id': 'g1', 'decision_id': 2}, {'game_id': 'g2'}]
        first, second_complete = self.calls(
            ('read_game_batch', {'games': requests, 'limit': 1, 'option_limit': 1}),
            ('read_game_batch', {'games': requests, 'decision_limit': 1}),
        )
        page = first['structuredContent']
        self.assertEqual((page['bot_id'], page['total_references']), ('burn', 2))
        exact, = page['games']
        self.assertEqual(exact['game']['id'], 'g1')
        self.assertEqual([row['id'] for row in exact['decisions']], [2])
        self.assertLessEqual(len(exact['decisions'][0]['options']), 1)
        self.assertNotIn('Other seat', json.dumps(exact))
        second, wrong_cursor, wrong_seat, outside = self.calls(
            ('read_game_batch', {'games': requests, 'cursor': page['next_cursor'], 'option_limit': 1}),
            ('read_game_batch', {'games': list(reversed(requests)), 'cursor': page['next_cursor'], 'option_limit': 1}),
            ('read_game_batch', {'games': [{'game_id': 'g1', 'decision_id': 1}]}),
            ('read_game_batch', {'games': [{'game_id': 'unrelated-game'}]}),
        )
        self.assertEqual([item['game']['id'] for item in second['structuredContent']['games']], ['g2'])
        self.assertTrue(all(row.get('isError') for row in (wrong_cursor, wrong_seat, outside)))
        _, initial_history = second_complete['structuredContent']['games']
        if initial_history['next_cursor']:
            continued, = self.calls(('compact_game_history', initial_history['continue_with']))
            self.assertFalse(continued.get('isError'), continued)
            self.assertNotEqual(continued['structuredContent']['decisions'][0]['id'],
                                initial_history['decisions'][0]['id'])

    def test_bulk_history_rejects_ambiguous_and_unbounded_requests(self):
        requests = (
            [], [{'game_id': 'g1'}] * 10, [{'game_id': 'g1'}] * 2,
            [{'game_id': 'g1', 'decision_id': 2, 'turn_min': 1}],
            [{'game_id': 'g1', 'decision_id': True}], [{'game_id': 'g1', 'seat': 1}],
        )
        bad = self.calls(*[('read_game_batch', {'games': games}) for games in requests])
        self.assertTrue(all(row.get('isError') for row in bad))

    def test_sample_returns_own_anchors_that_can_be_read_together(self):
        sampled, = self.calls(('sample_decision_evidence', {'rule_id': 'hold-burn', 'unit': 'match',
                                                            'outcome': 'win', 'seed': 119, 'count': 3}))
        self.assertFalse(sampled.get('isError'), sampled)
        sample = sampled['structuredContent']
        row, = sample['samples']
        self.assertEqual((sample['total_eligible'], row['match_id']), (1, 'm1'))
        anchors = [{key: game['anchor'][key] for key in ('game_id', 'decision_id')} for game in row['games']]
        bulk, = self.calls(('read_game_batch', {'games': anchors}))
        self.assertEqual([row['game']['id'] for row in bulk['structuredContent']['games']], ['g1', 'g2', 'g3'])

    def test_feedback_is_bound_to_identity_scope_and_game(self):
        report = {'title': 'Check pile', 'category': 'engine', 'expected': 'A', 'observed': 'B'}
        forgery, wrong_game, valid = self.calls(
            ('report_tournament_feedback', {**report, 'reporter': 'different'}),
            ('report_tournament_feedback', {**report, 'evidence': {'game_id': 'unrelated-game'}}),
            ('report_tournament_feedback', {**report, 'evidence': {
                'game_id': 'g1', 'decision_id': 2, 'tool_name': 'read_game'}}),
        )
        self.assertTrue(forgery['isError'])
        self.assertTrue(wrong_game['isError'])
        self.assertEqual(valid['structuredContent']['status'], 'open')
        entry, = list_tournament_feedback(self.run)['rows']
        self.assertEqual((entry['reporter'], entry['round_number'], entry['bot_id']), ('judge:burn', 1, 'burn'))
        self.assertEqual(entry['evidence']['tool_name'], 'read_game')
        self.assertNotIn('call_id', entry['evidence'])

    def test_sol_ac_003_author_remembers_only_own_feedback_across_rounds_and_retries(self):
        from solving_mtg.tournament_feedback import report_tournament_feedback

        archive = json.loads((self.run / 'round-1.json').read_text())
        (self.run / 'round-2.json').write_text(json.dumps({**archive, 'round': 2}))
        for number, reporter, bot in ((1, 'author:burn', 'burn'), (2, 'author:burn', 'burn'),
                                      (3, 'author:burn', 'burn'), (1, 'judge:burn', 'burn'), (1, 'author:uw', 'uw')):
            report_tournament_feedback(self.run, reporter=reporter, bot_id=bot, round_number=number,
                                       category='ruleset', title='A finding', expected='A', observed='B')
        first, forged = self.calls(('list_tournament_feedback', {'limit': 1}),
                                   ('list_tournament_feedback', {'reporter': 'author:uw'}),
                                   reporter='author:burn', round_number=2)
        second, = self.calls(('list_tournament_feedback', {
            'limit': 1, 'cursor': first['structuredContent']['next_cursor'],
        }), reporter='author:burn', round_number=2)
        rows = first['structuredContent']['rows'] + second['structuredContent']['rows']
        self.assertEqual([(row['reporter'], row['round_number']) for row in rows],
                         [('author:burn', 1), ('author:burn', 2)])
        self.assertIsNone(second['structuredContent']['next_cursor'])
        self.assertTrue(forged['isError'])

    def test_sol_ac_003_opening_author_can_report_without_exposing_unplayed_rounds(self):
        archive = self.run / 'round-1.json'
        archive.write_text(json.dumps({'status': 'draft', 'round': 1}))
        (self.run / 'tournament.json').write_text(json.dumps({'decks': {'burn': {}, 'uw': {}}}))
        process = self.connection([{'method': 'tools/list'}], reporter='author:burn', feedback_only=True)
        self.assertEqual(process.returncode, 0, process.stderr)
        items = json.loads(process.stdout.splitlines()[1])['result']['tools']
        self.assertEqual({tool['name'] for tool in items},
                         {'report_tournament_feedback', 'list_tournament_feedback'})
        report = {'category': 'dsl', 'title': 'A model limitation', 'expected': 'A', 'observed': 'B'}
        denied, wrong_game, stored = self.calls(
            ('read_game', {'game_id': 'g1'}),
            ('report_tournament_feedback', {**report, 'evidence': {'game_id': 'g1'}}),
            ('report_tournament_feedback', report), reporter='author:burn', feedback_only=True,
        )
        self.assertTrue(denied['isError'])
        self.assertTrue(wrong_game['isError'])
        self.assertFalse(stored.get('isError'), stored)
        entry, = list_tournament_feedback(self.run)['rows']
        self.assertEqual((entry['reporter'], entry['round_number'], entry['bot_id']), ('author:burn', 1, 'burn'))
        for scope in ({'reporter': 'judge:burn'}, {'reporter': 'author:uw'}, {'round_number': 2, 'reporter': 'author:burn'}):
            self.assertNotEqual(self.connection([], feedback_only=True, **scope).returncode, 0)
        from solving_mtg.league_session_mcp import SessionScope
        command = launch_command('codex', self.run / 'reply.txt',
                                 scope=SessionScope(self.run, 'burn', 1, 'author:burn', feedback_only=True))
        tools, = [arg.partition('=')[2] for arg in command if '.enabled_tools=' in arg]
        self.assertEqual(set(json.loads(tools)), {'report_tournament_feedback', 'list_tournament_feedback'})

    def test_cannot_connect_to_a_draft_with_game_evidence_and_has_no_shell(self):
        self.assertNotEqual(self.connection([], round_number=2).returncode, 0)
        command = launch_command('codex', self.run / 'reply.txt')
        self.assertIn('shell_tool', command)
        self.assertFalse(any('mcp_servers' in arg for arg in command))
        from solving_mtg.league_session_mcp import SessionScope
        scoped = launch_command('codex', self.run / 'reply.txt', scope=SessionScope(self.run, 'burn', 1, 'judge:burn'))
        self.assertTrue(any('.enabled_tools=' in arg for arg in scoped))
        self.assertTrue(any(f'.cwd={json.dumps(str(ROOT))}' in arg for arg in scoped))
