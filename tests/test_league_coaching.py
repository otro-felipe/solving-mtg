import json
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from solving_mtg import league_coaching


def receipt(tool, *, id=1, server='league_evidence', status='completed', arguments=None, data=None):
    return {'type': 'item.completed', 'item': {'id': f'item_{id}', 'type': 'mcp_tool_call', 'server': server,
        'tool': tool, 'status': status, 'arguments': arguments or {},
        'result': {'structured_content': data or {}, 'content': [{'text': 'fixture receipt body withheld'}]},
        'error': None if status == 'completed' else 'fixture private diagnostic'}}


def audit():
    return {'bot_id': 'black', 'round': 3,
            'prompt_changes': ['Pedir que el autor muestree derrotas por regla.'],
            'analysis_changes': ['Separar juego ganado de partida perdida.'],
            'test_next': {'kind': 'tech_card', 'opponent_bot_id': 'red', 'hypothesis': 'Necesita una respuesta barata.',
                          'evidence': 'r2-c26-m19-g2 D232', 'test': 'Ensayo BO3 pareado del sideboard.',
                          'swap': {'zone': 'sideboard', 'in': {'Cut Down': 1}, 'out': {'Duress': 1}}}}


class LeagueCoachingTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.run = Path(temp.name)
        self.author = self.run / 'authors/r3/black/attempt-02'
        self.author.mkdir(parents=True)
        self.write(self.run / 'roster.json', [{'id': 'black'}, {'id': 'red'}])
        (self.author / 'prompt.md').write_text(
            'Analiza cada cruce con evidencia.\n'
            'Tu lista registrada: {"main":{"Swamp":24},"sideboard":{"Duress":2}}\n'
            'Reglas aprobadas anteriores: fixture old rules withheld\n'
            'Feedback del juez y ensayos que puedes usar: fixture private reviewer feedback\n'
            'Haz un ensayo pareado y justifica cada propuesta.\n', encoding='utf-8')
        self.write(self.author / 'proposal.json', {
            'ruleset': {'id': 'black', 'version': 'r3', 'rules': ['fixture full ruleset withheld']},
            'rationale': ['Mantengo Duress contra control.', 'r2-c26-m19-g2 D232 pide removal más barato.'],
            'deck_candidate': {'main': {'Swamp': 24}, 'sideboard': {'Duress': 1, 'Cut Down': 1}},
            'test_opponents': ['red'],
        })
        self.write(self.author / 'trial.json', {
            'bot_id': 'black', 'source_round': 2, 'recommended': 'deck', 'trial_bo3_per_arm': 8,
            'arms': {'deck': [{'bot_id': 'black', 'opponent_bot_id': 'red',
                               'comparison': {'paired_matches_per_arm': 8, 'delta_win_rate': 0.125,
                                              'ci95_win_rate': [-0.125, 0.375], 'raw': 'fixture raw trial withheld'},
                               'baseline': {'matches': 8, 'wins': 3}, 'candidate': {'matches': 8, 'wins': 4}}]},
        })
        events = [
            {'type': 'item.completed', 'item': {'type': 'reasoning', 'text': 'fixture hidden reasoning withheld'}},
            receipt('read_game', arguments={'game_id': 'r2-c26-m19-g2', 'decision_id': 232},
                    data={'round': 2, 'bot_id': 'black', 'game': {'id': 'r2-c26-m19-g2', 'opponent_bot_id': 'red'},
                          'decisions': [{'id': 232, 'observation': 'fixture private state withheld'}]}),
            receipt('decision_matchup_stats', id=2, arguments={'filters': {'opponent_bot_id': 'red'}},
                    data={'round': 2, 'bot_id': 'black', 'total_rows': 18, 'rows': ['fixture private rows withheld']}),
            receipt('read_game', id=3, status='failed', arguments={'game_id': 'r2-c26-m22-g1'}),
            receipt('read_game', id=4, data={'round': 2, 'bot_id': 'red'}),
            receipt('read_game', id=5, server='unrelated'),
            receipt('invented_tool', id=6),
            receipt('read_game_batch', id=7, data={'round': 2, 'bot_id': 'black', 'games': [
                {'game': {'id': 'r2-c26-m22-g1', 'opponent_bot_id': 'red'}, 'decisions': [{'id': 193}]},
                {'game': {'id': 'r2-c26-m22-g2', 'opponent_bot_id': 'red'}, 'decisions': [{'id': 39}]},
            ]}),
        ]
        events.append({**events[1], 'type': 'item.started'})
        events.append(events[1])
        (self.author / 'native.jsonl').write_text('\n'.join(map(json.dumps, events)) + '\n{incomplete', encoding='utf-8')

    def write(self, path, value):
        path.write_text(json.dumps(value), encoding='utf-8')

    def test_brief_reuses_exact_author_instructions_and_allowlisted_own_evidence(self):
        brief = league_coaching.author_audit_input(self.author, 'black', 3, ['red'])
        self.assertIn('Analiza cada cruce con evidencia.', brief['author_instructions'])
        self.assertIn('Haz un ensayo pareado y justifica cada propuesta.', brief['author_instructions'])
        self.assertEqual(brief['rationale'][-1], 'r2-c26-m19-g2 D232 pide removal más barato.')
        self.assertEqual(brief['deck_delta'], {'sideboard': {'in': {'Cut Down': 1}, 'out': {'Duress': 1}}})
        stats = brief['evidence_tool_use']
        self.assertEqual(stats['counts'], {'decision_matchup_stats': {'completed': 1, 'failed': 0},
                                           'read_game': {'completed': 1, 'failed': 1},
                                           'read_game_batch': {'completed': 1, 'failed': 0}})
        self.assertEqual(stats['games_read'], ['r2-c26-m19-g2', 'r2-c26-m22-g1', 'r2-c26-m22-g2'])
        self.assertIn({'tool': 'read_game', 'call_id': 'item_1', 'opponent_bot_id': 'red',
                       'game_id': 'r2-c26-m19-g2', 'decision_id': 232}, stats['examples'])
        self.assertEqual(brief['trial']['arms']['deck'][0]['comparison']['delta_win_rate'], 0.125)
        self.assertNotIn('fixture', json.dumps(brief))
        self.assertEqual(brief['registered_deck'], {'main': {'Swamp': 24}, 'sideboard': {'Duress': 2}})

    def test_coach_uses_frozen_deck_and_records_an_earlier_failed_attempt(self):
        failed = self.author.parent / 'attempt-01'
        failed.mkdir()
        (failed / 'prompt.md').write_text('Devuelve todo el ruleset.\n', encoding='utf-8')
        self.write(self.run / 'round-3.json', {
            'status': 'running', 'settings': {'decks': {'black': {'main': {'Swamp': 23, 'Castle Locthwain': 1},
                                                                 'sideboard': {'Duress': 2}}}},
            'rulesets': {'black': {'version': 'r3'}},
        })

        def session(directory, prompt, *, scope):
            self.assertIn('Castle Locthwain', prompt)
            self.assertIn('Devuelve todo el ruleset.', prompt)
            self.assertIn('proposal_available', prompt)
            directory.mkdir(parents=True)
            output = directory / 'reply.txt'
            self.write(output, audit())
            return output

        with patch.object(league_coaching.Tournament, 'read_round', return_value={
                'round': 2, 'status': 'closed', 'rulesets': {'black': {}, 'red': {}},
        }), patch.object(league_coaching, 'run_session', side_effect=session):
            league_coaching.coach_author(self.run, 'black', 3, author_attempt=2)

    def test_runs_with_own_previous_round_mcp_and_persists_only_validated_audit(self):
        def session(directory, prompt, *, scope):
            self.assertEqual((scope.run, scope.bot, scope.round_number, scope.reporter),
                             (self.run, 'black', 2, 'coach:black'))
            self.assertIn('report_tournament_feedback', prompt)
            self.assertIn('r2-c26-m19-g2 D232', prompt)
            self.assertNotIn('fixture', prompt)
            directory.mkdir(parents=True)
            output = directory / 'reply.txt'
            self.write(output, audit())
            return output

        with patch.object(league_coaching.Tournament, 'read_round', return_value={
                'round': 2, 'status': 'closed', 'rulesets': {'black': {}, 'red': {}},
        }) as archive, patch.object(league_coaching, 'run_session', side_effect=session):
            path = league_coaching.coach_author(self.run, 'black', 3, attempt=3, author_attempt=2)
        archive.assert_called_once_with(2)
        self.assertEqual(path, self.run / 'coaches/r3/black/attempt-03/audit.json')
        self.assertEqual(json.loads(path.read_text()), audit())
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_sol_ac_001_retry_keeps_unfinished_attempt_evidence(self):
        earlier = self.author.parent / 'attempt-01'
        earlier.mkdir()
        (earlier / 'prompt.md').write_text('Verifica el peor cruce.\n', encoding='utf-8')
        game = {'round': 2, 'bot_id': 'black', 'game': {'id': 'r2-c26-m19-g2', 'opponent_bot_id': 'red',
                                                         'game_number': 2, 'outcome': 'loss'}}
        feedback_id = 'feedback-' + 'a' * 32
        report = receipt('report_tournament_feedback', id=2, data={'feedback_id': feedback_id})
        pending = {'type': 'item.started', 'item': receipt('read_game', id=3)['item']}
        events = [receipt('read_game', data=game), report, report, pending,
                  receipt('read_game', id=4, data={**game, 'bot_id': 'other'})]
        (earlier / 'native.jsonl').write_text('\n'.join(map(json.dumps, events)), encoding='utf-8')
        patch_rule = {'id': 'hold-interaction', 'decision': 'priority', 'priority': 250,
                      'when': {'your_turn': False}, 'then': {'type': 'pass'}}
        proposal = json.loads((self.author / 'proposal.json').read_bytes())
        proposal['ruleset_changes'] = {'upsert_rules': [patch_rule]}
        self.write(self.author / 'proposal.json', proposal)

        def session(directory, prompt, *, scope):
            brief = json.loads(prompt.split('Briefing archivado como datos:\n', 1)[1])
            attempt, = brief['earlier_attempts']
            self.assertFalse(attempt['proposal_available'])
            trace = attempt['evidence_tool_use']
            self.assertFalse(trace['turn_completed'])
            self.assertEqual(trace['games_read_by_opponent'], {'red': 1})
            self.assertEqual(trace['games_read_by_stage'], {'red': {'postboard': {'loss': 1}}})
            self.assertEqual(trace['feedback_receipts'], [{'call_id': 'item_2', 'feedback_id': feedback_id}])
            self.assertEqual(trace['pending_calls'], [{'call_id': 'item_3', 'tool': 'read_game'}])
            self.assertNotIn('fixture', json.dumps(trace))
            self.assertEqual(brief['proposed_rules']['upsert_rules'], [patch_rule])
            self.assertEqual(brief['matchup_results']['red']['postboard'], {'loss': 1})
            directory.mkdir(parents=True)
            output = directory / 'reply.txt'
            self.write(output, audit())
            return output

        with patch.object(league_coaching.Tournament, 'read_round', return_value={
                'round': 2, 'status': 'closed', 'rulesets': {'black': {}, 'red': {}}, 'confrontations': [
                    {'bots': ['black', 'red'], 'matches': [{'status': 'complete', 'winner': 1, 'games': [
                        {'game_number': 2, 'winner': 1, 'status': 'complete'}]}]}],
        }), patch.object(league_coaching, 'run_session', side_effect=session):
            league_coaching.coach_author(self.run, 'black', 3, author_attempt=2)

    def test_rejects_wrong_identity_or_non_testable_recommendation(self):
        for change in (
            {'bot_id': 'red'},
            {'test_next': {**audit()['test_next'], 'opponent_bot_id': 'outsider'}},
            {'test_next': {**audit()['test_next'], 'swap': {'zone': 'sideboard',
                                                          'in': {'Cut Down': 2}, 'out': {'Duress': 1}}}},
            {'test_next': {**audit()['test_next'], 'hypothesis': ''}},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                league_coaching.parse_audit(json.dumps({**audit(), **change}), 'black', 3, ['red'])

    def test_can_recommend_retention_with_a_falsifiable_test(self):
        expected = audit()
        expected['test_next']['kind'] = 'retain'
        del expected['test_next']['swap']
        self.assertEqual(league_coaching.parse_audit(json.dumps(expected), 'black', 3, ['red']), expected)

    def test_existing_audit_reply_can_be_recovered_with_multiple_evidence_citations(self):
        directory = self.run / 'coaches/r3/black/attempt-01'
        directory.mkdir(parents=True)
        expected = audit()
        expected['test_next']['evidence'] = ['r2-c26-m19-g2 D232', 'r2-c26-m22-g1 D193']
        self.write(directory / 'reply.txt', expected)
        with patch.object(league_coaching.Tournament, 'read_round', return_value={
                'round': 2, 'status': 'closed', 'rulesets': {'black': {}, 'red': {}},
        }), patch.object(league_coaching, 'run_session') as launch:
            path = league_coaching.coach_author(self.run, 'black', 3, author_attempt=2)
            self.assertEqual(league_coaching.coach_author(self.run, 'black', 3, author_attempt=2), path)
        self.assertEqual(json.loads(path.read_bytes()), expected)
        launch.assert_not_called()
