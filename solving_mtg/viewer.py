"""Read-only localhost viewer for completed tournament games."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
from stat import S_ISDIR, S_ISREG
from threading import Lock
from urllib.parse import parse_qs, urlsplit

from .analytics import _at_seat, _decision, _hand_evidence, _main_deck, _sideboard_changes
from .league_engine import archived_engine
from .native_replay import NativeReplay, PortableReplay, _metadata
from .tournament import Tournament, deck_changes, rank_confrontations


DEFAULT_PORT = 8766
_ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/viewer.css": ("viewer.css", "text/css; charset=utf-8"),
    "/viewer.js": ("viewer.js", "text/javascript; charset=utf-8"),
}
_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; font-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
)


def _games(archive):
    for confrontation in archive["confrontations"]:
        bots = confrontation["bots"]
        for match in confrontation["matches"]:
            for game in match["games"]:
                yield bots, match, game


def _game_row(archive, bots, match, game):
    first = game.get("first", game.get("request", {}).get("first"))
    winner = game.get("winner")
    return {
        "id": game["id"], "match_id": match["id"], "round": archive["round"], "stage": archive["stage"],
        "game_number": game["game_number"], "turns": game.get("turns"),
        "winner": bots[winner] if winner in (0, 1) else None,
        "first": bots[first] if first in (0, 1) else None, "bots": list(bots),
    }


def _version_changes(before, after, field):
    def keyed(ruleset):
        if field == "card_groups":
            return {identity: {"id": identity, "cards": cards}
                    for identity, cards in ruleset.get(field, {}).items()}
        counts = {}
        result = {}
        for item in ruleset.get(field, []):
            identity = item.get("id") or item["archetype"]
            occurrence = counts.get(identity, 0)
            counts[identity] = occurrence + 1
            result[identity, occurrence] = item
        return result

    old = keyed(before or after)
    new = keyed(after)
    common = old.keys() & new.keys()
    return {
        "added": [item for key, item in new.items() if key not in old],
        "removed": [item for key, item in old.items() if key not in new],
        "changed": [{"before": old[key], "after": item} for key, item in new.items()
                    if key in common and old[key] != item],
        "reordered": field != "card_groups" and [key for key in old if key in common] != [key for key in new if key in common],
    }


def _ruleset_delta(before, after):
    fields = ["rules", "sideboard", "profiles"]
    if after.get("card_groups") or (before or {}).get("card_groups"):
        fields.append("card_groups")
    return {field: _version_changes(before, after, field) for field in fields}


def _confrontation_row(confrontation):
    score = confrontation["score"]
    bots = confrontation["bots"]
    winner = score["winner"]
    return {"bots": bots, "winner": bots[winner] if type(winner) is int and 0 <= winner < len(bots) else None,
            **{field: score[field] for field in ("wins", "draws", "completed", "expected", "percentages")}}


class _Archive:
    def __init__(self, path):
        self.path = Path(path)
        self.tournament_archive = Tournament(self.path)
        self._lock = Lock()
        self._catalog = {}
        self._cached_key = None
        self._cached_round = None

    def _round_path(self, number):
        return self.path / f"round-{number}.json"

    def _signature(self, number):
        try:
            metadata = self._round_path(number).stat()
        except FileNotFoundError:
            return None
        return metadata.st_dev, metadata.st_ino, metadata.st_size, metadata.st_mtime_ns

    def _closed_round(self, number, signature):
        if signature is None:
            return None
        key = (number, signature)
        if key == self._cached_key:
            return self._cached_round
        self._cached_round = None
        self._cached_key = None
        try:
            with self._round_path(number).open(encoding="utf-8") as handle:
                archive = json.load(handle)
        except FileNotFoundError:
            return None
        if archive.get("status") != "closed":
            return None
        self._cached_key = key
        self._cached_round = archive
        return archive

    def _round_summaries(self):
        for number in self.tournament_archive.round_numbers():
            signature = self._signature(number)
            cached = self._catalog.get(number)
            if cached is None or cached[0] != signature:
                archive = self._closed_round(number, signature)
                summary = None if archive is None else {
                    "round": archive["round"], "stage": archive["stage"], "rulesets": archive.get("rulesets", {}),
                    "base_policy": archive.get("settings", {}).get("base_policy"),
                    "engine_version": archive.get("settings", {}).get("engine_version"),
                    "decks": archive.get("settings", {}).get("decks", {}),
                    "confrontations": [_confrontation_row(item) for item in archive["confrontations"] if "score" in item],
                    "standings": (rank_confrontations({bot for item in archive["confrontations"] for bot in item["bots"]},
                                                      archive["confrontations"])
                                  if archive["confrontations"] and all(item.get("score", {}).get("status") == "complete"
                                                                      for item in archive["confrontations"]) else []),
                    "games": [_game_row(archive, bots, match, game) for bots, match, game in _games(archive)],
                }
                cached = self._catalog[number] = (signature, summary)
            if cached[1] is not None:
                yield cached[1]

    def catalog(self):
        with self._lock:
            return {"games": [game for summary in reversed(list(self._round_summaries())) for game in summary["games"]]}

    def tournament(self):
        with self._lock:
            history = []
            previous = {}
            previous_decks = {}
            policies = set()
            latest = None
            for summary in self._round_summaries():
                latest = summary
                current = summary["rulesets"]
                decks = summary["decks"]
                if summary["base_policy"]:
                    policies.add(summary["base_policy"])
                history.append({
                    "round": summary["round"], "stage": summary["stage"], "confrontations": summary["confrontations"],
                    "engine_version": summary["engine_version"],
                    "bots": [{"bot": bot, "ruleset": ruleset, "previous_version": previous.get(bot, {}).get("version"),
                              "delta": _ruleset_delta(previous.get(bot), ruleset),
                              **({"deck": decks[bot], "deck_changes": deck_changes(previous_decks.get(bot, decks[bot]),
                                                                                       decks[bot])} if bot in decks else {})}
                             for bot, ruleset in current.items()],
                })
                previous.update(current)
                previous_decks.update(decks)
            result = {"rounds": history, "base_policy": next(iter(policies)) if len(policies) == 1 else None}
            try:
                config = self.tournament_archive.settings()
            except FileNotFoundError:
                config = {}  # Standalone legacy archives do not have metadata.
            if config.get("open_ended"):
                result.update(
                    name=config.get("name"), open_ended=True, finished_after_round=config.get("finished_after_round"),
                    next_round=self.tournament_archive.next_round_number(),
                    standings_round=latest["round"] if latest else None, standings=latest["standings"] if latest else [],
                )
            return result

    def detail(self, number, bot, game_id):
        with self._lock:
            archive = self._closed_round(number, self._signature(number))
            if archive is None:
                return None
            selected = self._selected_game(archive, game_id, bot)
            if selected is None:
                return None
            bots, match, game = selected
            seat = bots.index(bot)
            initial_main = _main_deck(match["games"][0], seat)
            return {
                "game": _game_row(archive, bots, match, game),
                "hand": _hand_evidence(_at_seat(game.get("hands"), seat)),
                "sideboard_changes": _sideboard_changes(game, initial_main, seat),
                "decisions": [_decision(item) for item in game.get("decisions", []) if item.get("seat") == seat],
            }

    def _selected_game(self, archive, game_id, bot):
        for bots, summary, listed_game in _games(archive):
            if listed_game["id"] == game_id and (bot is None or bot in bots):
                match = self.tournament_archive.archived_match(archive, summary)
                return bots, match, next(game for game in match["games"] if game["id"] == game_id)
        return None

    def replay_input(self, number, bot, game_id, *, include_policy=False):
        with self._lock:
            signature = self._signature(number)
            archive = self._closed_round(number, signature)
            if archive is None:
                return None
            selected = self._selected_game(archive, game_id, bot)
            if selected is None or selected[2].get("status") != "complete":
                return None
            bots, match, game = selected
            match_view = {"id": match["id"], "stage": archive["stage"],
                          "engine_version": archive.get("settings", {}).get("engine_version")}
            result = ((number, signature), bots, match_view, game)
            return (*result, archive.get("settings", {}).get("base_policy")) if include_policy else result

    def saved_replay(self, number, bots, match, game):
        game_id = game["id"]
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,96}", game_id):
            raise ValueError("El juego archivado tiene un identificador inválido.")
        directory = self.path / "replays"
        path = directory / f"{game_id}.playmat-replay.zip"
        try:
            if not S_ISDIR(directory.lstat().st_mode) or not S_ISREG(path.lstat().st_mode):
                raise ValueError("Ruta de replay guardado inválida.")
        except FileNotFoundError:
            return None

        bundle = PortableReplay(path)
        expected = _metadata(number, bots, match, game)
        rulesets = [{**ruleset, "bot": bot} for bot, ruleset in zip(bots, game["request"]["rulesets"], strict=True)]
        if bundle.game != expected or bundle.manifest.get("rulesets") != rulesets:
            raise ValueError("El replay guardado no coincide con el juego archivado.")
        return bundle


def _detail_params(query, *, pagination=False, require_bot=True):
    values = parse_qs(query, keep_blank_values=True, strict_parsing=True, max_num_fields=5 if pagination else 3)
    required = {"round", "id", "bot"} if require_bot else {"round", "id"}
    allowed = {"round", "id", "bot"} | ({"start", "limit"} if pagination else set())
    if not required <= values.keys() <= allowed or any(len(items) != 1 or not items[0] for items in values.values()):
        raise ValueError("Se requieren round, bot e id." if require_bot else "Se requieren round e id.")
    if not re.fullmatch(r"[1-9][0-9]{0,17}", values["round"][0]):
        raise ValueError("La ronda debe ser un número entero positivo.")
    detail = int(values["round"][0]), values.get("bot", [None])[0], values["id"][0]
    if not pagination:
        return detail
    numbers = [values.get("start", ["0"])[0], values.get("limit", ["40"])[0]]
    if any(not number.isascii() or not number.isdecimal() or len(number) > 6 for number in numbers):
        raise ValueError("Paginación de replay inválida.")
    start, limit = map(int, numbers)
    if not 1 <= limit <= 100:
        raise ValueError("Paginación de replay inválida.")
    return *detail, start, limit


def create_server(path, *, port=DEFAULT_PORT, assets_dir=None, native_replay=None, replay_archive=None):
    archive = _Archive(path)
    replay = NativeReplay(archived_engine_factory=lambda revision: archived_engine(
        archive.tournament_archive, revision, timeout=120)) if native_replay is None else native_replay
    imported = PortableReplay(replay_archive) if replay_archive is not None else None
    assets = Path(assets_dir) if assets_dir is not None else Path(__file__).with_name("viewer_assets")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, _format, *_args):
            pass

        def _send(self, status, body, content_type, *, filename=None):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Security-Policy", _CSP)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            if filename:
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _json(self, status, payload):
            body = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
            self._send(status, body, "application/json; charset=utf-8")

        def do_GET(self):
            hosts = self.headers.get_all("Host", [])
            port = self.server.server_port
            allowed_hosts = {"127.0.0.1", "localhost", f"127.0.0.1:{port}", f"localhost:{port}"}
            if len(hosts) != 1 or hosts[0].lower() not in allowed_hosts:
                self._json(403, {"error": "El visor solo acepta conexiones locales."})
                return
            try:
                target = urlsplit(self.path)
                if target.scheme or target.netloc or target.fragment:
                    raise ValueError("invalid request target")
                if target.path == "/api/games" and not target.query:
                    self._json(200, {"games": [imported.game]} if imported is not None else archive.catalog())
                elif target.path == "/api/tournament" and not target.query:
                    self._json(200, {"rounds": [], "base_policy": None} if imported is not None else archive.tournament())
                elif target.path == "/api/game":
                    detail = archive.detail(*_detail_params(target.query))
                    if detail is None:
                        self._json(404, {"error": "No se encontró un juego cerrado para ese asiento."})
                    else:
                        self._json(200, detail)
                elif target.path == "/api/native-replay":
                    number, bot, game_id, start, limit = _detail_params(target.query, pagination=True, require_bot=False)
                    if imported is not None:
                        if self._matches_import(number, bot, game_id):
                            if bot is None:
                                local = archive.replay_input(number, None, game_id, include_policy=True)
                                self._json(200, imported.evaluator_page(start, limit, game=local[3] if local else None,
                                                                        base_policy=local[4] if local else None))
                            else:
                                self._json(200, imported.page(bot, start, limit))
                        else:
                            self._json(404, {"error": "El juego no está en el replay importado."})
                    else:
                        selected = archive.replay_input(number, bot, game_id, include_policy=bot is None)
                        if selected is None:
                            self._json(404, {"error": "No se encontró un juego cerrado con esa selección."})
                        else:
                            stored = archive.saved_replay(number, *selected[1:4])
                            if bot is None:
                                page = (stored.evaluator_page(start, limit, game=selected[3], base_policy=selected[4])
                                        if stored else replay.evaluator_page(*selected[:4], start, limit,
                                                                             base_policy=selected[4]))
                            else:
                                page = stored.page(bot, start, limit) if stored else replay.page(*selected, bot, start, limit)
                            self._json(200, page)
                elif target.path == "/api/native-replay/export":
                    number, bot, game_id = _detail_params(target.query, require_bot=False)
                    if imported is not None:
                        package = imported.path.read_bytes() if self._matches_import(number, bot, game_id) else None
                    else:
                        selected = archive.replay_input(number, bot, game_id, include_policy=True)
                        package = None
                        if selected is not None:
                            stored = archive.saved_replay(number, *selected[1:4])
                            package = stored.path.read_bytes() if stored else replay.export(*selected[:4], base_policy=selected[4])
                    if package is None:
                        self._json(404, {"error": "No se encontró ese replay."})
                    else:
                        safe_name = re.sub(r"[^a-zA-Z0-9_-]", "-", game_id)[:96]
                        self._send(200, package, "application/zip", filename=f"{safe_name}.playmat-replay.zip")
                elif target.path in _ASSETS and (target.path == "/" or not target.query):
                    filename, content_type = _ASSETS[target.path]
                    self._send(200, (assets / filename).read_bytes(), content_type)
                else:
                    self._json(404, {"error": "Recurso no encontrado."})
            except FileNotFoundError:
                self._json(404, {"error": "Recurso no encontrado."})
            except (OSError, json.JSONDecodeError, KeyError, TypeError):
                self._json(500, {"error": "No se pudo leer el archivo del visor."})
            except ValueError as error:
                self._json(400, {"error": str(error)})

        def _matches_import(self, number, bot, game_id):
            game = imported.game
            return game["round"] == number and game["id"] == game_id and (bot is None or bot in game["bots"])

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def serve_viewer(path, *, port=DEFAULT_PORT, replay_archive=None, native_replay=None):
    with create_server(path, port=port, replay_archive=replay_archive, native_replay=native_replay) as server:
        print(f"Visor local disponible en http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
