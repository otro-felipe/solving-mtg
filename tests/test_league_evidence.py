from copy import deepcopy
import json
import unittest

from solving_mtg.analytics import read_game
from solving_mtg.league_evidence import card_winrate, compact_game_history, sample_judge_matches
from solving_mtg.mcp import Server
from test_analytics import round_fixture


def games(archive):
    return [game for cross in archive['confrontations'] for match in cross['matches'] for game in match['games']]


class LeagueEvidenceTest(unittest.TestCase):
    def setUp(self):
        self.archive = round_fixture()

    def test_payment_evidence_preserves_known_types_and_an_explicitly_unusable_source(self):
        record = games(self.archive)[0]['decisions'][1]
        record.update(decision='mana', options=[
            {'id': 'option-1', 'type': 'card', 'card': 'Mox Amber', 'spendable_mana': ['B']},
            {'id': 'option-2', 'type': 'card', 'card': 'Qarsi Deceiver', 'spendable_mana': []},
            {'id': 'option-3', 'type': 'decline'},
        ])
        record['chosen'] = record['options'][0]
        full, = read_game(self.archive, bot_id='burn', game_id='g1', decision_id=2)['decisions']
        compact = compact_game_history(self.archive, bot_id='burn', game_id='g1', mode='focused')
        projected = next(row for row in compact['decisions'] if row['id'] == 2)
        for result in (full, projected):
            self.assertEqual(result['chosen']['spendable_mana'], ['B'])
            self.assertEqual(result['options'][1]['spendable_mana'], [])
            self.assertNotIn('spendable_mana', result['options'][2])

    def test_scoped_history_retains_distinct_plays_for_a_channel_land(self):
        record = games(self.archive)[0]['decisions'][1]
        land = 'Boseiju, Who Endures'
        options = [
            {'id': 'option-1', 'type': 'card', 'card': land},
            {'id': 'option-2', 'type': 'pass'},
            {'id': 'option-3', 'type': 'card', 'card': land, 'action_kind': 'play_land'},
            {'id': 'option-4', 'type': 'ability', 'card': land, 'action_kind': 'channel'},
        ]
        record.update(decision='priority', options=options, chosen=options[-1])
        evidence, = read_game(self.archive, bot_id='burn', game_id='g1', decision_id=2)['decisions']
        self.assertEqual(evidence['options'], options)
        self.assertEqual(evidence['chosen'], options[-1])

    def test_scoped_game_evidence_keeps_combat_damage_in_recipient_order(self):
        record = games(self.archive)[0]['decisions'][1]
        source = {'permanent_id': 5, 'card': 'Llanowar Elves', 'controller': 'self'}
        recipients = [
            {'permanent': {'permanent_id': 19, 'card': 'Cat Token', 'controller': 'opponent'}, 'amount': 0},
            {'permanent': {'permanent_id': 8, 'card': 'Zombie Token', 'controller': 'opponent'}, 'amount': 3},
        ]
        option = {
            'id': 'option-1', 'type': 'text', 'value': '0 3',
            'combat_damage': {
                'source': {**source, 'private_note': 'HIDDEN_SOURCE'},
                'recipients': [
                    {'permanent': {**row['permanent'], 'private_note': 'HIDDEN_RECIPIENT'},
                     'amount': row['amount'], 'private_note': 'HIDDEN_ASSIGNMENT'}
                    for row in recipients
                ] + [{'permanent': recipients[0]['permanent'], 'amount': bad_amount}
                     for bad_amount in (-1, 1.5, True, '2')],
                'private_note': 'HIDDEN_DAMAGE',
            },
        }
        old_option = {'id': 'option-2', 'type': 'text', 'value': '3 0'}
        record.update(decision='multi_amount', options=[option, old_option], chosen=option)

        entry, = read_game(self.archive, bot_id='burn', game_id='g1', decision_id=2)['decisions']

        expected = {'source': source, 'recipients': recipients}
        self.assertEqual(entry['options'][0]['combat_damage'], expected)
        self.assertEqual(entry['chosen']['combat_damage'], expected)
        self.assertEqual(entry['chosen']['value'], '0 3')
        self.assertEqual(entry['options'][1], old_option)
        self.assertNotIn('HIDDEN_', json.dumps(entry))

    def test_scoped_game_evidence_keeps_combat_destinations_loyalty_and_public_stack_targets(self):
        record = games(self.archive)[0]['decisions'][1]
        target = {'type': 'card', 'card': 'Liliana of the Veil', 'controller': 'opponent', 'zone': 'battlefield'}
        attacker = {'card': 'Tinybones, the Pickpocket', 'controller': 'self', 'zone': 'battlefield', 'permanent_id': 5,
                    'combat': {'attacking': True, 'minimum_blockers': 2, 'defender': {'type': 'permanent', 'player': 'opponent',
                               'permanent': {**target, 'loyalty': 3, 'permanent_id': 7, 'secret': 'HIDDEN_DEFENDER'}},
                               'secret': 'HIDDEN_COMBAT'}}
        walker = {'card': 'Liliana of the Veil', 'zone': 'battlefield', 'controller': 'opponent', 'loyalty': 3}
        record['observation'].update(announcing_x=True, battlefield=[attacker, walker], stack=[{
            'card': 'Fatal Push', 'controller': 'self', 'zone': 'stack', 'kind': 'spell',
            'targets': [target, {'type': 'card', 'card': 'HIDDEN_LIBRARY', 'zone': 'library', 'controller': 'opponent'}],
        }])
        record['options'] = [{'id': '1', 'type': 'card', 'battlefield': attacker},
                             {'id': '2', 'type': 'card', 'card': 'Swamp', 'ability_text': '{T}: Add {B}.'},
                             {'id': '3', 'type': 'number', 'value': 2, 'mana_affordable': True,
                              'mana_affordable_without_reduction': False}]
        entry, = read_game(self.archive, bot_id='burn', game_id='g1', decision_id=2)['decisions']
        self.assertEqual(entry['observation']['battlefield'][1]['loyalty'], 3)
        self.assertEqual(entry['observation']['stack'][0]['targets'], [target])
        offered = entry['options'][0]['battlefield']
        self.assertEqual(offered['permanent_id'], 5)
        self.assertEqual(offered['combat']['minimum_blockers'], 2)
        self.assertEqual(offered['combat']['defender']['permanent']['loyalty'], 3)
        self.assertEqual(entry['options'][1]['ability_text'], '{T}: Add {B}.')
        self.assertIs(entry['observation']['announcing_x'], True)
        self.assertIs(entry['options'][2]['mana_affordable'], True)
        self.assertIs(entry['options'][2]['mana_affordable_without_reduction'], False)
        self.assertNotIn('HIDDEN_', json.dumps(entry))
        with self.assertRaisesRegex(ValueError, 'seat'):
            read_game(self.archive, bot_id='uw', game_id='g1', decision_id=2)

    def test_opening_cohorts_count_missing_evidence_draws_and_technical_failures_separately(self):
        report = card_winrate(self.archive, bot_id='burn', card='Lightning Strike', exposure='initial_7', example_limit=1)
        self.assertEqual(report['association'], 'descriptive')
        self.assertEqual(report['unit'], 'game')
        row, = report['rows']
        self.assertEqual((row['opponent_bot_id'], row['opponent_archetype']), ('uw', 'uw-control'))
        self.assertEqual((row['with']['wins'], row['with']['losses'], row['with']['win_rate']), (1, 1, 0.5))
        self.assertEqual((row['without']['games'], row['without']['draws'], row['without']['losses']), (2, 1, 1))
        self.assertEqual((row['unknown']['games'], row['unknown']['wins'], row['unknown']['incomplete']), (1, 1, 1))
        self.assertEqual([len(row[key]['examples']) for key in ('with', 'without', 'unknown')], [1, 1, 1])
        self.assertNotIn('Other seat', json.dumps(report))

    def test_game_deck_cohort_reflects_actual_postboard_main(self):
        row, = card_winrate(self.archive, bot_id='burn', card='Pyroclasm', exposure='in_main')['rows']
        self.assertEqual((row['with']['games'], row['with']['wins'], row['with']['draws']), (3, 1, 1))
        self.assertEqual((row['without']['games'], row['without']['incomplete']), (2, 1))
        postboard = card_winrate(self.archive, bot_id='burn', card='Pyroclasm', exposure='in_main',
                                filters={'opponent_bot_id': 'uw', 'sideboarded': True})
        self.assertEqual(postboard['rows'][0]['without']['games'], 0)

    def test_hand_and_stack_cohorts_use_only_meaningful_observations_from_the_requested_seat(self):
        game, *rest = games(self.archive)
        game['decisions'][1]['observation']['stack'] = [
            {'card': 'Spell from us', 'kind': 'spell', 'controller': 'self'},
            {'card': 'Ability from us', 'kind': 'ability', 'controller': 'self'},
            {'card': 'Spell from them', 'kind': 'spell', 'controller': 'opponent'},
        ]
        game['decisions'][0]['observation']['stack'] = [{'card': 'Other seat leak', 'kind': 'spell', 'controller': 'self'}]
        self.assertEqual([row['card'] for row in card_winrate(self.archive, bot_id='burn',
                        exposure='observed_on_stack')['rows'] if row['with']['games']], ['Spell from us'])
        row, = card_winrate(self.archive, bot_id='burn', exposure='observed_on_stack', card='Spell from us')['rows']
        self.assertEqual((row['with']['games'], row['without']['games'], row['unknown']['games']), (1, 0, 4))
        for observed in [game, *rest]:
            observed['decisions'].append({'id': 50, 'seat': 0, 'decision': 'mulligan',
                                         'observation': {'own_hand': ['Rejected mulligan card']}})
        report = card_winrate(self.archive, bot_id='burn', exposure='observed_in_hand', card='Rejected mulligan card')
        self.assertEqual(report['rows'][0]['without']['games'], 5)

    def test_card_pages_are_filtered_by_matchup_and_bound_to_scope(self):
        self.archive['rulesets']['second'] = {'version': 2, 'archetype': 'aggro'}
        second = deepcopy(self.archive['confrontations'][0])
        second['bots'][1] = 'second'
        self.archive['confrontations'].append(second)
        whole = card_winrate(self.archive, bot_id='burn', exposure='in_main')
        self.assertEqual({row['opponent_bot_id'] for row in whole['rows']}, {'uw', 'second'})
        params = {'bot_id': 'burn', 'exposure': 'in_main', 'filters': {'opponent_bot_id': 'second'}}
        first = card_winrate(self.archive, **params, limit=1)
        second_page = card_winrate(self.archive, **params, cursor=first['next_cursor'])
        unpaged = card_winrate(self.archive, **params)
        self.assertEqual(first['rows'] + second_page['rows'], unpaged['rows'])
        with self.assertRaisesRegex(ValueError, 'cursor'):
            card_winrate(self.archive, **params, card='Shock', cursor=first['next_cursor'])
        overall, = card_winrate(self.archive, bot_id='burn', card='Shock', exposure='in_main', by_matchup=False)['rows']
        self.assertNotIn('opponent_bot_id', overall)
        self.assertEqual(overall['with']['games'], 4)

    def test_compact_pages_are_self_contained_and_do_not_expose_opponents_private_choices(self):
        game = games(self.archive)[0]
        game['decisions'][1]['options'] += [{'id': 's2', 'type': 'card', 'card': 'Shock'}]
        game['decisions'][2]['observation']['seen_opponent'] = ['Island']
        first = compact_game_history(self.archive, bot_id='burn', game_id='g1', limit=1, option_limit=1)
        second = compact_game_history(self.archive, bot_id='burn', game_id='g1', cursor=first['next_cursor'], option_limit=1)
        complete = compact_game_history(self.archive, bot_id='burn', game_id='g1', option_limit=1)
        self.assertEqual(first['format'], 'seat_trace_delta_v1')
        self.assertEqual(first['initial_state']['own_hand'], ['Shock'])
        self.assertEqual(second['initial_state']['own_hand'], ['Lightning Strike'])
        self.assertEqual(complete['decisions'][1]['state_changes'], {'own_hand': ['Lightning Strike']})
        self.assertEqual(complete['decisions'][0]['option_count'], 2)
        self.assertEqual(len(complete['decisions'][0]['options']), 1)
        self.assertEqual([row['id'] for row in complete['decisions']], [2, 3])
        self.assertEqual(first['decisions'][0]['rule_id'], 'hold-burn')
        self.assertNotIn('Other seat', json.dumps(complete))
        self.assertNotIn('8675309', json.dumps(complete))
        with self.assertRaisesRegex(ValueError, 'cursor'):
            compact_game_history(self.archive, bot_id='uw', game_id='g1', cursor=first['next_cursor'])

    def test_cost_choices_keep_the_reason_and_legal_cards_in_both_agent_views(self):
        game = games(self.archive)[0]
        discard = {'kind': 'discard', 'amount': 1}
        context = {'reason': 'ward', 'stage': 'select_cards', 'source_controller': 'opponent', 'costs': [discard]}
        trespasser = {'card': 'Graveyard Trespasser', 'controller': 'opponent', 'token': False,
                      'ward': True, 'ward_costs': [discard]}
        duplicate = {'id': 'd2', 'card': 'Takenuma, Abandoned Mire', 'choice_cost': discard,
                     'card_types': ['land'], 'legendary': True, 'same_name_on_battlefield': 1,
                     'same_name_on_battlefield_targeted_by_opponent': True}
        decision = game['decisions'][1]
        decision.update(decision='cards', options=[{'id': 'd1', 'card': 'Shock', 'choice_cost': discard}, duplicate],
                        observation={'choice_context': {**context, 'private': 'Other seat leak'},
                                     'source_card': 'Graveyard Trespasser', 'battlefield': [trespasser]})
        full, = read_game(self.archive, bot_id='burn', game_id='g1', decision_id=2)['decisions']
        compact = compact_game_history(self.archive, bot_id='burn', game_id='g1', limit=1)
        for observation in (full['observation'], compact['initial_state']):
            self.assertEqual(observation['choice_context'], context)
            self.assertEqual(observation['battlefield'], [trespasser])
        self.assertEqual(full['options'][0]['choice_cost'], discard)
        self.assertEqual(compact['decisions'][0]['options'][0]['choice_cost'], discard)
        self.assertEqual(full['options'][1], duplicate)
        self.assertEqual(compact['decisions'][0]['options'][1], duplicate)
        self.assertNotIn('Other seat leak', json.dumps(full))

    def test_optional_exile_choice_reports_excess_cards_and_offered_names(self):
        game = games(self.archive)[0]
        decision = game['decisions'][1]
        reduction = {'announced_x': 2, 'generic_before': 2, 'per_card': 2, 'max_useful_exiles': 1,
                     'generic_saved': 2, 'redundant_cards': 1}
        cost = {'kind': 'exile', 'amount': 2, 'reduction': {**reduction, 'private': 'hidden'}}
        decision.update(options=[{'id': 'two', 'type': 'amount', 'value': 2, 'choice_cost': cost}],
                        observation={'source_card': 'March of Otherworldly Light', 'choice_context': {
                            'reason': 'spell_cost', 'stage': 'select_amount', 'offered_cards': ['The Wandering Emperor'],
                            'costs': [cost]}})
        compact = compact_game_history(self.archive, bot_id='burn', game_id='g1', limit=1)
        self.assertEqual(compact['initial_state']['choice_context']['offered_cards'], ['The Wandering Emperor'])
        self.assertEqual(compact['decisions'][0]['options'][0]['choice_cost']['reduction'], reduction)

    def test_selection_progress_preserves_order_and_filters_private_card_names(self):
        decision = games(self.archive)[0]['decisions'][1]
        decision['observation']['selection'] = {
            'kind': 'untap_permanents', 'minimum': 0, 'maximum': 4, 'selected_count': 3,
            'selected': [
                {'kind': 'card', 'card': 'Island', 'controller': 'self', 'zone': 'battlefield'},
                {'kind': 'card', 'card': 'Other seat hidden card', 'controller': 'opponent', 'zone': 'hand'},
                {'kind': 'player', 'player': 'opponent', 'private': 'Other seat property'},
            ],
        }
        expected = {**decision['observation']['selection'], 'selected': [
            {'kind': 'card', 'card': 'Island', 'controller': 'self', 'zone': 'battlefield'},
            {'kind': 'card', 'controller': 'opponent', 'zone': 'hand'},
            {'kind': 'player', 'player': 'opponent'},
        ]}
        individual, = read_game(self.archive, bot_id='burn', game_id='g1', decision_id=2)['decisions']
        compact = compact_game_history(self.archive, bot_id='burn', game_id='g1', limit=1)
        self.assertEqual(individual['observation']['selection'], expected)
        self.assertEqual(compact['initial_state']['selection'], expected)

    def test_judge_sample_stratifies_completed_bo3_and_is_stable_when_archive_order_changes(self):
        cross = self.archive['confrontations'][0]
        for number, seat in enumerate((0, 0, 0, 1, 1, 1, None), start=4):
            # These records are confirmed BO3 outcomes, with retained game IDs for the judge.
            cross['matches'].append({'id': f'm{number}', 'winner': seat, 'status': 'complete', 'games': [
                {**deepcopy(cross['matches'][0]['games'][0]), 'id': f'm{number}-g1'},
            ]})
        before = sample_judge_matches(self.archive, bot_id='burn', seed=2026)
        self.assertEqual(before['sampling_seed'], 2026)
        self.assertEqual(before['eligible'], {'win': 4, 'loss': 4})
        self.assertEqual([m['outcome'] for m in before['matches']], ['win', 'win', 'loss', 'loss'])
        self.assertTrue(all(m['games'] for m in before['matches']))
        self.assertNotIn('Other seat', json.dumps(before))
        cross['matches'].reverse()
        self.assertEqual(sample_judge_matches(self.archive, bot_id='burn', seed=2026), before)
        filtered = sample_judge_matches(self.archive, bot_id='burn', seed=2026, filters={'match_id': 'm1'})
        self.assertEqual(filtered['eligible'], {'win': 1, 'loss': 0})
        self.assertEqual(filtered['shortfall'], {'win': 1, 'loss': 2})

    def test_denied_scope_invalid_pages_and_empty_samples(self):
        for call, arguments in [(card_winrate, {}), (compact_game_history, {'game_id': 'g1'}),
                                (sample_judge_matches, {'seed': 1})]:
            with self.subTest(operation=call.__name__), self.assertRaisesRegex(ValueError, 'participant'):
                call(self.archive, bot_id='not-a-bot', **arguments)
        with self.assertRaisesRegex(ValueError, 'exposure'):
            card_winrate(self.archive, bot_id='burn', exposure='drawn')
        with self.assertRaisesRegex(ValueError, 'option_limit'):
            compact_game_history(self.archive, bot_id='burn', game_id='g1', option_limit=200)
        with self.assertRaisesRegex(ValueError, 'seed'):
            sample_judge_matches(self.archive, bot_id='burn', seed=True)

    def test_evidence_tools_are_reachable_over_the_local_mcp_protocol(self):
        archive = self.archive

        class ClosedRound:
            def read_round(self, number):
                if number != 1:
                    raise ValueError('round unavailable')
                return archive

        server = Server(ClosedRound(), None)
        server.dispatch({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize'})
        catalog = server.dispatch({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'})
        names = {item['name'] for item in catalog['result']['tools']}
        for name, arguments, field in [
            ('card_winrate', {'card': 'Shock'}, 'rows'),
            ('compact_game_history', {'game_id': 'g1', 'limit': 1}, 'initial_state'),
            ('sample_judge_matches', {'seed': 5}, 'eligible'),
        ]:
            with self.subTest(tool=name):
                self.assertIn(name, names)
                result = server.dispatch({'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call', 'params': {
                    'name': name, 'arguments': {'round_number': 1, 'bot_id': 'burn', **arguments},
                }})['result']['structuredContent']
                self.assertIn(field, result)
