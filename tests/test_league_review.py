from contextlib import redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest import TestCase
from unittest.mock import patch

from solving_mtg import league_review
from solving_mtg.league_review import decision_evidence, review_prompt
from solving_mtg.tournament import Tournament
from test_tournament import DECKS, game, ruleset


class LeagueReviewTest(TestCase):
    def test_evidence_omits_automatic_pass_but_keeps_a_pass_with_a_choice(self):
        records = [
            {'id': 41, 'chosen': {'type': 'pass'}, 'options': [{'type': 'pass'}]},
            {'id': 42, 'chosen': {'type': 'pass'}, 'options': [{'type': 'pass'}, {'card': 'Fatal Push'}]},
            {'id': 43, 'chosen': {'card': 'Swamp'}, 'options': [{'card': 'Swamp'}],
             'observation': {'own_hand': ['Fatal Push'], 'opponent_hand': ['Private rival card']}},
        ]
        evidence = decision_evidence(records)
        self.assertEqual([row['id'] for row in evidence], [42, 43])
        self.assertEqual(evidence[0]['alternatives'], ['Fatal Push'])
        self.assertNotIn('Private rival card', str(evidence))

    def test_review_assignment_does_not_claim_requiring_four_available_results(self):
        prompt = review_prompt('burn', 4)
        self.assertIn('burn', prompt)
        self.assertIn('round', prompt)
        self.assertIn('shortfall', prompt)
        self.assertIn('decision_id', prompt)

    def test_review_prompt_includes_sample_ids_for_mcp_without_archived_sampling_seed(self):
        packet = {'sample': {'matches': [{'match_id': 'r4-c2-m5', 'outcome': 'loss'}],
                             'sampling_seed': 90002154, 'shortfall': {'win': 2, 'loss': 1}},
                  'games': [{'game': {'id': 'r4-c2-m5-g1'}, 'hand': {'initial_7': ['Swamp']},
                             'sideboard': {}, 'decisions': [{'id': 6, 'actual': 'Fatal Push'}]}],
                  'ruleset': {'rules': []}, 'registered_deck': {'main': {'Swamp': 60}}}
        prompt = review_prompt('burn', 4, packet)
        self.assertIn('r4-c2-m5-g1', prompt)
        self.assertIn('Fatal Push', prompt)
        self.assertIn('compact_game_history', prompt)
        self.assertNotIn('90002154', prompt)

    def make_tournament(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        decks = {**DECKS, 'green': {'main': {'Forest': 60}}}
        tournament = Tournament.create(Path(folder.name), decks=decks, matches_per_round=5, practice_rounds=5, seed=21)
        for bot in decks:
            tournament.publish_ruleset(1, bot, ruleset(bot))
        # Each series ends 2–0. Burn has three wins and two losses against UW and wins every series against Green.
        winners = iter([0, 0, 0, 1, 1, *([0] * 10)])
        winner = None

        def play(request):
            nonlocal winner
            if not request['open_archetypes']:
                winner = next(winners)
            decisions = [
                {'id': 7, 'seat': 0, 'decision': 'yes_no', 'turn': 5, 'chosen': {'value': False, 'type': 'decline'},
                 'options': [{'value': True}, {'value': False}], 'observation': {
                     'source_card': 'Graveyard Trespasser', 'opponent_hand': ['PRIVATE_RIVAL_HAND'],
                     'choice_context': {'reason': 'ward', 'stage': 'offer', 'source_controller': 'opponent',
                                        'costs': [{'kind': 'discard', 'amount': 1}]},
                 }},
                {'id': 8, 'seat': 1, 'decision': 'target', 'chosen': {'card': 'RIVAL_ONLY_DECISION'}},
            ]
            return {**game(winner), 'decisions': decisions}

        tournament.run_round(1, play)
        return tournament

    def test_judge_samples_each_opponent_independently_and_prompts_exact_calls_for_every_game(self):
        tournament = self.make_tournament()
        archive = tournament.read_round(1)
        self.assertEqual(list(league_review.matchup_jobs(archive, ['burn'])), [('burn', 'uw'), ('burn', 'green')])
        self.assertEqual(list(league_review.matchup_jobs(archive, ['burn'], ['green'])), [('burn', 'green')])
        packet = league_review.matchup_packet(archive, 'burn', 'uw', 9)
        sample = packet['sample']
        self.assertEqual(sample['filters'], {'opponent_bot_id': 'uw'})
        self.assertEqual(sample['shortfall'], {'win': 0, 'loss': 0})
        self.assertEqual([match['outcome'] for match in sample['matches']], ['win', 'win', 'loss', 'loss'])
        self.assertEqual(len({match['match_id'] for match in sample['matches']}), 4)
        self.assertEqual(len(packet['games']), 8)
        for archived in packet['games']:
            self.assertEqual(archived['read_game'], {'game_id': archived['game']['id'], 'decision_id': 7, 'limit': 1})
        prompt = league_review.review_prompt('burn', 1, packet, opponent='uw')
        self.assertIn('Graveyard Trespasser', prompt)
        self.assertNotIn('PRIVATE_RIVAL_HAND', prompt)
        self.assertNotIn('RIVAL_ONLY_DECISION', prompt)
        self.assertIn('reviewed_games', prompt)
        self.assertIn('"decision_id":7', prompt)
        for archived in packet['games']:
            self.assertIn(archived['game']['id'], prompt)
        weak = league_review.matchup_packet(archive, 'burn', 'green', 9)['sample']
        self.assertEqual(weak['shortfall'], {'win': 0, 'loss': 2})
        self.assertEqual(len(weak['matches']), 2)
        self.assertTrue(set(row['match_id'] for row in weak['matches']).isdisjoint(row['match_id'] for row in sample['matches']))

    def test_sol_ac_ar_05_custom_sample_preserves_default_and_guides_batched_receipts(self):
        archive = self.make_tournament().read_round(1)
        default = league_review.matchup_packet(archive, 'burn', 'uw', 9)['sample']
        self.assertNotIn('per_outcome', default)
        explicit_default = league_review.matchup_packet(archive, 'burn', 'uw', 9, per_outcome=2)['sample']
        self.assertEqual(explicit_default, default)
        packet = league_review.matchup_packet(archive, 'burn', 'uw', 9, per_outcome=1)
        self.assertEqual(packet['sample']['per_outcome'], 1)
        self.assertEqual(packet['sample']['matches'], [default['matches'][0], default['matches'][2]])
        self.assertEqual(len(packet['games']), 4)
        thin_matchup = league_review.matchup_packet(archive, 'burn', 'green', 9, per_outcome=1)['sample']
        self.assertEqual(thin_matchup['shortfall'], {'win': 0, 'loss': 1})
        prompt = league_review.review_prompt('burn', 1, packet, opponent='uw')
        self.assertIn('1 BO3 por resultado', prompt)
        self.assertIn('read_game_batch', prompt)
        self.assertIn('next_cursor', prompt)
        self.assertIn('Usa compare_lines solo', prompt)
        with self.assertRaisesRegex(ValueError, 'per_outcome'):
            league_review.matchup_packet(archive, 'burn', 'uw', 9, per_outcome=0)

    def test_matchup_retries_a_failed_session_and_skips_completed_artifact_on_resume(self):
        tournament = self.make_tournament()
        archive = tournament.read_round(1)
        root = (tournament.path / 'judges/r1/burn/matchups/green/attempt-01').resolve()
        sessions = []

        def session(directory, prompt, *, attachments, scope):
            self.assertEqual(scope.bot, 'burn')
            self.assertEqual(scope.opponent_bot_id, 'green')
            self.assertEqual(scope.round_number, 1)
            directory.mkdir(parents=True)
            sessions.append(directory)
            dossier = json.loads(attachments['evidence.json'])
            reply = directory / 'reply.txt'
            receipts = [{'type': 'item.completed', 'item': {'type': 'mcp_tool_call', 'server': 'league_evidence',
                         'tool': 'read_game', 'status': 'completed', 'arguments': item['read_game'],
                         'result': {'structured_content': {'game': {'id': item['game']['id']}}}}}
                        for item in dossier['games']]
            (directory / 'native.jsonl').write_text('\n'.join(json.dumps(receipt) for receipt in receipts) + '\n')
            reply.write_text(json.dumps({
                'schema_version': 2, 'bot_id': 'burn', 'round': 1, 'opponent_id': 'green',
                'reviewed_matches': [match['match_id'] for match in dossier['sample']['matches']],
                'reviewed_games': [] if len(sessions) == 1 else [item['game']['id'] for item in dossier['games']],
                'findings': [], 'proposals': [], 'tool_feedback': [], 'signal_reviews': [],
            }))
            return reply

        with patch.object(league_review, 'run_session', side_effect=session) as launch:
            with self.assertRaisesRegex(ValueError, 'complete sample'):
                league_review.judge_matchup(tournament.path, archive, 'burn', 'green', 1, 1, 9)
            self.assertTrue((root / 'assignment.json').is_file())
            self.assertFalse((root / 'review.json').exists())
            result = league_review.judge_matchup(tournament.path, archive, 'burn', 'green', 1, 1, 9)
            self.assertEqual(result['sample_shortfall'], {'win': 0, 'loss': 2})
            self.assertEqual(result['reviewed_games'], 4)
            resumed = league_review.judge_matchup(tournament.path, archive, 'burn', 'green', 1, 1, 9)
            self.assertEqual(resumed['status'], 'reused')
            self.assertEqual(launch.call_count, 2)
            self.assertEqual(sessions, [root / 'session-01', root / 'session-02'])
            # Reproduce an interruption after the model saved a valid reply but before publishing the report.
            (root / 'review.json').unlink()
            recovered = league_review.judge_matchup(tournament.path, archive, 'burn', 'green', 1, 1, 9)
            self.assertEqual(recovered['status'], 'recovered')
            self.assertEqual(launch.call_count, 2)
            with self.assertRaisesRegex(ValueError, 'new attempt'):
                league_review.judge_matchup(tournament.path, archive, 'burn', 'green', 1, 1, 99)
        self.assertEqual(json.loads((root / 'review.json').read_text())['opponent_id'], 'green')

    def test_sample_receipts_require_completed_reads_for_each_claimed_game(self):
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as directory:
            session = Path(directory)
            completed = {'type': 'item.completed', 'item': {'type': 'mcp_tool_call', 'server': 'league_evidence',
                'tool': 'read_game', 'status': 'completed', 'arguments': {'game_id': 'one'},
                'result': {'structured_content': {'game': {'id': 'one'}}}}}
            failed = {**completed, 'item': {**completed['item'], 'arguments': {'game_id': 'two'}, 'error': 'outside scope'}}
            (session / 'native.jsonl').write_text('\n'.join(map(json.dumps, (completed, failed))) + '\n')
            league_review._require_read_receipts(session, ['one'])
            with self.assertRaisesRegex(ValueError, 'unverified read'):
                league_review._require_read_receipts(session, ['one', 'two'])

    def test_judge_counts_supplemental_batch_reads_separately_from_assigned_sample(self):
        from tempfile import TemporaryDirectory
        sample = {'matches': [{'match_id': 'm1', 'games': [{'id': 'g1'}]}]}
        report = {'bot_id': 'burn', 'round': 1, 'opponent_id': 'uw', 'reviewed_matches': ['m1'],
                  'reviewed_games': ['g1', 'g2'], 'findings': [], 'proposals': []}
        normalized = league_review.parse_review(json.dumps(report), 'burn', 1, sample, opponent='uw')
        self.assertEqual(normalized['reviewed_games'], ['g1'])
        self.assertEqual(normalized['supplemental_games'], ['g2'])
        with TemporaryDirectory() as directory:
            session = Path(directory)
            completed = {'type': 'item.completed', 'item': {'type': 'mcp_tool_call', 'server': 'league_evidence',
                'tool': 'read_game_batch', 'status': 'completed',
                'arguments': {'games': [{'game_id': 'g1'}, {'game_id': 'g2'}, {'game_id': 'g3'}]},
                'result': {'structured_content': {'games': [{'game': {'id': 'g1'}}, {'game': {'id': 'g2'}}]}}}}
            (session / 'native.jsonl').write_text(json.dumps(completed) + '\n')
            league_review._require_read_receipts(session, ['g1', 'g2'])
            with self.assertRaisesRegex(ValueError, 'unverified read'):
                league_review._require_read_receipts(session, ['g1', 'g2', 'g3'])
            normalized['supplemental_games'].append('g3')
            league_review._verify_review_reads(session, normalized)
            self.assertEqual(normalized['supplemental_games'], ['g2'])
            self.assertEqual(normalized['unverified_supplemental_games'], ['g3'])

    def test_SOL_AC_AR_04_a_finding_requires_receipts_for_both_action_and_effect(self):
        sample = {'matches': [{'match_id': 'm1', 'games': [{'id': 'g1'}]}]}
        payload = {
            'schema_version': 2, 'bot_id': 'burn', 'round': 1, 'opponent_id': 'uw',
            'reviewed_matches': ['m1'], 'reviewed_games': ['g1'], 'supplemental_games': ['g2'],
            'findings': [{'match_id': 'm2', 'game_id': 'g2', 'decision_id': 8, 'episode_decision_ids': [6, 8, 9],
                          'layer': 'ruleset', 'severity': 'blunder', 'observed': 'Pays one life and loses.',
                          'alternative': 'Pass was offered.', 'reason': 'The spell cannot be paid safely.'}],
            'proposals': [], 'signal_reviews': [],
            'tool_feedback': [{'needed': 'Find payments', 'blocked_question': 'Which attempts survived?'}],
        }
        report = league_review.parse_review(json.dumps(payload), 'burn', 1, sample, opponent='uw')
        self.assertTrue(report['findings'][0]['finding_id'].startswith('finding-'))
        self.assertEqual(report['tool_feedback'], payload['tool_feedback'])
        with TemporaryDirectory() as directory:
            logfile = Path(directory) / 'native.jsonl'

            def receipt(game, match, decisions):
                return {'type': 'item.completed', 'item': {'type': 'mcp_tool_call', 'server': 'league_evidence',
                        'tool': 'read_game', 'status': 'completed',
                        'result': {'structured_content': {'game': {'id': game, 'match_id': match},
                                                          'decisions': [{'id': d} for d in decisions]}}}}

            evidence = [receipt('g1', 'm1', [1]), receipt('g2', 'm2', [6, 8])]
            logfile.write_text('\n'.join(map(json.dumps, evidence)))
            with self.assertRaisesRegex(ValueError, 'unverified episode'):
                league_review._verify_review_reads(Path(directory), report)
            logfile.write_text('\n'.join(map(json.dumps, [*evidence, receipt('g2', 'm2', [9])])))
            league_review._verify_review_reads(Path(directory), report)
            self.assertEqual(report['supplemental_games'], ['g2'])
        payload['findings'][0]['severity'] = 'reasonable'
        with self.assertRaisesRegex(ValueError, 'confirmed harmful'):
            league_review.parse_review(json.dumps(payload), 'burn', 1, sample, opponent='uw')

    def test_sol_ac_ar_04_confirmed_payment_can_anchor_on_an_intermediate_mode(self):
        sample = {'matches': []}
        signal = {'signal_id': 'signal-payment', 'witness': {
            'game_id': 'g1', 'match_id': 'm1', 'decision_id': 14, 'episode_decision_ids': [11, 12, 14]}}
        finding = {'game_id': 'g1', 'match_id': 'm1', 'decision_id': 13,
                   'episode_decision_ids': [11, 12, 13, 14], 'severity': 'mistake', 'layer': 'fallback',
                   'observed': 'A colored mode leaves the other color unpaid.',
                   'alternative': 'Select the other color.', 'reason': 'Both modes were offered.'}
        review = {'schema_version': 2, 'bot_id': 'burn', 'round': 1, 'opponent_id': 'uw',
                  'reviewed_matches': [], 'reviewed_games': [], 'supplemental_games': ['g1'],
                  'proposals': [], 'tool_feedback': [], 'findings': [finding],
                  'signal_reviews': [{'signal_id': 'signal-payment', 'verdict': 'finding',
                                      'reason': 'The recorded payment canceled.'}]}
        parsed = league_review.parse_review(json.dumps(review), 'burn', 1, sample,
                                          opponent='uw', signals=[signal], require_lifecycle=True)
        self.assertEqual(parsed['findings'][0]['decision_id'], 13)
        finding['episode_decision_ids'] = [11, 12, 13]
        with self.assertRaisesRegex(ValueError, 'without a finding in that episode'):
            league_review.parse_review(json.dumps(review), 'burn', 1, sample,
                                       opponent='uw', signals=[signal], require_lifecycle=True)

    def test_SOL_AC_AR_04_tracks_assigned_signals_and_collects_current_tool_feedback(self):
        sample = {'matches': []}
        signal = {'signal_id': 'f-payment', 'witness': {
            'game_id': 'g1', 'match_id': 'm1', 'decision_id': 17, 'episode_decision_ids': [16, 17, 18]}}
        report = {
            'schema_version': 2, 'bot_id': 'burn', 'round': 1, 'opponent_id': 'uw',
            'reviewed_matches': [], 'reviewed_games': [], 'findings': [], 'proposals': [],
            'signal_reviews': [], 'tool_feedback': [],
        }
        with self.assertRaisesRegex(ValueError, 'assigned signals'):
            league_review.parse_review(json.dumps(report), 'burn', 1, sample, opponent='uw', signals=[signal])
        report['signal_reviews'] = [{'signal_id': 'f-payment', 'verdict': 'valid_action',
                                     'reason': 'Activation granted a useful type.'}]
        parsed = league_review.parse_review(json.dumps(report), 'burn', 1, sample, opponent='uw', signals=[signal])
        with TemporaryDirectory() as directory:
            run = Path(directory)
            with self.assertRaisesRegex(ValueError, 'assigned signal'):
                league_review._verify_review_reads(run, parsed)
            for attempt, needed in ((1, 'previous tool'), (2, 'latest tool')):
                path = run / f'judges/r1/burn/matchups/uw/attempt-{attempt:02}/review.json'
                path.parent.mkdir(parents=True)
                evidence = [{'needed': needed, 'blocked_question': 'Which activation resolved?'}]
                path.write_text(json.dumps({**parsed, 'status': 'complete', 'tool_feedback': evidence}))
            evidence = league_review.collect_tool_feedback(run)
            self.assertEqual(evidence['reports_with_tool_feedback_field'], 1)
            self.assertEqual(evidence['tool_feedback'][0]['needed'], 'latest tool')
            self.assertEqual(evidence['tool_feedback'][0]['reports'], [
                {'round': 1, 'bot_id': 'burn', 'opponent_bot_id': 'uw'}])

    def test_matchup_cli_keeps_running_independent_jobs_after_one_fails(self):
        tournament = self.make_tournament()
        barrier = Barrier(2, timeout=3)

        def judge(run, archive, bot, opponent, number, attempt, seed, *, per_outcome):
            self.assertEqual((run, bot, number, attempt, seed), (tournament.path, 'burn', 1, 2, 9))
            self.assertEqual(per_outcome, 1)
            self.assertEqual(archive['round'], 1)
            barrier.wait()
            if opponent == 'uw':
                raise RuntimeError('this review needs a retry')
            return {'bot': bot, 'opponent': opponent, 'status': 'complete'}

        command = ['league_review', '--run', str(tournament.path), '--round', '1', '--workers', '2',
                   '--attempt', '2', '--seed', '9', '--bot', 'burn', '--by-matchup', '--per-outcome', '1']
        stdout = io.StringIO()
        with patch('sys.argv', command), patch.object(league_review, 'judge_matchup', side_effect=judge), redirect_stdout(stdout):
            self.assertEqual(league_review.main(), 1)
        rows = {row['opponent']: row for row in map(json.loads, stdout.getvalue().splitlines())}
        self.assertEqual(rows['green'], {'bot': 'burn', 'opponent': 'green', 'status': 'complete'})
        self.assertEqual(rows['uw'], {'bot': 'burn', 'opponent': 'uw', 'error': 'RuntimeError'})
