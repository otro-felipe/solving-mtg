import base64
from contextlib import contextmanager
from copy import deepcopy
from functools import partial
import gzip
import json
import os
from pathlib import Path
from stat import S_IMODE
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from solving_mtg.engine import EnginePool
from solving_mtg.native_replay import CHUNK, NativeReplay, PortableReplay, record_replay
from solving_mtg.tournament import Tournament, _ArchivedMatches, _match_view
from solving_mtg.upload import GameUpload, _prepare_replays, _replay_payload, _upload_replays


class NativeReplayTests(unittest.TestCase):
    def setUp(self):
        self.game = {"id": "r3-c1-m1-g1", "game_number": 1, "status": "complete", "turns": 1, "winner": 0,
                     "first": 0, "request": {"seed": 737373, "rulesets": [
                         {"version": "v2", "rules": [{"id": "cast-it", "title": "Jugar tierra", "explanation": "Desarrollar maná."}]},
                         {"version": "v1", "rules": []},
                     ]}, "hands": [{"initial_7": ["Mountain"]}, {}],
                     "decisions": [{"id": 1, "seat": 0, "turn": 1, "rule_id": "cast-it", "chosen": {"card": "Mountain"}}]}
        self.calls = []
        self.responses = {"turns": 1, "winner": 0, "status": "complete", "decisions": self.game["decisions"],
                          "native_replay": {"version": 1, "frames": [
                              {"cursor": 0, "t": 0, "kind": "opening", "views": [self.view(0, "My Hand"), self.view(1, "Their Hand")]},
                              {"cursor": 1, "t": 300, "kind": "decision", "decision_id": 1,
                               "views": [self.view(0, "Mountain"), self.view(1, "Their Hand")]},
                          ]}}
        self.replay = NativeReplay(self.engine)
        self.addCleanup(self.replay.close)

    @staticmethod
    def view(seat, card):
        return {"myPlayerId": f"P{seat}", "turn": 1, "myHand": {"h1": {"name": card}},
                "players": [{"playerId": "P0", "name": "burn"}, {"playerId": "P1", "name": "uw"}]}

    @contextmanager
    def engine(self):
        fixture = self

        class Stub:
            def stream_replay(self, request):
                fixture.calls.append(request)
                result = deepcopy(fixture.responses)
                for frame in result["native_replay"].pop("frames"):
                    yield {"native_frame": frame}
                yield result

        yield Stub()

    def page(self, bot="burn", start=0, limit=1):
        return self.replay.page((3, "snapshot"), ["burn", "uw"], {"id": "r3-c1-m1"}, self.game, bot, start, limit)

    def test_paginates_the_selected_seat_and_reuses_the_reconstruction(self):
        first = self.page()
        second = self.page(start=1)
        opponent = self.page(bot="uw")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0], {**self.game["request"], "native_replay": True, "native_replay_names": ["burn", "uw"],
                                         "native_replay_id": "r3-c1-m1-g1"})
        self.assertEqual((first["info"]["viewerName"], first["total"], first["start"]), ("burn", 2, 0))
        self.assertEqual(first["events"][0]["view"]["myPlayerId"], "P0")
        self.assertNotIn("Their Hand", str(first))
        self.assertNotIn("737373", str(first))
        self.assertEqual(second["events"][0]["cursor"], 1)
        self.assertIn("Jugar tierra", second["events"][0]["log"]["message"])
        self.assertEqual(second["events"][0]["decision"]["explanation"], "Desarrollar maná.")
        opponent_step = self.page(bot="uw", start=1)["events"][0]
        self.assertIsNone(opponent_step["decision"]["selected"])
        self.assertEqual(opponent_step["decision"]["rule_id"], "cast-it")
        self.assertEqual(opponent["events"][0]["view"]["myPlayerId"], "P1")

    def test_evaluator_carries_only_public_bound_targets_and_rich_options(self):
        game = self.game
        target = {"type": "card", "card": "Monastery Swiftspear", "zone": "battlefield", "controller": "opponent"}
        record = game["decisions"][0]
        record.update(decision="priority", observation={
            "own_hand": ["HIDDEN_OBSERVATION"], "stack": [{
                "card": "Fatal Push", "zone": "stack", "kind": "spell", "controller": "self", "targets": [
                    target, {"type": "card", "card": "HIDDEN_TARGET", "zone": "hand", "controller": "opponent"},
                ],
            }],
        }, options=[{"type": "card", "card": "Liliana of the Veil", "battlefield": {"loyalty": 2}},
                    {"type": "card", "card": "Swamp", "ability_text": "{T}: Add {B}."},
                    {"type": "ability", "card": "Takenuma, Abandoned Mire", "action_kind": "channel"}])
        page = self.replay.evaluator_page((3, "snapshot"), ["burn", "uw"], {"id": "r3-c1-m1"}, game, 1, 1)
        report = page["events"][0]["decision"]
        self.assertEqual(report["context"]["stack"][0]["targets"], [target])
        self.assertEqual(report["options"][0]["battlefield"]["loyalty"], 2)
        self.assertEqual(report["options"][1]["ability_text"], "{T}: Add {B}.")
        self.assertEqual(report["options"][2]["action_kind"], "channel")
        self.assertNotIn("HIDDEN_", json.dumps(report))

    def test_refuses_a_different_decision_even_with_same_winner_and_turns(self):
        self.responses["decisions"] = [{"id": 1, "chosen": {"card": "Island"}}]
        with self.assertRaisesRegex(ValueError, "decisiones archivadas"):
            self.page()

    def test_sol_league_ac_005_saved_replay_projects_only_rank_evidence(self):
        rank = {"rank": 2, "card_group": "dual-lands", "group_position": 1, "next_option_id": "option-1"}
        self.game["decisions"][0]["preference"] = {**rank, "ignored": "HIDDEN_RANK_FIELD"}
        package = self.replay.export((3, "snapshot"), ["burn", "uw"], {"id": "r3-c1-m1"}, self.game)
        with TemporaryDirectory() as directory:
            package_path = Path(directory) / "rank.playmat-replay.zip"
            package_path.write_bytes(package)
            decision = PortableReplay(package_path).evaluator_page(1, 1)["events"][0]["decision"]
        self.assertEqual(decision["preference"], rank)
        self.assertNotIn("HIDDEN_RANK_FIELD", json.dumps(decision))

    def test_refuses_a_different_result(self):
        self.responses["winner"] = 1
        with self.assertRaisesRegex(ValueError, "resultado archivado"):
            self.page()

    def test_rejects_bad_frame_orientation(self):
        self.responses["native_replay"]["frames"][0]["views"].reverse()
        with self.assertRaisesRegex(ValueError, "asiento"):
            self.page()

    def test_export_import_keeps_both_rulesets_and_can_open_without_source_game(self):
        package = self.replay.export((3, "snapshot"), ["burn", "uw"], {"id": "r3-c1-m1"}, self.game)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "game.playmat-replay.zip"
            path.write_bytes(package)
            portable = PortableReplay(path)
            page = portable.page("uw", 0, 20)
            self.assertEqual(page["total"], 2)
            self.assertEqual([item["version"] for item in page["info"]["rulesets"]], ["v2", "v1"])
            self.assertEqual(page["events"][0]["view"]["myPlayerId"], "P1")
            self.assertNotIn("seed", str(portable.manifest))

    def record(self, engine, path):
        return record_replay(engine, {**self.game["request"], "first": 0}, path=path, round_number=3,
                             match_id="r3-c1-m1", game_id=self.game["id"], bots=["burn", "uw"],
                             base_policy="playmat-rust-quick")

    def test_records_one_game_once_and_keeps_its_private_replay_readable_offline(self):
        self.add_rival_choice()
        self.responses["native_replay"]["frames"][-1]["kind"] = "final"
        with TemporaryDirectory() as directory:
            path = Path(directory) / "replays" / "game.playmat-replay.zip"
            with self.engine() as engine:
                result = self.record(engine, path)
            self.assertEqual(len(self.calls), 1)
            self.assertIs(self.calls[0]["trace"], True)
            self.assertEqual(self.calls[0]["native_replay_id"], self.game["id"])
            self.assertEqual(self.calls[0]["native_replay_names"], ["burn", "uw"])
            self.assertEqual(result["decisions"], self.game["decisions"])
            self.assertEqual(S_IMODE(path.stat().st_mode), 0o600)
            portable = PortableReplay(path)
            self.assertEqual(portable.game["first"], "burn")
            self.assertEqual(portable.game["winner"], "burn")
            note = portable.evaluator_page(2, 1)["events"][0]["decision"]
            self.assertEqual((note["actor"], note["selected"]), ("uw", "A.I.M. Labs"))
            seat = portable.page("burn", 2, 1)["events"][0]
            self.assertNotIn("decision", seat)
            self.assertNotIn("Their Hand", str(seat))
            self.assertNotIn("737373", str(portable.manifest))

    def test_does_not_publish_an_incomplete_or_misaligned_game(self):
        self.responses["status"] = "turn_limit"
        with TemporaryDirectory() as directory:
            path = Path(directory) / "game.playmat-replay.zip"
            with self.engine() as engine:
                self.assertEqual(self.record(engine, path)["status"], "turn_limit")
            self.assertEqual(list(path.parent.iterdir()), [])
            self.responses["status"] = "complete"
            self.responses["native_replay"]["frames"][1]["decision_id"] = 77
            self.responses["native_replay"]["frames"].append({
                "cursor": 2, "t": 600, "kind": "final", "views": [self.view(0, "Mountain"), self.view(1, "Swamp")],
            })
            with self.engine() as engine, self.assertRaisesRegex(ValueError, "decisión"):
                self.record(engine, path)
            self.assertEqual(list(path.parent.iterdir()), [])

    def test_engine_pool_reuses_completed_stream_and_replaces_an_abandoned_worker(self):
        created = []
        closed = []

        class Worker:
            def __enter__(self):
                self.ordinal = len(created)
                created.append(self.ordinal)
                return self

            def __exit__(self, *_):
                closed.append(self.ordinal)

            def stream_replay(self, request):
                yield {"native_frame": {"cursor": 0}}
                if request.get("break"):
                    return
                yield {"status": "complete", "worker": self.ordinal}

            def __call__(self, request):
                return {"worker": self.ordinal}

        with EnginePool(Worker) as pool:
            self.assertEqual(list(pool.stream_replay({}))[-1]["worker"], 0)
            self.assertEqual(pool({})["worker"], 0)
            with self.assertRaisesRegex(ValueError, "terminó"):
                list(pool.stream_replay({"break": True}))
            self.assertEqual(closed, [0])
            stream = pool.stream_replay({})
            next(stream)
            stream.close()
            self.assertEqual(closed, [0, 1])
            self.assertEqual(pool({})["worker"], 2)
        self.assertEqual(closed, [0, 1, 2])

    def add_rival_choice(self):
        self.game["decisions"].append({
            "id": 2, "seat": 1, "turn": 1, "step": "PRECOMBAT_MAIN", "decision": "choice",
            "rule_id": None, "fallback": True, "chosen": {"type": "text", "value": "A.I.M. Labs"},
            "options": [{"id": "option-1", "type": "text", "value": "A.I.M. Labs"}],
            "observation": {"source_card": "Petrified Hamlet", "opponent_archetype": "burn",
                            "archetype_basis": "inferred", "archetype_evidence": ["Burst Lightning"]},
        })
        self.responses["native_replay"]["frames"].extend([
            {"cursor": 2, "t": 500, "kind": "decision", "decision_id": 2,
             "views": [self.view(0, "Mountain"), self.view(1, "Their Hand")]},
            {"cursor": 3, "t": 800, "kind": "state",
             "views": [self.view(0, "Mountain"), self.view(1, "Their Hand")]},
        ])

    def test_evaluator_shows_the_actors_recorded_choice_and_both_hands(self):
        self.add_rival_choice()
        page = self.replay.evaluator_page((3, "snapshot"), ["burn", "uw"], {"id": "r3-c1-m1"}, self.game, 2, 2,
                                          base_policy="playmat-rust-quick")
        self.assertEqual(page["info"]["perspective"], "evaluator")
        self.assertEqual(page["info"]["basePolicy"], "playmat-rust-quick")
        frame, state = page["events"]
        hands = frame["view"]["watchedHands"]
        self.assertEqual(hands["P0"], {"h1": {"name": "Mountain"}})
        self.assertEqual(hands["P1"], {"h1": {"name": "Their Hand"}})
        self.assertEqual(hands["burn"], hands["P0"])
        self.assertEqual(hands["uw"], hands["P1"])
        note = frame["decision"]
        self.assertEqual((note["actor"], note["actor_seat"], note["actor_player_id"]), ("uw", 1, "P1"))
        self.assertEqual((note["selected"], note["source"]), ("A.I.M. Labs", "fallback"))
        self.assertEqual((note["provenance"]["kind"], note["provenance"]["policy"]), ("base_policy", "playmat-rust-quick"))
        self.assertEqual(note["context"]["source_card"], "Petrified Hamlet")
        self.assertEqual(note["options"][0]["value"], "A.I.M. Labs")
        self.assertEqual(note["opponent_profile"], {"archetype": "burn", "basis": "inferred", "evidence": ["Burst Lightning"]})
        self.assertEqual(state["kind"], "state")
        self.assertNotIn("decision", state)
        private = self.page(bot="burn", start=2)["events"][0]
        self.assertNotIn("decision", private)
        self.assertNotIn("Their Hand", str(private))

    def test_old_portable_bundles_can_merge_and_enrich_without_reconstruction(self):
        self.add_rival_choice()
        package = self.replay.export((3, "snapshot"), ["burn", "uw"], {"id": "r3-c1-m1"}, self.game)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "rich.zip"
            path.write_bytes(package)
            offline = PortableReplay(path).evaluator_page(2, 1)
            self.assertEqual(offline["events"][0]["decision"]["options"][0]["value"], "A.I.M. Labs")
            legacy = Path(directory) / "legacy.zip"
            with ZipFile(path) as source, ZipFile(legacy, "w") as target:
                manifest = json.loads(source.read("manifest.json"))
                manifest.pop("evaluation", None)
                target.writestr("manifest.json", json.dumps(manifest))
                for name in source.namelist():
                    if name.startswith("events/"):
                        entries = json.loads(source.read(name))
                        for event in entries:
                            event.pop("kind", None)
                            if event.get("decision", {}).get("id") == 2:
                                event["decision"]["selected"] = "text"
                        target.writestr(name, json.dumps(entries))
            portable = PortableReplay(legacy)
            old = portable.evaluator_page(2, 1)
            self.assertEqual(old["info"]["annotationCoverage"], "legacy")
            self.assertIsNone(old["info"]["basePolicy"])
            self.assertEqual(old["events"][0]["decision"]["actor_player_id"], "P1")
            self.assertNotIn("options", old["events"][0]["decision"])
            enriched = portable.evaluator_page(2, 1, game=self.game, base_policy="playmat-rust-quick")
            self.assertEqual(enriched["info"]["annotationCoverage"], "trace")
            self.assertEqual(enriched["events"][0]["decision"]["selected"], "A.I.M. Labs")
            self.assertEqual(len(self.calls), 1)

    def test_publication_streams_all_evaluator_pages_from_one_open_archive_and_trace(self):
        self.add_rival_choice()
        frames = self.responses["native_replay"]["frames"]
        for cursor in range(len(frames), CHUNK * 2 + 2):
            frames.append({"cursor": cursor, "t": cursor * 300, "kind": "state",
                           "views": [self.view(0, "Mountain"), self.view(1, "Their Hand")]})
        package = self.replay.export((3, "snapshot"), ["burn", "uw"], {"id": "r3-c1-m1"}, self.game)
        with TemporaryDirectory() as directory:
            file = Path(directory) / "r3-c1-m1-g1.playmat-replay.zip"
            file.write_bytes(package)
            with patch("solving_mtg.native_replay.ZipFile", wraps=ZipFile) as opens, patch.object(
                PortableReplay, "_trusted_trace", autospec=True, side_effect=PortableReplay._trusted_trace
            ) as trusted_trace:
                payload = _replay_payload(
                    GameUpload(file, "public-game", {"winner": 0, "turns": 1, "startSeat": 0}, ("burn", "uw")),
                    {"burn": "Burn", "uw": "UW"}, "fixture-policy", trace=self.game,
                )
            self.assertEqual(opens.call_count, 2, "one manifest read and one open ZIP shared by all pages")
            self.assertEqual(trusted_trace.call_count, 1)
            crossing = PortableReplay(file).evaluator_page(CHUNK - 1, 3, game=self.game)

        pages = payload["pages"]
        self.assertEqual([page["firstCursor"] for page in pages], [0, CHUNK, CHUNK * 2])
        self.assertEqual(payload["artifact"], {"frameCount": CHUNK * 2 + 2, "decisionCount": 2,
                                               "basePolicy": "fixture-policy"})
        raw = [json.loads(gzip.decompress(base64.b64decode(page["data"]))) for page in pages]
        events = [event for page in raw for event in page["events"]]
        self.assertEqual([event["cursor"] for event in events], list(range(CHUNK * 2 + 2)))
        self.assertEqual([row["cursor"] for row in crossing["events"]], [CHUNK - 1, CHUNK, CHUNK + 1])
        self.assertEqual(events[2]["decision"]["selected"], "A.I.M. Labs")
        self.assertEqual(set(events[0]["view"]["watchedHands"]), {"P0", "P1", "Burn", "UW"})

    def test_parallel_publication_keeps_match_order_and_exact_package_bytes(self):
        self.add_rival_choice()
        match = {"id": "r3-c1-m1", "status": "complete", "games": [self.game]}
        package = self.replay.export((3, "snapshot"), ["burn", "uw"], match, self.game)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            file = root / "r3-c1-m1-g1.playmat-replay.zip"
            file.write_bytes(package)
            checkpoints = root / "round-3-checkpoints"
            checkpoints.mkdir()
            (checkpoints / "r3-c1-m1.json").write_text(json.dumps(match))
            matches = _ArchivedMatches(Tournament(root), {"round": 3, "trace_storage": "checkpoints-v1"},
                                       [_match_view(match)])
            pending = []
            for serial in range(2):
                read_match = partial(matches.__getitem__, 0)
                for game in range(2):
                    job = GameUpload(file, f"public-{serial}-{game}", {"winner": 0, "turns": 1, "startSeat": 0},
                                     ("burn", "uw"), read_match)
                    pending.append((job, (serial, game)))
            names = {"burn": "Burn", "uw": "UW"}
            expected = list(_prepare_replays(pending, names, "fixture-policy", use_zstd=True))
            parallel = list(_prepare_replays(pending, names, "fixture-policy", use_zstd=True, workers=2))
        self.assertEqual(parallel, expected)
        self.assertEqual([item["gameId"] for item, _ in parallel], ["public-0-0", "public-0-1", "public-1-0", "public-1-1"])
        self.assertEqual([stamp for _, stamp in parallel], [(0, 0), (0, 1), (1, 0), (1, 1)])

    def test_confirmed_batch_resumes_after_parallel_worker_rejects_later_replay(self):
        self.add_rival_choice()
        match = {"id": "r3-c1-m1", "status": "complete", "games": [self.game]}
        package = self.replay.export((3, "snapshot"), ["burn", "uw"], match, self.game)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            good = root / "r3-c1-m1-g1.playmat-replay.zip"
            good.write_bytes(package)
            broken = root / "incomplete" / good.name
            broken.parent.mkdir()
            with ZipFile(good) as source, ZipFile(broken, "w") as target:
                for name in source.namelist():
                    if name != "events/1/0.json":
                        target.writestr(name, source.read(name))
            checkpoints = root / "round-3-checkpoints"
            checkpoints.mkdir()
            (checkpoints / "r3-c1-m1.json").write_text(json.dumps(match))
            tournament = Tournament(root)
            matches = _ArchivedMatches(tournament, {"round": 3, "trace_storage": "checkpoints-v1"},
                                       [_match_view(match)])
            jobs = []
            for serial, file in enumerate([good, broken, good]):
                read_match = partial(matches.__getitem__, 0)
                for game in range(2):
                    jobs.append(GameUpload(file, f"public-{serial}-{game}", {"winner": 0, "turns": 1, "startSeat": 0},
                                           ("burn", "uw"), read_match))

            confirmed = []

            def post(origin, route, payload, token):
                receipts = [{'gameId': item['gameId'], 'replayAvailable': True} for item in payload['replays']]
                confirmed.extend(item['gameId'] for item in receipts)
                return {'replays': receipts}

            public = {"version": 2, "rounds": [{"versions": []}],
                      "bots": [{"id": "burn", "name": "Burn"}, {"id": "uw", "name": "UW"}]}
            with patch("solving_mtg.upload.MAX_REPLAY_WORKERS", 2), patch("solving_mtg.upload._post", side_effect=post):
                args = (tournament, jobs, public, "fixture-policy", "https://example.invalid", "test-tournament", lambda: "test")
                with self.assertRaisesRegex(ValueError, "bloque de replay para el evaluador"):
                    _upload_replays(*args, batch_size=2)
                self.assertEqual(confirmed, ["public-0-0", "public-0-1"])
                broken.write_bytes(package)
                self.assertEqual(_upload_replays(*args, batch_size=2), 4)
                self.assertEqual(confirmed, [job.remote_id for job in jobs])

    def test_failed_worker_process_returns_a_resumable_preparation_error(self):
        # Exit only the spawned worker to reproduce a broken pool without consuming production inputs.
        job = GameUpload(Path("unused.zip"), "public", {}, ("burn", "uw"), partial(os._exit, 57))
        with self.assertRaisesRegex(ValueError, "Se interrumpió la preparación local"):
            list(_prepare_replays([(job, (1, 2))], {}, "fixture-policy", use_zstd=False, workers=2))
