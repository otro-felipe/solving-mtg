from unittest import TestCase

from solving_mtg.league_signals import scan_action_signals


PASS = {'id': 'pass', 'type': 'pass'}
DECLINE = {'id': 'decline', 'type': 'decline'}


def source(name, identifier, colors, ability=None):
    return {'id': f'option-{identifier}', 'type': 'card', 'card': name, 'controller': 'self',
            'battlefield': {'permanent_id': identifier, 'card': name, 'tapped': False,
                            'controller': 'self', 'types': ['land']},
            'spendable_mana': list(colors), **({'ability_text': ability} if ability else {})}


def spell(name):
    return {'id': 'spell', 'type': 'card', 'zone': 'hand', 'card': name, 'action_kind': 'cast_spell'}


def decision(identifier, kind, choice, options, *, life=1, source_card=None, cost=None, board=(), pool=0):
    return {'id': identifier, 'seat': 0, 'turn': 7, 'step': 'PRECOMBAT_MAIN', 'decision': kind,
            'chosen': choice, 'options': options, 'fallback': True,
            'observation': {'own_life': life, 'your_turn': True, 'source_card': source_card,
                            'remaining_mana_cost': cost, 'battlefield': list(board),
                            'own_mana_pool': pool, 'opponent_hand': ['RIVAL_PRIVATE_CARD']}}


def archive(*traces):
    matches = []
    for number, (winner, decisions) in enumerate(traces, 1):
        match_id = f'r1-c1-m{number}'
        matches.append({'id': match_id, 'status': 'complete', 'winner': winner, 'games': [
            {'id': f'{match_id}-g1', 'game_number': 1, 'status': 'complete', 'winner': winner,
             'decisions': decisions, 'first': 0},
        ]})
    return {'round': 1, 'status': 'closed', 'rulesets': {'green': {}, 'red': {}},
            'confrontations': [{'bots': ['green', 'red'], 'matches': matches}]}


class SignalTest(TestCase):
    def test_SOL_AC_AR_01_distinguishes_terminal_mana_and_canceled_rollback(self):
        card = spell('Skyclave Apparition')
        pain = source('Brushland', 1, 'W', '{T}: Add {W}. {this} deals 1 damage to you.')
        town = source('Starting Town', 2, 'C', '{T}: Add {C}.')
        first = [decision(1, 'priority', card, [card, PASS]),
                 decision(2, 'mana', pain, [pain, DECLINE], source_card=card['card'], cost='{1}{W}')]
        terminal = first + [decision(3, 'mana', town, [town, DECLINE], life=0, source_card=card['card'], cost='{1}')]
        rolled_back = first + [decision(3, 'mana', DECLINE, [DECLINE], life=0, source_card=card['card'], cost='{1}'),
                               decision(4, 'priority', PASS, [PASS])]
        report = scan_action_signals(archive((1, terminal), (1, rolled_back), (0, [])), bot_id='green')
        self.assertEqual(report['coverage']['traced_games'], 2)
        self.assertEqual(report['coverage']['missing_trace_games'], 1)
        self.assertEqual([row['kind'] for row in report['signals']], ['lethal_mana', 'rolled_back_lethal_mana'])
        witness = report['signals'][0]['witness']
        self.assertEqual(witness['decision_id'], 2)
        self.assertEqual(witness['episode_decision_ids'], [1, 2, 3])
        self.assertEqual(witness['outcome'], 'loss')
        self.assertNotIn('RIVAL_PRIVATE_CARD', str(report))

    def test_SOL_AC_AR_02_finds_failed_payment_with_feasible_full_assignment(self):
        card = spell('Voice of Resurgence')
        forest = source('Forest', 1, 'G', '{T}: Add {G}.')
        pain = source('Brushland', 2, 'WG', '{T}: Add {G}. {this} deals 1 damage to you.')
        alternate = {
            **pain, 'type': 'ability', 'ability_text': '{T}: Add {W}. {this} deals 1 damage to you.',
        }
        trace = [decision(1, 'priority', card, [card, PASS], life=17),
                 decision(2, 'mana', pain, [forest, pain, DECLINE], life=17, source_card=card['card'], cost='{W}{G}'),
                 decision(3, 'ability', {**pain, 'type': 'ability'}, [{**pain, 'type': 'ability'}, alternate],
                          life=17, source_card='Brushland'),
                 decision(4, 'mana', DECLINE, [forest, DECLINE], life=16, source_card=card['card'], cost='{W}'),
                 decision(5, 'priority', PASS, [PASS], life=17)]
        result = scan_action_signals(archive((1, trace)), bot_id='green', kind='avoidable_canceled_payment')
        witness = result['signals'][0]['witness']
        self.assertEqual(witness['decision_id'], 2)
        self.assertIn(4, witness['episode_decision_ids'])
        self.assertEqual({a['card'] for a in witness['legal_alternatives']}, {'Forest'})

    def test_SOL_AC_AR_03_follows_permanent_and_preserves_controls(self):
        land = source('Mutavault', 1, 'C', '{T}: Add {C}.')
        other_copy = source('Mutavault', 2, 'C', '{T}: Add {C}.')
        animation = {**land, 'type': 'ability', 'action_kind': 'activate_ability',
                     'ability_text': "{1}: {this} becomes a 2/2 creature with all creature types until end of turn. It's still a land."}
        tapped = {**land['battlefield'], 'types': ['creature', 'land'], 'tapped': True}
        ready = {**tapped, 'tapped': False}
        nexus = {'permanent_id': 10, 'card': 'Unholy Annex', 'controller': 'self', 'types': ['enchantment']}

        def animate(mana, observed, *, next_board=()):
            public = [land['battlefield'], other_copy['battlefield'], *next_board]
            return [decision(1, 'priority', animation, [animation, PASS], board=public),
                    decision(2, 'mana', mana, [land, other_copy, DECLINE], source_card='Mutavault',
                             cost='{1}', board=public),
                    decision(3, 'priority', PASS, [PASS], board=[observed, *next_board])]

        report = scan_action_signals(archive((1, animate(land, tapped)), (0, animate(other_copy, ready)),
                                            (0, animate(land, tapped, next_board=[nexus]))),
                                     bot_id='green', kind='manland_self_tap')
        signal, = report['signals']
        self.assertEqual(signal['occurrences'], 1)
        self.assertEqual(signal['witness']['episode_decision_ids'], [1, 2, 3])
        self.assertEqual(signal['witness']['decision_id'], 1)
        self.assertEqual(signal['control']['game_id'], 'r1-c1-m2-g1')
