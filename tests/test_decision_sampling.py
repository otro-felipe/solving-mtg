import json
import unittest
from contextlib import nullcontext

from solving_mtg import decision_analytics
from solving_mtg.mcp import Server
from test_decision_analytics import LAND, PASS, PUSH, game, prompt


def sample_archive():
    def played(match_id, number, winner, *decisions):
        return {**game(f'{match_id}-g{number}', winner, list(decisions)), 'game_number': number}

    def match(match_id, winner, *games):
        return {'id': match_id, 'winner': winner, 'status': 'complete', 'games': list(games)}

    def removal(number, *, seat=0, choice=PUSH):
        return prompt(number, [choice, PASS], choice, seat=seat, rule='use-push')

    return {
        'round': 2, 'status': 'closed',
        'rulesets': {
            'black': {'archetype': 'mono-black', 'version': 3},
            'red': {'archetype': 'mono-red', 'version': 4},
            'another-red': {'archetype': 'mono-red', 'version': 1},
        },
        'confrontations': [
            {'bots': ['black', 'red'], 'matches': [
                match('m-loss', 1,
                      played('m-loss', 1, 0, removal(9), removal(4)),
                      played('m-loss', 2, 1, removal(6, seat=1)),
                      played('m-loss', 3, 1, removal(1, choice=LAND))),
                match('m-win', 0,
                      played('m-win', 1, 1, removal(31)),
                      played('m-win', 2, 0, removal(47)),
                      played('m-win', 3, 0)),
                match('m-clean-loss', 1,
                      played('m-clean-loss', 1, 1, removal(12)),
                      played('m-clean-loss', 2, 1, removal(26))),
                match('m-rival-only', 1,
                      played('m-rival-only', 1, 1, removal(13, seat=1)),
                      played('m-rival-only', 2, 1)),
            ]},
            {'bots': ['another-red', 'black'], 'matches': [
                match('m-other', 0,
                      played('m-other', 1, 0, removal(51, seat=1)),
                      played('m-other', 2, 0, removal(70, seat=0))),
            ]},
        ],
    }


class DecisionSamplingTest(unittest.TestCase):
    def setUp(self):
        self.archive = sample_archive()
        self.filters = {'opponent_bot_id': 'red'}
        report = decision_analytics.decision_matchup_stats(self.archive, bot_id='black', filters=self.filters,
                                                           chosen_card='Fatal Push', example_limit=0)
        self.row_id = report['rows'][0].get('decision_row_id')

    def sample(self, **changes):
        arguments = {'bot_id': 'black', 'unit': 'match', 'outcome': 'loss', 'seed': 103,
                     'decision_row_id': self.row_id, 'count': 3, 'filters': self.filters, **changes}
        return decision_analytics.sample_decision_evidence(self.archive, **arguments)

    def test_match_outcomes_are_bo3_and_only_exact_own_choices_anchor_a_game(self):
        report = self.sample()
        self.assertEqual(report['total_eligible'], 2)
        matches = {item['match_id']: item for item in report['samples']}
        self.assertEqual(set(matches), {'m-loss', 'm-clean-loss'})
        self.assertEqual(matches['m-loss']['outcome'], 'loss')
        self.assertEqual([(g['game_id'], g['outcome'], (g['anchor'] or {}).get('decision_id'))
                          for g in matches['m-loss']['games']], [
            ('m-loss-g1', 'win', 4), ('m-loss-g2', 'loss', None), ('m-loss-g3', 'loss', None),
        ])
        self.assertEqual([g['anchor']['decision_id'] for g in matches['m-clean-loss']['games']], [12, 26])
        self.assertNotIn('private fixture hand', json.dumps(report))
        self.assertNotIn('428163', json.dumps(report))

    def test_game_outcome_is_independent_of_match_outcome(self):
        report = self.sample(unit='game')
        self.assertEqual(report['total_eligible'], 3)
        games = {item['game_id']: item for item in report['samples']}
        self.assertEqual(set(games), {'m-win-g1', 'm-clean-loss-g1', 'm-clean-loss-g2'})
        self.assertEqual(games['m-win-g1']['match_outcome'], 'win')
        self.assertEqual(games['m-win-g1']['anchor']['decision_id'], 31)
        narrowed = self.sample(filters={**self.filters, 'outcome': 'win'})
        self.assertEqual([item['match_id'] for item in narrowed['samples']], ['m-loss'])

    def test_row_id_stays_stable_across_report_shapes_and_seed_is_reproducible(self):
        report = decision_analytics.decision_matchup_stats(self.archive, bot_id='black', sort='activations')
        recovered = next(row for row in report['rows'] if row['opponent_bot_id'] == 'red'
                         and row['chosen']['card'] == 'Fatal Push')
        self.assertTrue(self.row_id)
        self.assertEqual(self.row_id, recovered['decision_row_id'])
        expected = self.sample(count=1)
        self.archive['confrontations'][0]['matches'].reverse()
        for match in self.archive['confrontations'][0]['matches']:
            match['games'].reverse()
        self.assertEqual(self.sample(count=1), expected)
        self.assertEqual(self.sample(count=1, outcome='draw')['samples'], [])
        self.assertEqual(self.sample(filters={'opponent_bot_id': 'another-red'})['samples'], [])

    def test_prompt_filters_preserve_the_cohort_when_sampling_a_filtered_report(self):
        match = self.archive['confrontations'][0]['matches'][2]
        match['games'][0]['decisions'][0]['observation']['choice_context'] = {
            'reason': 'ward', 'costs': [{'kind': 'mana'}],
        }
        report = decision_analytics.decision_matchup_stats(self.archive, bot_id='black', filters=self.filters,
                                                           choice_reason='ward', cost_kind='mana')
        self.assertEqual(report['rows'][0]['decision_row_id'], self.row_id)
        sample = self.sample(unit='game', choice_reason='ward', cost_kind='mana')
        self.assertEqual([item['game_id'] for item in sample['samples']], ['m-clean-loss-g1'])
        self.assertEqual(self.sample(choice_reason='spell_cost')['samples'], [])

    def test_rule_id_samples_each_chosen_rule_once_per_game_and_supports_other_seat(self):
        report = self.sample(decision_row_id=None, rule_id='use-push', filters={'opponent_archetype': 'mono-red'})
        matches = {item['match_id']: item for item in report['samples']}
        self.assertEqual(set(matches), {'m-loss', 'm-clean-loss', 'm-other'})
        self.assertEqual(matches['m-loss']['games'][2]['anchor']['decision_id'], 1)
        self.assertEqual(matches['m-other']['games'][0]['anchor']['decision_id'], 51)
        self.assertIsNone(matches['m-other']['games'][1]['anchor'])

    def test_sampling_requires_one_selector_real_outcome_and_small_count(self):
        for changes in ({'rule_id': 'use-push'}, {'decision_row_id': None}, {'seed': True}, {'count': 4},
                        {'unit': 'round'}, {'outcome': 'incomplete'}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.sample(**changes)

    def test_protocol_exposes_seeded_sampling_from_an_archive(self):
        archive = self.archive

        class ArchiveTournament:
            def read_round(self, round_number):
                if round_number != archive['round']:
                    raise ValueError('Unexpected round')
                return archive

        server = Server(ArchiveTournament(), nullcontext)
        server.dispatch({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize'})
        response = server.dispatch({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call', 'params': {
            'name': 'sample_decision_evidence', 'arguments': {
                'round_number': 2, 'bot_id': 'black', 'unit': 'game', 'outcome': 'loss',
                'rule_id': 'use-push', 'seed': 25, 'count': 1, 'filters': self.filters,
            },
        }})['result']
        self.assertNotIn('isError', response, response)
        payload = response['structuredContent']
        self.assertEqual((payload['round'], payload['sampling_seed'], payload['total_eligible']), (2, 25, 4))
        self.assertEqual(len(payload['samples']), 1)
