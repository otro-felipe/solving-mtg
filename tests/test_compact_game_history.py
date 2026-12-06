import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from solving_mtg.analytics import _game_projection, _page, read_game
from solving_mtg.league_evidence import compact_game_history
from solving_mtg.league_session_mcp import SessionScope, SessionServer
from solving_mtg.mcp import TOOLS
from test_analytics import round_fixture


def trace_round():
    archive = round_fixture()
    game = archive['confrontations'][0]['matches'][0]['games'][0]
    passed = {'type': 'pass', 'id': 'pass'}
    cast = {'type': 'card', 'id': 'bolt', 'card': 'Shock'}
    done = {'type': 'done', 'id': 'done'}

    def entry(id_, turn, decision, chosen, options, **fields):
        return {'id': id_, 'seat': 0, 'turn': turn, 'decision': decision, 'chosen': chosen, 'options': options,
                'observation': {'own_hand': [str(id_)]}, **fields}

    game['decisions'] = [
        entry(1, 0, 'mulligan', done, [done]),
        entry(2, 1, 'priority', passed, [passed], fallback=True),
        entry(3, 1, 'priority', passed, [passed], fallback=True),
        entry(4, 1, 'priority', passed, [passed, cast], fallback=True),
        entry(5, 2, 'target', cast, [cast]),
        entry(6, 2, 'priority', passed, [passed], rule_id='preserve-mana'),
        entry(7, 2, 'priority', passed, [passed], fallback=True, guarded=True),
        entry(8, 2, 'priority', passed, [passed], excluded_by=['no-burn']),
        entry(9, 2, 'priority', passed, [passed], accepted=False),
        entry(10, 2, 'priority', passed, []),
        entry(11, 3, 'priority', passed, [passed]),
        {**entry(12, 3, 'priority', cast, [passed, cast]), 'seat': 1},
    ]
    return archive


class CompactGameHistoryTest(TestCase):
    def setUp(self):
        self.archive = trace_round()

    def read(self, **options):
        return compact_game_history(self.archive, bot_id='burn', game_id='g1', **options)

    def test_focus_keeps_opening_actions_legal_alternatives_rules_and_exact_expansion_ids(self):
        full = self.read()
        self.assertEqual([item['id'] for item in full['decisions']], list(range(1, 12)))
        focused = self.read(mode='focused')
        self.assertEqual([item['id'] for item in focused['decisions']], [1, 4, 5, 6, 7, 8, 9, 10])
        self.assertEqual((focused['recorded_decisions'], focused['matched_decisions'], focused['total_decisions'],
                          focused['omitted_automatic_decisions']), (11, 11, 8, 3))
        did_pass = focused['decisions'][1]
        self.assertEqual([option['id'] for option in did_pass['options']], ['pass', 'bolt'])
        self.assertEqual(did_pass['state_changes']['own_hand'], ['4'])
        exact = read_game(self.archive, bot_id='burn', game_id='g1', decision_id=did_pass['id'])
        self.assertEqual(exact['decisions'][0]['chosen'], did_pass['chosen'])

    def test_turn_bounds_are_inclusive_and_cursor_is_bound_to_every_filter(self):
        query = {'turn_min': 1, 'turn_max': 2, 'decision': 'priority', 'mode': 'focused'}
        first = self.read(**query, limit=1)
        self.assertEqual(first['filters'], query)
        self.assertEqual(first['initial_state']['own_hand'], ['4'])
        rest = self.read(**query, cursor=first['next_cursor'])
        self.assertEqual(rest['initial_state']['own_hand'], ['6'])
        self.assertEqual([item['id'] for item in first['decisions'] + rest['decisions']], [4, 6, 7, 8, 9, 10])
        for field, value in [('turn_min', 0), ('turn_max', 3), ('decision', None), ('mode', 'full')]:
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, 'cursor'):
                self.read(**{**query, field: value}, cursor=first['next_cursor'])
        self.assertEqual(self.read(turn_min=0, turn_max=0)['decisions'][0]['id'], 1)
        self.assertEqual(self.read(turn_min=40)['decisions'], [])
        for invalid in [{'turn_min': True}, {'turn_max': -1}, {'turn_min': 3, 'turn_max': 2},
                        {'decision': ' '}, {'mode': 'unexpected'}]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.read(**invalid)

    def test_unfiltered_history_accepts_cursor_from_legacy_scope_and_has_the_same_shape(self):
        projection = _game_projection(self.archive, bot_id='burn', game_id='g1')
        decisions = projection['decisions']
        _, legacy_cursor = _page(decisions, 1, None, ['compact_game_history', {'round': 1}, 'burn',
                                                    projection['game'], 5, decisions])
        legacy = self.read(cursor=legacy_cursor)
        self.assertEqual(legacy['decisions'][0]['id'], 2)
        self.assertEqual(legacy, self.read(cursor=legacy_cursor, mode='full'))
        self.assertNotIn('filters', legacy)

    def test_scoped_mcp_exposes_focus_and_does_not_allow_a_different_bot(self):
        fields = {'mode', 'turn_min', 'turn_max', 'decision'}
        self.assertTrue(fields <= TOOLS['compact_game_history'].properties.keys())
        with TemporaryDirectory() as directory:
            run = Path(directory)
            (run / 'round-1.json').write_text(json.dumps(self.archive))
            server = SessionServer(SessionScope(run, 'burn', 1, 'judge:burn'))
            args = {'game_id': 'g1', 'turn_min': 2, 'mode': 'focused', 'decision': 'target'}
            page = server.call('compact_game_history', args)
            self.assertEqual([item['id'] for item in page['decisions']], [5])
            with self.assertRaisesRegex(ValueError, 'Bot and round are fixed'):
                server.call('compact_game_history', {**args, 'bot_id': 'uw'})
