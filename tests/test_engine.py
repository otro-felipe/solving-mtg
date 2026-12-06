from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from solving_mtg.engine import Engine, PLAYMAT_REVISION


class EngineRuntimeTests(unittest.TestCase):
    def test_macos_mach_o_runs_directly_and_uses_its_revision_sidecar(self):
        with TemporaryDirectory() as directory:
            binary = Path(directory) / "solving-engine"
            contents = bytes.fromhex("cffaedfe") + b"arm64 fixture"
            binary.write_bytes(contents)
            revision = "a" * 40
            binary.with_suffix(".revision").write_text(revision + "\n")
            with patch("solving_mtg.engine.sys.platform", "darwin"), patch("solving_mtg.engine.subprocess.Popen") as spawn:
                engine = Engine(binary)
                self.assertEqual(engine.version(), f"playmat-rust@{revision}:{sha256(contents).hexdigest()}")
                engine.__enter__()
                self.assertEqual(spawn.call_args.args[0], [str(binary.resolve())])
                self.assertEqual(spawn.call_args.kwargs["env"], {})

    def test_docker_path_preserves_the_frozen_legacy_label_and_network_isolation(self):
        with TemporaryDirectory() as directory:
            binary = Path(directory) / "solving-engine"
            contents = b"\x7fELF Linux fixture"
            binary.write_bytes(contents)
            with patch("solving_mtg.engine.sys.platform", "darwin"), patch("solving_mtg.engine.subprocess.Popen") as spawn:
                engine = Engine(binary)
                self.assertEqual(engine.version(), f"playmat-rust@{PLAYMAT_REVISION}:{sha256(contents).hexdigest()}")
                engine.__enter__()
                command = spawn.call_args.args[0]
                self.assertEqual(command[:6], ["docker", "run", "--rm", "-i", "--network", "none"])
                self.assertTrue(command[7].endswith("dst=/solving-engine,readonly"))

    def test_missing_or_invalid_native_revision_does_not_mislabel_a_binary(self):
        with TemporaryDirectory() as directory:
            binary = Path(directory) / "solving-engine"
            binary.write_bytes(bytes.fromhex("cffaedfe"))
            with patch("solving_mtg.engine.sys.platform", "darwin"):
                self.assertTrue(Engine(binary).version().startswith("playmat-rust-native:"))
                binary.with_suffix(".revision").write_text("invalid-revision")
                with self.assertRaisesRegex(ValueError, "revisión"):
                    Engine(binary).version()

    def test_stream_gives_each_emitted_frame_an_idle_budget(self):
        engine = Engine(timeout=30)
        received = [{"native_frame": {}}, {"native_frame": {}}, {"status": "complete"}]
        encoded = [json.dumps(message).encode() for message in received]
        with patch.object(engine, "_submit"), patch.object(engine, "_read_line", side_effect=encoded) as read:
            with patch("solving_mtg.engine.time.monotonic", side_effect=[0, 12, 29, 45]):
                self.assertEqual(list(engine.stream_replay({})), received)
        self.assertEqual([call.args[0] for call in read.call_args_list], [42, 59, 75])
