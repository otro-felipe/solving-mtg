import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from solving_mtg.league_sessions import (author_prompt, coaching_feedback, decode_proposal, launch_command,
                                        learning_context, normalize_decision_values, run_session)


class LeagueSessionTest(TestCase):
    def test_opening_context_contains_only_own_deck_and_opponent_labels(self):
        prompt = author_prompt('red', ['red', 'uw'], {'main': {'Mountain': 24}}, 1)
        self.assertIn('Mountain', prompt)
        self.assertIn('uw', prompt)
        self.assertIn('a ciegas', prompt)
        self.assertNotIn('semillas reservadas:', prompt)

    def test_sol_ac_002_author_prompt_applies_shared_and_control_checks(self):
        roster = ['uw-control', 'red']
        for bot, number in [('uw-control', 1), ('red', 1), ('uw-control', 3), ('red', 3)]:
            with self.subTest(bot=bot, round=number):
                prior = {'id': bot, 'version': 'r2', 'rules': []} if number > 1 else None
                prompt = author_prompt(bot, roster, {'main': {}}, number, prior=prior)
                for instruction in ('G1 y post-sideboard por separado', 'caso cercano donde esperar',
                                    'si el hechizo resolvió', 'Cuando tu rol sea control',
                                    'turnos 1 a 4', 'primer turno de estabilización',
                                    'amenaza visible', 'maná abierto', 'cómo vas a cerrar el juego',
                                    'reconoce el letal', 'primera ventana para protegerlo',
                                    'plan base contra aggro o control', 'any de opponent_is_archetype',
                                    'excepción con prioridad mayor', 'un plan de sideboard por rival'):
                    self.assertIn(instruction, prompt)
                if prior:
                    self.assertIn('turno y coste que definen', prompt)

    def test_proposal_keeps_stable_bot_identity_and_version(self):
        value = {'id': 'red', 'archetype': 'red', 'version': 'r2', 'rules': []}
        self.assertEqual(decode_proposal('```json\n' + json.dumps(value) + '\n```', 'red', 2), value)
        with self.assertRaisesRegex(ValueError, 'identity'):
            decode_proposal(json.dumps(value), 'uw', 2)

    def test_revision_expands_only_explicit_edits_against_frozen_rules(self):
        unchanged = {'id': 'hold'}
        edited = {'id': 'block', 'priority': 300}
        prior = {'id': 'red', 'archetype': 'red', 'version': 'r2',
                 'rules': [unchanged, {'id': 'old'}, {'id': 'block', 'priority': 100}],
                 'profiles': [{'archetype': 'uw'}], 'sideboard': []}
        changes = {'upsert_rules': [edited, {'id': 'sacrifice'}], 'remove_rules': ['old'],
                   'sideboard': [{'id': 'extra-interaction'}]}
        got = decode_proposal(json.dumps({'ruleset_changes': changes}), 'red', 3, prior=prior)
        self.assertEqual(got, {**prior, 'version': 'r3', 'rules': [unchanged, edited, {'id': 'sacrifice'}],
                              'sideboard': [{'id': 'extra-interaction'}]})
        self.assertEqual(len(prior['rules']), 3)
        for invalid in ({'remove_rules': ['missing']}, {'upsert_rules': [edited, edited]},
                        {'upsert_rules': [edited], 'remove_rules': ['block']}, {'id': 'other'},
                        {'upsert_rules': [{'explanation': 'missing ID'}]}, {'profiles': None}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                decode_proposal(json.dumps({'ruleset_changes': invalid}), 'red', 3, prior=prior)
        with self.assertRaisesRegex(ValueError, 'prior'):
            decode_proposal(json.dumps({'ruleset_changes': changes}), 'red', 3)

    def test_each_session_has_fresh_invocation_and_archives_its_outputs(self):
        with TemporaryDirectory() as path:
            home = Path(path)
            stub = home / 'codex-stub'
            stub.write_text('#!/bin/sh\nwhile [ "$1" != "-o" ]; do shift; done\nprintf "sample" > "$2"\nprintf \'{"type":"thread.started","thread_id":"native"}\\n\'\n')
            stub.chmod(0o700)
            artifact = run_session(home / 'attempt-01', 'A private context.', binary=str(stub))
            self.assertEqual(artifact.read_text(), 'sample')
            self.assertEqual((artifact.parent / 'native.jsonl').stat().st_mode & 0o777, 0o600)
            with self.assertRaises(FileExistsError):
                run_session(artifact.parent, 'Different context.', binary=str(stub))
            self.assertIn('--ignore-user-config', launch_command('codex', artifact))
            self.assertNotIn('resume', launch_command('codex', artifact))

    def test_yes_no_uses_the_engine_boolean_without_coercing_text_choices(self):
        yes = {'decision': 'yes_no', 'then': {'type': 'choose', 'value': 'yes'},
               'when': {'all': [{'has_option': {'value': 'false'}}]}}
        text = {'decision': 'choice', 'then': {'type': 'choose', 'value': 'yes'}}
        rules = {'rules': [yes, text]}
        ready = normalize_decision_values(rules)
        self.assertIs(ready['rules'][0]['then']['value'], True)
        self.assertIs(ready['rules'][0]['when']['all'][0]['has_option']['value'], False)
        self.assertEqual(ready['rules'][1], text)
        self.assertEqual(rules['rules'][0]['then']['value'], 'yes')

    def test_matchup_learning_requires_each_rival_and_preserves_the_sample(self):
        with TemporaryDirectory() as path:
            run = Path(path)
            for rival in ('uw', 'rock'):
                directory = run / 'judges' / 'r1' / 'red' / 'matchups' / rival / 'attempt-01'
                directory.mkdir(parents=True)
                report = {'bot_id': 'red', 'round': 1, 'opponent_id': rival, 'reviewed_matches': [rival + '-match'],
                          'sample_shortfall': {'win': 1, 'loss': 0}, 'findings': [{'observed': rival}], 'proposals': []}
                (directory / 'review.json').write_text(json.dumps(report))
            round_one, = learning_context(run, 'red', 2, 1, rivals=['uw', 'rock'])
            self.assertEqual([row['opponent_id'] for row in round_one['by_matchup']], ['uw', 'rock'])
            self.assertEqual(round_one['by_matchup'][0]['reviewed_matches'], ['uw-match'])
            self.assertEqual(round_one['by_matchup'][1]['sample_shortfall']['win'], 1)
            with self.assertRaisesRegex(ValueError, 'missing independent review.*greasefang'):
                learning_context(run, 'red', 2, 1, rivals=['uw', 'greasefang'])

    def test_coaching_adds_latest_private_audit_for_the_same_bot(self):
        with TemporaryDirectory() as path:
            run = Path(path)
            for bot, number, attempt in [('red', 1, 1), ('red', 2, 1), ('red', 2, 2), ('uw', 2, 1)]:
                directory = run / 'coaches' / f'r{number}' / bot / f'attempt-{attempt:02}'
                directory.mkdir(parents=True)
                payload = {'bot_id': bot, 'round': number, 'prompt_changes': [f'{bot} prompt {number}/{attempt}'],
                           'analysis_changes': ['compare matched wins and losses'],
                           'test_next': {'kind': 'retain', 'opponent_bot_id': 'uw'}}
                (directory / 'audit.json').write_text(json.dumps(payload))
            got = coaching_feedback(run, 'red', 3)
            self.assertEqual(got['prompt_changes'], ['red prompt 2/2'])
            self.assertEqual(got['test_next'], {'kind': 'retain', 'opponent_bot_id': 'uw'})
            self.assertIsNone(coaching_feedback(run, 'red', 4))
            prompt = author_prompt('red', ['red', 'uw'], {}, 3, prior={'id': 'red'}, coaching=got)
            self.assertIn('red prompt 2/2', prompt)
            self.assertNotIn('uw prompt', prompt)
