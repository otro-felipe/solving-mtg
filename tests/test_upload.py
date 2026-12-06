import base64
import gzip
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import UUID

from solving_mtg.upload import upload_tournament


class FinishedLocalTournament:
    def __init__(self, path, closed=True):
        self.path = path
        self.closed = closed

    def settings(self):
        return {
            "schema_version": 1, "name": "Local Pioneer", "local_id": "44444444-4444-4444-8444-444444444444",
            "engine_version": "fixture-revision", "matches_per_round": 1, "base_policy": "test-quick",
            "decks": {"red": {"main": {"Mountain": 60}}, "black": {"main": {"Swamp": 60}}},
            "bots": {"red": {"name": "Red", "archetype": "red"},
                     "black": {"name": "Black", "archetype": "black"}},
        }

    def read_round(self, number):
        if number == 3 and not self.closed:
            raise ValueError("analytics require a closed round")
        ident = f"r{number}-c1-m1"
        games = [
            {"id": f"{ident}-g{i}", "status": "complete", "first": seat, "winner": 0, "turns": 10,
             "request": {"seed": 55, "decks": [{"private": True}], "rulesets": [{"private": True}]}}
            for i, seat in [(1, 0), (2, 1)]
        ]
        return {"rulesets": {"red": {"archetype": "red"}, "black": {"archetype": "black"}},
                "confrontations": [{"bots": ["red", "black"], "matches": [
                    {"id": ident, "status": "complete", "winner": 0, "games": games}]}]}


class ReplayFixture:
    def __init__(self, path):
        from re import fullmatch
        match = fullmatch(r"(r[123]-c1-m1)-g([12])\.playmat-replay\.zip", path.name)
        self.game = {"id": match[0].split(".")[0], "bots": ["red", "black"], "winner": "red", "turns": 10,
                     "first": "red" if match[2] == "1" else "black"}
        self.manifest = {"total": 3, "rulesets": [{"rules": [
            {"id": "attack", "title": "Attack", "explanation": "Pressure",
             "decision": "priority", "when": {"your_turn": True}, "then": {"type": "pass"}}]}, {"rules": []}]}

    def evaluator_pages(self, *, game=None, base_policy=None):
        players = [{"name": "red", "playerId": "one"}, {"name": "black", "playerId": "two"}]
        board = {"players": players, "myPlayerId": "one", "watchedHands": {"one": {}, "two": {}, "red": {}, "black": {}}}
        decision = {"id": 5, "actor": "red", "actor_seat": 0, "actor_player_id": "one", "rule_id": "attack"}
        yield [
            {"cursor": 0, "t": 0, "kind": "opening", "view": board},
            {"cursor": 1, "t": 250, "kind": "decision", "view": board, "decision": decision},
            {"cursor": 2, "t": 500, "kind": "final", "view": board},
        ]


class UploadTournamentTest(unittest.TestCase):
    def test_batch_upload_retries_only_unacknowledged_groups(self):
        server_id = '55555555-5555-4555-8555-555555555555'
        initial, resumed = [], []

        def post(batches, *, fail_second=False):
            def send(origin, path, payload, token):
                if path.endswith('/import'):
                    return {'tournamentId': server_id, 'replayBatchSize': 2}
                self.assertTrue(path.endswith('/replays'))
                receipts = [{'gameId': item['gameId'], 'replayAvailable': True} for item in payload['replays']]
                batches.append([item['gameId'] for item in receipts])
                if fail_second and len(batches) == 2:
                    raise ValueError('temporary outage')
                return {'replays': receipts}
            return send

        with TemporaryDirectory() as directory, patch('solving_mtg.upload.PortableReplay', ReplayFixture):
            tournament = FinishedLocalTournament(Path(directory))
            with patch('solving_mtg.upload._post', side_effect=post(initial, fail_second=True)):
                with self.assertRaisesRegex(ValueError, 'temporary outage'):
                    upload_tournament(tournament, token='fixture')
            with patch('solving_mtg.upload._post', side_effect=post(resumed)):
                result = upload_tournament(tournament, token='fixture')
        self.assertEqual(len(initial[0]), 2)
        self.assertEqual(initial[1], resumed[0])
        self.assertTrue(set(initial[0]).isdisjoint(game_id for batch in resumed for game_id in batch))
        self.assertEqual(result['replaysUploaded'], 6)
        self.assertEqual(result['replaysSentThisTime'], 4)

    def test_replay_publication_can_resume_without_resending_confirmed_games(self):
        published = set()
        later = []
        server_id = '55555555-5555-4555-8555-555555555555'

        def initial(origin, path, payload, token):
            if path.endswith('/import'):
                return {'tournamentId': server_id}
            if published:
                raise ValueError('network stopped')
            published.add(path)
            return {'replayAvailable': True}

        def retry(origin, path, payload, token):
            if path.endswith('/import'):
                return {'tournamentId': server_id}
            later.append(path)
            return {'replayAvailable': True}

        with TemporaryDirectory() as directory, patch('solving_mtg.upload.PortableReplay', ReplayFixture):
            tournament = FinishedLocalTournament(Path(directory))
            with patch('solving_mtg.upload._post', side_effect=initial):
                with self.assertRaisesRegex(ValueError, 'network stopped'):
                    upload_tournament(tournament, token='fixture')
            with patch('solving_mtg.upload._post', side_effect=retry):
                result = upload_tournament(tournament, token='fixture')
        self.assertTrue(published.isdisjoint(later))
        self.assertEqual(len(later), 5)
        self.assertEqual(result['replaysUploaded'], 6)

    def test_extended_publication_has_all_six_frozen_versions_and_observed_opening_rates(self):
        class League(FinishedLocalTournament):
            def settings(self):
                return {**super().settings(), 'practice_rounds': 5}

            def read_round(self, number):
                archive = super().read_round(number)
                archive['settings'] = {'decks': self.settings()['decks'],
                                       'engine_version': 'earlier-engine' if number == 1 else 'fixture-revision'}
                for bot in archive['rulesets']:
                    archive['rulesets'][bot].update(id=bot, version=f'r{number}', rules=[])
                for game in archive['confrontations'][0]['matches'][0]['games']:
                    game['hands'] = [{'kept_post_bottom': ['Mountain']}, {'kept_post_bottom': ['Swamp']}]
                return archive

        with TemporaryDirectory() as directory, patch('solving_mtg.upload._post') as post:
            post.return_value = {'tournamentId': '55555555-5555-4555-8555-555555555555'}
            upload_tournament(League(Path(directory)), token='fixture', results_only=True, publish_strategy=True)
        payload = post.call_args.args[2]
        self.assertEqual(payload['version'], 2)
        self.assertEqual([row['number'] for row in payload['rounds']], list(range(1, 7)))
        self.assertEqual(payload['rounds'][0]['engineRevision'], 'earlier-engine')
        self.assertNotIn('engineRevision', payload['rounds'][-1])
        self.assertEqual(payload['rounds'][-1]['versions'][0]['ruleset']['version'], 'r6')
        cohorts = payload['rounds'][-1]['cardWinrates']
        mountain = next(row for row in cohorts if row['botId'] == 'red' and row['name'] == 'Mountain')
        self.assertEqual(mountain['with'], {'wins': 2, 'draws': 0, 'losses': 0})
        self.assertNotIn('hands', json.dumps(payload))
        self.assertNotIn('seed', json.dumps(payload))

    def test_upload_owns_only_public_result_fields_and_replays_preserve_both_hands(self):
        calls = []

        def post(origin, path, payload, token):
            calls.append((origin, path, payload, token()))
            if path.endswith("/import"):
                return {"tournamentId": "55555555-5555-4555-8555-555555555555", "source": "local",
                        "publicUrl": "/tournaments/bots/55555555-5555-4555-8555-555555555555"}
            return {"replayAvailable": True}

        with TemporaryDirectory() as directory:
            tournament = FinishedLocalTournament(Path(directory))
            with patch("solving_mtg.upload.PortableReplay", ReplayFixture), patch("solving_mtg.upload._post", side_effect=post):
                result = upload_tournament(tournament, token="fixture")
        origin, path, payload, token = next(call for call in calls if call[1].endswith("/import"))
        self.assertEqual(origin, "https://mtg.eigen.cl")
        self.assertEqual(token, "fixture")
        self.assertEqual(result["replaysUploaded"], 6)
        self.assertEqual(len(payload["rounds"]), 3)
        self.assertNotIn("decks", json.dumps(payload))
        self.assertNotIn("request", json.dumps(payload))
        self.assertNotIn("seed", json.dumps(payload))
        match = payload["rounds"][0]["matches"][0]
        self.assertEqual(match["winner"], 0)
        self.assertEqual(match["games"], [{"winner": 0, "turns": 10, "startSeat": 0},
                                          {"winner": 0, "turns": 10, "startSeat": 1}])
        self.assertEqual(UUID(match["id"]).version, 5)
        replay = next(call[2] for call in calls if call[1].endswith(match["id"] + "-g1/replay"))
        page = replay["pages"][0]
        zipped = base64.b64decode(page["data"])
        block = json.loads(gzip.decompress(zipped))
        self.assertEqual(hashlib.sha256(zipped).hexdigest(), page["sha256"])
        self.assertEqual(replay["artifact"]["decisionCount"], 1)
        self.assertEqual(block["events"][1]["decision"]["actor"], "Red")
        self.assertEqual(block["events"][1]["decision"]["rule"]["title"], "Attack")
        self.assertEqual(block["decisions"][0]["rule_id"], "attack")
        self.assertEqual(block["decisions"][0]["seat"], 0)
        self.assertEqual(set(block["events"][1]["view"]["watchedHands"]), {"one", "two", "Red", "Black"})
        self.assertEqual([p["name"] for p in block["events"][1]["view"]["players"]], ["Red", "Black"])

    def test_dry_run_and_incomplete_round_have_no_network_or_auth(self):
        with TemporaryDirectory() as directory, patch("solving_mtg.upload._post") as post:
            tournament = FinishedLocalTournament(Path(directory))
            with patch("solving_mtg.upload.PortableReplay", ReplayFixture):
                self.assertEqual(upload_tournament(tournament, dry_run=True)["games"], 6)
                self.assertEqual(upload_tournament(tournament, dry_run=True)["replays"], 6)
                with self.assertRaisesRegex(ValueError, "ronda 3"):
                    upload_tournament(FinishedLocalTournament(Path(directory), closed=False), dry_run=True)
            post.assert_not_called()

    def test_strategy_replay_uses_zstd_and_gzip_fallback_with_identical_content(self):
        try:
            from compression.zstd import decompress
        except ImportError:
            self.skipTest('Python build lacks the Zstandard standard-library codec')

        def replay_page(directory):
            tournament = FinishedLocalTournament(Path(directory))
            with patch('solving_mtg.upload.PortableReplay', ReplayFixture), patch('solving_mtg.upload._post') as post:
                post.return_value = {'tournamentId': '55555555-5555-4555-8555-555555555555', 'replayAvailable': True}
                upload_tournament(tournament, token='fixture', publish_strategy=True)
            return next(call.args[2]['pages'][0] for call in post.call_args_list if call.args[1].endswith('/replay'))

        with TemporaryDirectory() as directory:
            compressed = replay_page(directory)
        with TemporaryDirectory() as directory, patch.dict(sys.modules, {'compression.zstd': None}):
            fallback = replay_page(directory)
        self.assertEqual(compressed['encoding'], 'zstd')
        self.assertNotIn('encoding', fallback)
        data = base64.b64decode(compressed['data'])
        self.assertEqual(hashlib.sha256(data).hexdigest(), compressed['sha256'])
        raw = decompress(data)
        self.assertEqual(len(raw), compressed['rawBytes'])
        self.assertEqual(raw, gzip.decompress(base64.b64decode(fallback['data'])))

    def test_missing_replay_is_caught_before_result_publication(self):
        with TemporaryDirectory() as directory, patch("solving_mtg.upload._post") as post:
            with self.assertRaisesRegex(ValueError, "r1-c1-m1-g1"):
                upload_tournament(FinishedLocalTournament(Path(directory)), token="fixture")
            post.assert_not_called()

    def test_legacy_upload_id_is_stable_without_modifying_tournament_config(self):
        class OldTournament(FinishedLocalTournament):
            def settings(self):
                config = super().settings()
                config.pop("local_id")
                return config

        with TemporaryDirectory() as directory:
            tournament = OldTournament(Path(directory))
            with patch("solving_mtg.upload.PortableReplay", ReplayFixture):
                first = upload_tournament(tournament, dry_run=True)
                second = upload_tournament(tournament, dry_run=True)
            self.assertEqual(first["localId"], second["localId"])
            self.assertEqual(UUID(first["localId"]).version, 5)
            self.assertEqual(list(Path(directory).iterdir()), [])
