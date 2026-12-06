import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch
import zipfile

from solving_mtg.native_replay import PortableReplay, record_replay


class ReplayCompression(TestCase):
    class Engine:
        def stream_replay(self, request):
            views = [{"myPlayerId": f"P{seat}", "myHand": {}, "players": [
                {"playerId": "P0", "name": "red"}, {"playerId": "P1", "name": "blue"},
            ]} for seat in range(2)]
            for cursor, kind in enumerate(("opening", "final")):
                yield {"native_frame": {"cursor": cursor, "t": cursor * 250, "kind": kind, "views": views}}
            yield {"status": "complete", "winner": 0, "turns": 1, "decisions": [], "native_replay": {"version": 1}}

    def record(self, path):
        return record_replay(self.Engine(), {"first": 0, "rulesets": [{"rules": []}, {"rules": []}]}, path=path,
                             round_number=1, match_id="r1-c1-m1", game_id="r1-c1-m1-g1", bots=["red", "blue"],
                             base_policy="playmat-rust-quick")

    @skipUnless(hasattr(zipfile, "ZIP_ZSTANDARD"), "The Python standard library cannot write ZIP Zstandard")
    def test_recorded_compact_and_legacy_formats_open_with_identical_events(self):
        with TemporaryDirectory() as directory:
            compact_path = Path(directory) / "compact.playmat-replay.zip"
            legacy_path = Path(directory) / "legacy.playmat-replay.zip"
            compact_result = self.record(compact_path)
            with patch("solving_mtg.native_replay.ZIP_ZSTANDARD", None, create=True):
                legacy_result = self.record(legacy_path)
            self.assertEqual(compact_result, legacy_result)
            with zipfile.ZipFile(compact_path) as compact, zipfile.ZipFile(legacy_path) as legacy:
                self.assertEqual(compact.namelist(), legacy.namelist())
                self.assertEqual(compact.getinfo("manifest.json").compress_type, zipfile.ZIP_DEFLATED)
                self.assertEqual(compact.getinfo("events/0/0.json").compress_type, zipfile.ZIP_ZSTANDARD)
                self.assertEqual(legacy.getinfo("events/0/0.json").compress_type, zipfile.ZIP_DEFLATED)
                for name in compact.namelist():
                    self.assertEqual(compact.read(name), legacy.read(name), name)
            compact = PortableReplay(compact_path)
            legacy = PortableReplay(legacy_path)
            self.assertEqual(compact.evaluator_page(0, 40), legacy.evaluator_page(0, 40))
            self.assertEqual(compact.page("blue", 1, 1), legacy.page("blue", 1, 1))

    @skipUnless(hasattr(zipfile, "ZIP_ZSTANDARD"), "The Python standard library cannot write a fixture requiring Zstandard")
    def test_older_runtime_can_read_the_manifest_and_get_a_version_hint_for_the_blocks(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "compact.playmat-replay.zip"
            self.record(path)
            with zipfile.ZipFile(path) as archive:
                self.assertEqual(json.loads(archive.read("manifest.json"))["version"], 1)
            original = zipfile.ZipFile.read

            def read_as_older_runtime(archive, member):
                if isinstance(member, zipfile.ZipInfo) and member.compress_type == zipfile.ZIP_ZSTANDARD:
                    raise NotImplementedError("That compression method is not supported")
                return original(archive, member)

            with patch.object(zipfile.ZipFile, "read", read_as_older_runtime):
                replay = PortableReplay(path)
                with self.assertRaisesRegex(ValueError, r"Python 3\.14"):
                    replay.evaluator_page(0, 40)
