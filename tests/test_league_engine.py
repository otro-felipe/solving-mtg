import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from solving_mtg.engine import Engine
from solving_mtg.tournament import Tournament
from test_tournament import DECKS, ScriptedGames, game, ruleset


class LeagueEngineTest(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        force_native = patch.object(Engine, '_is_native', return_value=True)
        force_native.start()
        self.addCleanup(force_native.stop)
        self.old = self.bin('old')
        self.new = self.bin('new')
        self.tournament = Tournament.create(self.path / 'run', name='Pioneer', decks=DECKS, matches_per_round=1,
                                            practice_rounds=5, engine_version=Engine(self.old).version(), seed=222)
        for bot in DECKS:
            self.tournament.publish_ruleset(1, bot, ruleset(bot))

    def bin(self, behavior):
        path = self.path / behavior
        path.write_text(f'#!{sys.executable}\n' + '''
import json, sys
for line in sys.stdin:
    query = json.loads(line)
    behavior = BEHAVIOR
    if 'validate_deck' in query:
        result = {'valid': behavior != 'unsupported-deck' or 'Engine gap' not in query['validate_deck']['main']}
    elif 'validate_ruleset' in query:
        result = {'valid': True}
    else:
        chosen = {'id': 'pass', 'type': 'pass'}
        option = {'id': 'play', 'type': 'play', 'card': 'Bolt'}
        if behavior == 'different-legal-option':
            option['card'] = 'Shock'
        record = {'id': 1, 'seat': 0, 'decision': 'priority', 'chosen': chosen, 'options': [chosen, option],
                  'observation': {} if behavior == 'old' else {'ward_cost': '{2}'}}
        if behavior == 'different-decision':
            record['chosen'] = option
        result = {'status': 'complete', 'winner': 0, 'turns': 3, 'seen': [[], []], 'hands': [], 'decisions': [record]}
    print(json.dumps(result), flush=True)
'''.replace('BEHAVIOR', repr(behavior)))
        path.chmod(0o700)
        return path

    def close_first(self):
        return self.tournament.run_round(1, ScriptedGames(game(0), game(0)))

    def prepare(self, number=2, candidate=None):
        from solving_mtg.league_engine import prepare_engine
        return prepare_engine(self.tournament, number, self.new if candidate is None else candidate,
                              previous_binary=self.old, workers=2)

    def test_default_switches_only_for_future_round_and_binaries_are_preserved(self):
        from solving_mtg.league_engine import select_engine
        self.close_first()
        first_path = self.tournament.path / 'round-1.json'
        first = first_path.read_bytes()
        old_revision = Engine(self.old).version()
        new_revision = Engine(self.new).version()
        transition = self.prepare()
        self.assertEqual(transition['round_number'], 2)
        self.assertEqual(transition['previous_engine_version'], old_revision)
        self.assertEqual(transition['engine_version'], new_revision)
        self.assertEqual(transition['invariance'], {'pairings': 1, 'paired_bo3': 2, 'paired_games': 4})
        self.assertEqual(self.prepare(), transition)
        self.assertEqual(self.tournament.settings()['engine_transitions'], [transition])
        self.assertEqual(self.tournament.engine_version(), new_revision)
        self.old.unlink()
        self.new.unlink()
        self.assertEqual(select_engine(self.tournament, revision=old_revision).version(), old_revision)
        self.assertEqual(select_engine(self.tournament).version(), new_revision)
        self.assertEqual(first_path.read_bytes(), first)
        self.assertEqual(self.tournament.read_round(1)['settings']['engine_version'], old_revision)
        with self.assertRaisesRegex(ValueError, 'engine version'):
            self.tournament.run_round(2, ScriptedGames(), engine_version=old_revision)
        with select_engine(self.tournament) as engine:
            self.tournament.run_round(2, engine, engine_version=engine.version())
        self.assertEqual(self.tournament.read_round(2)['settings']['engine_version'], new_revision)
        self.assertEqual(first_path.read_bytes(), first)

    def test_cannot_prepare_during_previous_or_target_round_or_with_stale_checkpoints(self):
        with self.assertRaisesRegex(ValueError, 'previous round must be closed'):
            self.prepare()
        self.close_first()
        checkpoints = self.tournament.path / 'round-2-checkpoints'
        checkpoints.mkdir()
        partial = checkpoints / 'partial.json'
        partial.write_text('{}')
        with self.assertRaisesRegex(ValueError, 'checkpoint'):
            self.prepare()
        partial.unlink()
        self.tournament.run_round(2, ScriptedGames(OSError('interrupted')))
        with self.assertRaisesRegex(ValueError, 'draft'):
            self.prepare()

    def test_second_round_resumes_compressed_checkpoints_and_keeps_plain_history(self):
        from solving_mtg.analytics import read_game
        self.close_first()
        round1 = self.tournament.path / 'round-1-checkpoints' / 'r1-c1-m1.json'
        old = round1.read_bytes()
        self.assertTrue(old.startswith(b'{'))
        full_game = game(1)
        full_game['decisions'] = [{'id': 1, 'seat': 0, 'observation': {'source_card': 'Mountain'}}]
        self.tournament.run_round(2, ScriptedGames(full_game, OSError('interrupt')))
        path = self.tournament.path / 'round-2-checkpoints' / 'r2-c1-m1.json'
        self.assertTrue(path.read_bytes().startswith(b'\x1f\x8b'))
        retry = ScriptedGames(full_game)
        self.assertEqual(self.tournament.run_round(2, retry)['status'], 'closed')
        self.assertEqual(len(retry.requests), 1)
        projection = read_game(self.tournament.read_round(2), bot_id='burn', game_id='r2-c1-m1-g1')
        self.assertEqual(projection['decisions'][0]['observation']['source_card'], 'Mountain')
        self.assertEqual(round1.read_bytes(), old)

    def test_changed_results_or_legal_options_leave_active_revision_unchanged(self):
        self.close_first()
        initial = (self.tournament.path / 'tournament.json').read_bytes()
        for kind in ('different-decision', 'different-legal-option'):
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, 'invariance.*decision 1'):
                self.prepare(candidate=self.bin(kind))
            self.assertEqual((self.tournament.path / 'tournament.json').read_bytes(), initial)

    def test_documented_rules_correction_can_change_choices_at_a_round_boundary(self):
        from solving_mtg.league_engine import prepare_engine
        self.close_first()
        path = self.tournament.path / 'round-1.json'
        closed_round = path.read_bytes()
        transition = prepare_engine(self.tournament, 2, self.bin('different-legal-option'),
                                    previous_binary=self.old, correction='Fix an illegal target offer')
        self.assertEqual(path.read_bytes(), closed_round)
        self.assertEqual(transition['rules_correction'], 'Fix an illegal target offer')
        paired = transition['paired_validation']
        self.assertEqual((paired['paired_bo3'], paired['changed_bo3']), (2, 2))
        self.assertEqual(len(paired['differences']), 2)
        self.assertEqual(self.tournament.engine_version(), transition['engine_version'])

    def test_proposed_main_and_sideboard_are_validated_in_addition_to_previous_base(self):
        self.close_first()
        proposed = {'main': {'Mountain': 59, 'Engine gap': 1}, 'sideboard': {}}
        self.tournament.publish_ruleset(2, 'burn', ruleset('burn', version=2), deck=proposed)
        with self.assertRaisesRegex(ValueError, 'burn.*deck'):
            self.prepare(candidate=self.bin('unsupported-deck'))
        self.assertEqual(self.tournament.decks_for_round(2)['burn'], proposed)
        self.assertFalse('engine_transitions' in self.tournament.settings())

    def test_default_training_replays_previous_revision_and_prepared_trial_keeps_its_frozen_inputs(self):
        from functools import partial
        from solving_mtg.engine import EnginePool
        from solving_mtg.league_engine import select_engine
        from solving_mtg.league_trials import rehearse
        from solving_mtg.mcp import Server
        from solving_mtg.training import read_training, run_training

        self.close_first()
        self.prepare()
        select = partial(select_engine, self.tournament)
        previous = self.tournament.read_round(1)
        self.tournament.publish_ruleset(2, 'burn', ruleset('burn', version=2),
                                        deck={'main': {'Mountain': 60}, 'sideboard': {}})
        args = {'bots': ['burn', 'uw'], 'rulesets': previous['rulesets'], 'matches': 2, 'seed': 41, 'round_number': 1}
        mcp = Server(self.tournament, select, archived_engine_factory=select)
        frozen = mcp.call('run_training', args)
        self.assertEqual(frozen['engine_version'], Engine(self.old).version())
        with self.assertRaisesRegex(ValueError, 'prepared'):
            run_training(self.tournament, select, prepared_for_round=3, **args)
        next_trial = run_training(self.tournament, select, prepared_for_round=2, **args)
        self.assertEqual(next_trial['engine_version'], Engine(self.new).version())
        self.assertNotEqual(next_trial['training_id'], frozen['training_id'])
        self.assertTrue((self.tournament.path / 'training' / f"{next_trial['training_id']}.json")
                        .read_bytes().startswith(b'\x1f\x8b'))
        trace = read_training(self.tournament, next_trial['training_id'])
        self.assertEqual(trace['confrontations'][0]['matches'][0]['games'][0]['request']['decks'][0], DECKS['burn'])
        proposal = {'ruleset': {**ruleset('burn', version=2), 'rules': [{'id': 'candidate'}]}, 'test_opponents': ['uw']}
        evidence, selected = rehearse(self.tournament, lambda: EnginePool(select), previous, 'burn', proposal,
                                     matches=2, workers=1, seed=44)
        self.assertIsNone(selected)
        self.assertEqual(evidence['arms']['rules'][0]['engine_version'], Engine(self.new).version())
