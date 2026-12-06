import hashlib
import json
import os
import re
import selectors
import subprocess
import sys
import time
from contextlib import ExitStack, closing
from pathlib import Path
from threading import Lock, local


ROOT = Path(__file__).resolve().parents[1]
IMAGE = "rust:1.94-slim-bookworm"
PLAYMAT_REVISION = "4f05857d4e2fcb73baab2acab888f1e1885e6b80"
MACH_O_MAGIC = frozenset(bytes.fromhex(value) for value in (
    "feedface", "cefaedfe", "feedfacf", "cffaedfe",
    "cafebabe", "bebafeca", "cafebabf", "bfbafeca",
))


class Engine:
    def __init__(self, binary=ROOT / ".build" / "solving-engine", timeout=30, max_response_bytes=32 * 1024 * 1024):
        self.binary = Path(binary).resolve()
        self.timeout = timeout
        self.max_response_bytes = max_response_bytes

    def __enter__(self):
        if not self.binary.is_file():
            raise ValueError("Falta compilar el motor con scripts/build-engine.sh")
        native = self._is_native()
        command = [str(self.binary)] if native else [
            "docker", "run", "--rm", "-i", "--network", "none",
            "--mount", f"type=bind,src={self.binary},dst=/solving-engine,readonly",
            IMAGE, "/solving-engine",
        ]
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0,
                                        env={} if native else None)
        self.buffer = bytearray()
        return self

    def _is_native(self):
        if sys.platform != "darwin":
            return False
        with self.binary.open("rb") as binary:
            return binary.read(4) in MACH_O_MAGIC

    def version(self):
        if not self.binary.is_file():
            raise ValueError("Falta compilar el motor con scripts/build-engine.sh")
        with self.binary.open("rb") as binary:
            fingerprint = hashlib.file_digest(binary, "sha256").hexdigest()
        sidecar = self.binary.with_suffix(".revision")
        if sidecar.is_file():
            revision = sidecar.read_text(encoding="ascii").strip().lower()
            if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", revision):
                raise ValueError("El archivo de revisión del motor debe contener el SHA completo")
            return f"playmat-rust@{revision}:{fingerprint}"
        if self._is_native():
            return f"playmat-rust-native:{fingerprint}"
        return f"playmat-rust@{PLAYMAT_REVISION}:{fingerprint}"

    def __exit__(self, *_):
        self.process.stdin.close()
        self.process.stdout.close()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()

    def __call__(self, request):
        self._submit(request)
        return self._read_message(time.monotonic() + self.timeout)

    def stream_replay(self, request):
        with closing(self.stream_replay_lines(request)) as messages:
            for message in messages:
                yield self._decode_message(message) if isinstance(message, bytes) else message

    def stream_replay_lines(self, request):
        """Yield raw native frame lines, followed by the decoded result."""
        self._submit({**request, "native_replay_stream": True})
        hard_deadline = time.monotonic() + 10 * self.timeout
        while True:
            now = time.monotonic()
            if now >= hard_deadline:
                raise ValueError("El motor alcanzó el límite total de captura del juego")
            line = self._read_line(min(hard_deadline, now + self.timeout))
            # Rust's StreamFrame is a compact JSON object with this single key.
            if line.startswith(b'{"native_frame":'):
                yield line
            else:
                message = self._decode_message(line)
                yield message
                if "native_frame" not in message:
                    return

    def _submit(self, request):
        self.process.stdin.write(json.dumps(request, allow_nan=False).encode() + b"\n")

    def _read_message(self, deadline):
        return self._decode_message(self._read_line(deadline))

    def _read_line(self, deadline):
        newline = self.buffer.find(b"\n")
        with selectors.DefaultSelector() as selector:
            selector.register(self.process.stdout, selectors.EVENT_READ)
            while newline < 0:
                if time.monotonic() >= deadline or not selector.select(max(0, deadline - time.monotonic())):
                    raise ValueError("El motor alcanzó el límite de tiempo por juego")
                chunk = os.read(self.process.stdout.fileno(), 65536)
                if not chunk:
                    raise ValueError("El motor se cerró antes de responder")
                prior_size = len(self.buffer)
                self.buffer.extend(chunk)
                newline = self.buffer.find(b"\n", prior_size)
                if len(self.buffer) > self.max_response_bytes:
                    raise ValueError("La traza del juego superó el límite de respuesta")
        line = bytes(self.buffer[:newline])
        del self.buffer[:newline + 1]
        return line

    @staticmethod
    def _decode_message(line):
        result = json.loads(line)
        if not isinstance(result, dict):
            raise ValueError("Respuesta de motor inválida")
        return result


class EnginePool:
    """Keep one engine process per tournament worker."""

    def __init__(self, factory=Engine):
        self.factory = factory
        self.contexts = ExitStack()
        self.worker = local()
        self.lock = Lock()

    def __enter__(self):
        return self

    def __exit__(self, *error):
        return self.contexts.__exit__(*error)

    def version(self):
        return self.factory().version()

    def _engine(self):
        if not hasattr(self.worker, "engine"):
            with self.lock:
                lease = self.contexts.enter_context(ExitStack())
                self.worker.engine = lease.enter_context(self.factory())
                self.worker.lease = lease
        return self.worker.engine

    def _discard(self):
        lease = self.worker.lease
        del self.worker.engine, self.worker.lease
        lease.close()

    def __call__(self, request):
        engine = self._engine()
        try:
            return engine(request)
        except (OSError, ValueError):
            self._discard()
            raise

    def stream_replay(self, request):
        yield from self._stream_replay(request, "stream_replay")

    def stream_replay_lines(self, request):
        yield from self._stream_replay(request, "stream_replay_lines")

    def _stream_replay(self, request, method):
        engine = self._engine()
        stream = getattr(engine, method, engine.stream_replay)
        complete = False
        try:
            with closing(stream(request)) as messages:
                for message in messages:
                    complete = not isinstance(message, bytes) and "native_frame" not in message
                    yield message
                    if complete:
                        return
            raise ValueError("La transmisión del motor terminó sin resultado.")
        finally:
            if not complete:
                self._discard()
