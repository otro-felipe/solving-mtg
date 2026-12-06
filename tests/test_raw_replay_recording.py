"""Behavior contract for retaining a trusted engine stream before replay serialization."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from solving_mtg.engine import Engine
from solving_mtg.native_replay import PortableReplay, record_replay


class RawReplay(unittest.TestCase):
    def setUp(self):
        self.views = [{"myPlayerId": f"P{seat}", "players": [
            {"playerId": "P0", "name": "Burn"}, {"playerId": "P1", "name": "Control"}],
            "myHand": {"card": {"name": name}}}
            for seat, name in enumerate(("Fuerza", "Víspera"))]
        self.frames = [{"cursor": index, "t": index * 250, "kind": kind, "views": self.views}
                       for index, kind in enumerate(("opening", "decision", "final"))]
        self.frames[1]["decision_id"] = 1
        self.result = {"turns": 1, "winner": 0, "status": "complete", "native_replay": {"version": 1},
                       "decisions": [{"id": 1, "seat": 0, "turn": 1, "decision": "priority",
                                      "chosen": {"type": "pass"}}]}
        self.choice_context = {"reason": "ward", "stage": "offer", "source_controller": "opponent",
                               "costs": [{"kind": "discard", "amount": 1}]}
        self.result["decisions"][0]["observation"] = {"source_card": "Graveyard Trespasser",
                                                         "choice_context": self.choice_context}
        self.request = {"first": 0, "seed": 1, "rulesets": [{"rules": []}, {"rules": []}]}

    def record(self, engine, path):
        return record_replay(engine, self.request, path=path, round_number=1, match_id="r1-c1-m1",
                             game_id="r1-c1-m1-g1", bots=["Burn", "Control"], base_policy="quick")

    def engine(self, *, raw):
        frames, result = self.frames, self.result
        class Legacy:
            def stream_replay(self, request):
                yield from ({"native_frame": frame} for frame in frames)
                yield result
        class Raw:
            def stream_replay(self, request):
                raise AssertionError("the engine supports raw streams")
            def stream_replay_lines(self, request):
                yield from (json.dumps({"native_frame": frame}, ensure_ascii=False, separators=(",", ":")).encode()
                            for frame in frames)
                yield result
        return Raw() if raw else Legacy()

    def test_raw_and_legacy_have_identical_results_and_zip_members(self):
        with TemporaryDirectory() as folder:
            raw, legacy = Path(folder) / "raw.zip", Path(folder) / "legacy.zip"
            self.assertEqual(self.record(self.engine(raw=True), raw), self.record(self.engine(raw=False), legacy))
            with ZipFile(raw) as actual, ZipFile(legacy) as expected:
                self.assertEqual(actual.namelist(), expected.namelist())
                for name in expected.namelist():
                    self.assertEqual(actual.read(name), expected.read(name), name)
            chosen = PortableReplay(raw).evaluator_page(1, 1)["events"][0]["decision"]["context"]
            self.assertEqual(chosen["choice_context"], self.choice_context)

    def test_wire_can_offer_raw_frames_without_changing_the_decoded_stream(self):
        frame = b'{"native_frame":{"cursor":0,"kind":"opening"}}'
        terminal = {"status": "complete"}

        class LineFixture(Engine):
            def _submit(self, request):
                if not request.get("native_replay_stream"):
                    raise AssertionError("must request a replay stream")
                self.lines = iter([frame, json.dumps(terminal).encode()])

            def _read_line(self, _):
                return next(self.lines)

        fixture = LineFixture()
        self.assertEqual(list(fixture.stream_replay_lines({})), [frame, terminal])
        self.assertEqual(list(fixture.stream_replay({})), [json.loads(frame), terminal])

    def test_bad_cursor_or_final_kind_never_replaces_previous_archive(self):
        original = deepcopy(self.frames)
        with TemporaryDirectory() as folder:
            path = Path(folder) / "game.zip"
            self.record(self.engine(raw=False), path)
            original_archive = path.read_bytes()
            for patch in ({"cursor": 99}, {"kind": "state"}):
                self.frames = deepcopy(original)
                self.frames[-1].update(patch)
                with self.assertRaises(ValueError):
                    self.record(self.engine(raw=True), path)
                self.assertEqual(path.read_bytes(), original_archive)
                self.assertEqual(list(path.parent.iterdir()), [path])

    def test_exhausted_work_never_writes_a_replay(self):
        self.result["status"] = "turn_limit"
        with TemporaryDirectory() as folder:
            path = Path(folder) / "game.zip"
            self.assertEqual(self.record(self.engine(raw=True), path)["status"], "turn_limit")
            self.assertEqual(list(path.parent.iterdir()), [])
