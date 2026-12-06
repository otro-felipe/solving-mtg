"""Package native Playmat timelines from a live simulation or an archived game."""

from contextlib import closing
from html import escape
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

try:
    import compression.zstd  # Verify that this Python build includes the optional stdlib codec.
    from zipfile import ZIP_ZSTANDARD
except ImportError:
    ZIP_ZSTANDARD = None

from .analytics import _choice_context, _selection_context, _stack_with_targets, _visible_option
from .engine import Engine, ROOT
from .tournament import DEFAULT_PRACTICE_ROUNDS

FORMAT = "solving-mtg.playmat-replay"
CHUNK = 40
MAX_FRAMES = 20_000
MAX_MANIFEST = 1024 * 1024
MAX_EVENT_PAGE = 32 * 1024 * 1024
MAX_EVALUATION_PAGE = 4 * 1024 * 1024


def _exporter():
    binary = ROOT / ".build/replay-native/solving-engine"
    if not binary.is_file():
        raise ValueError("Compila el exportador con scripts/build-engine.sh ~/Desktop/mtg-trainer/playmat --replay")
    return Engine(binary, timeout=120)


def _choice(picked, *, legacy=False):
    if picked.get("player"):
        return "Rival" if picked["player"] == "opponent" else "Jugador propio"
    mode = picked.get("mode")
    if not legacy and isinstance(mode, dict) and isinstance(mode.get("text"), str) and mode["text"]:
        return mode["text"]
    value = picked.get("value")
    if not legacy and isinstance(value, str) and value:
        return value
    return picked.get("card") or {
        "pass": "Pasar", "done": "Terminar", "keep": "Conservar mano", "decline": "Declinar",
        "mulligan": "Tomar mulligan",
    }.get(picked.get("type"), picked.get("type") or "Decisión")


def _explanation(decision, seat, bots, rules):
    actor = decision["seat"]
    own = actor == seat
    if not own and decision.get("decision") in {"mulligan", "bottom", "cards", "choice", "yes_no"}:
        return None
    rule_id = decision.get("rule_id")
    rule = rules[actor].get(rule_id, {})
    excluded = [rules[actor].get(item, {"id": item}) for item in decision.get("excluded_by", [])]
    return {
        "id": decision["id"], "actor": bots[actor], "kind": decision.get("decision"),
        "selected": _choice(decision.get("chosen") or {}) if own else None,
        "source": "ruleset" if rule_id else "fallback" if decision.get("fallback") else "engine",
        "rule_id": rule_id, "title": rule.get("title"), "explanation": rule.get("explanation"),
        "excluded": [item.get("title", item["id"]) for item in excluded],
    }


def _decision_log(decision, time):
    label = decision["title"] or decision["rule_id"]
    parts = [decision["actor"], decision["selected"], label,
             *(f"Reservó: {rule}" for rule in decision["excluded"]), decision["explanation"]]
    return {"username": decision["actor"], "message": escape(" · ".join(filter(None, parts))), "time": time}


def _fields(record, keys):
    return {key: record[key] for key in keys if key in record and type(record[key]) in (str, int, bool, type(None))}


def _evaluator_note(note, seat, ruleset, decision=None, *, base_policy=None):
    note = {**note, "actor_seat": seat}
    source = note.get("source")
    kind = {"ruleset": "rule", "fallback": "base_policy"}.get(source, "engine")
    if decision is not None:
        if decision.get("overridden"):
            kind = "override"
        elif decision.get("guarded"):
            kind = "guard"
    note["provenance"] = {
        "kind": kind, "policy": base_policy if kind in ("base_policy", "guard") else None,
        "ruleset_id": ruleset.get("id"), "ruleset_version": ruleset.get("version"),
    }
    if decision is None:
        return note
    observation = decision.get("observation") or {}
    context = _fields(decision, ("turn", "step", "guarded", "overridden"))
    context.update(_fields(observation, ("source_card", "your_turn", "on_play", "own_life", "opponent_life",
                                         "own_mana_pool", "opponent_hand_count", "lands_in_hand", "mulligans",
                                         "revolt", "remaining_mana_cost", "announcing_x")))
    if (choice := _choice_context(observation.get("choice_context"))) is not None:
        context["choice_context"] = choice
    if (selection := _selection_context(observation.get("selection"))) is not None:
        context["selection"] = selection
    if (stack := _stack_with_targets(observation.get("stack"))):
        context["stack"] = stack
    chosen = _visible_option(decision.get("chosen") or {})
    options = [_visible_option(item) for item in decision.get("options", [])]
    preference = decision.get("preference")
    if isinstance(preference, dict):
        preference = _fields(preference, ("rank", "card_group", "group_position", "next_option_id"))
        if preference:
            note["preference"] = preference
    return {
        **note, "selected": _choice(chosen), "chosen": chosen, "options": options, "context": context,
        "opponent_profile": {
            "archetype": observation.get("opponent_archetype"), "basis": observation.get("archetype_basis"),
            "evidence": [card for card in observation.get("archetype_evidence", []) if isinstance(card, str)],
        },
    }


def _json_write(archive, name, value, maximum, *, compression=None):
    encoded = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    if len(encoded) > maximum:
        raise ValueError("Un bloque de replay supera el tamaño admitido.")
    archive.writestr(name, encoded, compress_type=compression)


def _metadata(round_number, bots, match, game):
    winner = bots[game["winner"]] if game["winner"] in (0, 1) else None
    stage = match.get("stage") or ("final" if round_number == DEFAULT_PRACTICE_ROUNDS + 1 else "practice")
    return {
        "id": game["id"], "match_id": match["id"], "round": round_number,
        "stage": stage, "game_number": game["game_number"],
        "turns": game["turns"], "winner": winner, "bots": bots,
        "first": bots[game["first"]] if game["first"] in (0, 1) else None,
    }


def _capture_request(request, bots, game_id):
    return {**request, "native_replay": True, "native_replay_names": bots, "native_replay_id": game_id}


def record_replay(engine, request, *, path, round_number, match_id, game_id, bots, base_policy, stage=None):
    """Run once and atomically save the native replay for a complete game."""
    prefix = f"{match_id}-g"
    suffix = game_id.removeprefix(prefix)
    if not game_id.startswith(prefix) or not suffix.isascii() or not suffix.isdecimal() or int(suffix) < 1:
        raise ValueError("El ID del juego no coincide con el ID de la partida.")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with TemporaryDirectory(prefix=".replay-", dir=path.parent) as scratch:
        directory = Path(scratch)
        result = None
        count = 0
        with (directory / "frames.jsonl").open("w+b") as spool:
            stream = getattr(engine, "stream_replay_lines", engine.stream_replay)
            with closing(stream(_capture_request({**request, "trace": True}, bots, game_id))) as messages:
                for message in messages:
                    if not isinstance(message, bytes):
                        if "native_frame" not in message:
                            result = message
                            break
                        message = json.dumps({"native_frame": message["native_frame"]}, ensure_ascii=False,
                                             allow_nan=False, separators=(",", ":")).encode()
                    if count >= MAX_FRAMES:
                        raise ValueError("El motor produjo una secuencia de replay inválida.")
                    spool.write(message)
                    spool.write(b"\n")
                    count += 1
            if result is None:
                raise ValueError("La transmisión del motor terminó sin resultado.")
            spool.seek(0)
            complete = result.get("status") == "complete"
            frames = _recording_frames(spool, complete=complete)
            if not complete:
                for _ in frames:
                    pass
                return result
            if (result.get("native_replay") or {}).get("version") != 1:
                raise ValueError("El motor no produjo fotogramas de replay compatibles.")
            winner = result["winner"]
            if ((winner is not None and (type(winner) is not int or winner not in (0, 1)))
                    or type(result["turns"]) is not int or result["turns"] < 0):
                raise ValueError("El motor produjo un resultado de replay inválido.")
            game = {**result, "request": request, "id": game_id, "game_number": int(suffix), "first": request["first"]}
            staging = directory / "game.zip"
            _write_bundle(staging, frames, round_number, bots, {"id": match_id, "stage": stage}, game,
                          base_policy=base_policy, strict_decisions=True, compact=True)
        PortableReplay(staging)
        staging.chmod(0o600)
        with staging.open("rb") as package:
            os.fsync(package.fileno())
        staging.replace(path)
    return result


def _recording_frames(spool, *, complete):
    first_kind = last_kind = None
    for expected_cursor, line in enumerate(spool):
        message = json.loads(line)
        frame = message.get("native_frame") if isinstance(message, dict) else None
        if not isinstance(frame, dict) or type(frame.get("cursor")) is not int or frame["cursor"] != expected_cursor:
            raise ValueError("El motor produjo una secuencia de replay inválida.")
        last_kind = frame.get("kind")
        if expected_cursor == 0:
            first_kind = last_kind
        yield frame
    if complete and (first_kind, last_kind) != ("opening", "final"):
        raise ValueError("El motor no produjo fotogramas de replay compatibles.")


class PortableReplay:
    """Read a versioned archive without extracting its members to disk."""

    def __init__(self, path):
        self.path = Path(path)
        try:
            with ZipFile(self.path) as archive:
                self.manifest = self._read(archive, "manifest.json", MAX_MANIFEST)
            manifest = self.manifest
            game = manifest["game"]
            bots = game["bots"]
            total = manifest["total"]
            if (manifest["format"] != FORMAT or manifest["version"] != 1 or manifest["page_size"] != CHUNK
                    or type(total) is not int or not 0 < total <= MAX_FRAMES
                    or len(bots) != 2 or len(set(bots)) != 2 or type(game["round"]) is not int
                    or game["round"] < 1):
                raise ValueError("Formato de replay incompatible.")
            self.game = game
        except (BadZipFile, KeyError, TypeError, OSError) as error:
            raise ValueError("No se pudo leer el archivo de replay.") from error

    @staticmethod
    def _read(archive, name, maximum):
        member = archive.getinfo(name)
        if member.file_size > maximum:
            raise ValueError("Un bloque de replay supera el tamaño admitido.")
        try:
            return json.loads(archive.read(member))
        except (NotImplementedError, RuntimeError) as error:
            if member.compress_type == 93:  # ZIP specification's compression method for Zstandard.
                raise ValueError("Este replay usa Zstandard. Ábrelo con Python 3.14 o posterior con soporte Zstandard.") from error
            raise

    def page(self, bot, start, limit):
        game = self.game
        if bot not in game["bots"]:
            raise ValueError("Asiento fuera del replay.")
        seat = game["bots"].index(bot)
        total = self.manifest["total"]
        end = min(start + limit, total)
        event_slice = []
        try:
            with ZipFile(self.path) as archive:
                for offset in range(start // CHUNK * CHUNK, end, CHUNK):
                    page = self._event_page(archive, seat, offset)
                    event_slice.extend(page[max(start - offset, 0):end - offset])
        except (BadZipFile, KeyError, TypeError, OSError) as error:
            raise ValueError("No se pudo leer el bloque de replay.") from error
        info = {**self._info(), "viewerName": bot}
        return {"info": info, "total": total, "start": start, "events": event_slice}

    def _event_page(self, archive, seat, offset):
        page = self._read(archive, f"events/{seat}/{offset}.json", MAX_EVENT_PAGE)
        if not isinstance(page, list) or len(page) != min(CHUNK, self.manifest["total"] - offset):
            raise ValueError("El bloque de replay está incompleto.")
        return page

    def _info(self):
        game = self.game
        winner = game["winner"]
        return {
            "gameId": game["id"], "matchId": game["match_id"], "gameNumber": game["game_number"],
            "deckType": "Pioneer", "gameType": "Two Player Duel", "winsNeeded": 2,
            "tableName": f"Solving MTG · {game['match_id']}",
            "players": [{"name": name} for name in game["bots"]],
            "turns": game["turns"], "winner": winner, "startPlayer": game["first"],
            "result": f"Player {winner} is the winner" if winner else "Draw",
            "rulesets": self.manifest["rulesets"],
        }

    def _trusted_trace(self, game):
        if game is None:
            return {}
        try:
            match = {"id": self.game["match_id"], "stage": self.game["stage"]}
            metadata = _metadata(self.game["round"], self.game["bots"], match, game)
            rulesets = [{**ruleset, "bot": bot} for bot, ruleset in zip(self.game["bots"], game["request"]["rulesets"], strict=True)]
            if metadata != self.game or rulesets != self.manifest["rulesets"]:
                return {}
            return {decision["id"]: decision for decision in game["decisions"]}
        except (KeyError, TypeError, ValueError):
            return {}

    def _evaluator_context(self, game, base_policy):
        stored = self.manifest.get("evaluation", {})
        trace = self._trusted_trace(game)
        return stored.get("version") == 1, trace, (base_policy if trace else None) or stored.get("base_policy")

    def _evaluator_blocks(self, start, end, *, has_stored, trace, base_policy):
        try:
            with ZipFile(self.path) as archive:
                for offset in range(start // CHUNK * CHUNK, end, CHUNK):
                    first, second = [self._event_page(archive, seat, offset) for seat in (0, 1)]
                    notes = (self._read(archive, f"evaluation/{offset}.json", MAX_EVALUATION_PAGE)
                             if has_stored else [None] * len(first))
                    if len(notes) != len(first):
                        raise ValueError("El bloque de anotaciones del replay está incompleto.")
                    events = []
                    complete = True
                    for index in range(max(start - offset, 0), min(end - offset, len(first))):
                        event, full_note = self._evaluator_event(first[index], second[index], notes[index], trace, base_policy)
                        events.append(event)
                        complete = complete and full_note
                    yield events, complete
        except (BadZipFile, KeyError, TypeError, OSError) as error:
            raise ValueError("No se pudo leer el bloque de replay para el evaluador.") from error

    def evaluator_pages(self, *, game=None, base_policy=None):
        """Stream evaluator pages while keeping one ZIP and one trusted trace open for the game."""
        has_stored, trace, base_policy = self._evaluator_context(game, base_policy)
        for events, _ in self._evaluator_blocks(0, self.manifest["total"], has_stored=has_stored,
                                                trace=trace, base_policy=base_policy):
            yield events

    def evaluator_page(self, start, limit, *, game=None, base_policy=None):
        total = self.manifest["total"]
        end = min(start + limit, total)
        has_stored, trace, base_policy = self._evaluator_context(game, base_policy)
        events = []
        complete = has_stored or bool(trace)
        for block, full_notes in self._evaluator_blocks(start, end, has_stored=has_stored,
                                                        trace=trace, base_policy=base_policy):
            events.extend(block)
            complete = complete and full_notes
        info = {**self._info(), "perspective": "evaluator", "basePolicy": base_policy,
                "annotationCoverage": "trace" if complete else "legacy"}
        return {"info": info, "total": total, "start": start, "events": events}

    def _evaluator_event(self, first, second, stored, trace, base_policy):
        cursor = first["cursor"]
        if second["cursor"] != cursor or second["t"] != first["t"]:
            raise ValueError("Las perspectivas del replay no comparten el mismo fotograma.")
        views = first["view"], second["view"]
        players = [view["myPlayerId"] for view in views]
        bots = self.game["bots"]
        if len(set(players)) != 2 or any(not any(item.get("playerId") == player and item.get("name") == bot
                                                for item in view.get("players", []))
                                         for player, bot, view in zip(players, bots, views, strict=True)):
            raise ValueError("El replay no identifica ambos asientos del evaluador.")
        hands = {player: view.get("myHand", {}) for player, view in zip(players, views, strict=True)}
        for player, bot in zip(players, bots, strict=True):
            hands.setdefault(bot, hands[player])
        event = {"cursor": cursor, "t": first["t"], "view": {**views[0], "watchedHands": hands}}
        actor_notes = [(seat, own["decision"]) for seat, own in enumerate((first, second))
                       if own.get("decision", {}).get("actor") == bots[seat]]
        if len(actor_notes) > 1:
            raise ValueError("El fotograma contiene más de una decisión de actor.")
        event["kind"] = first.get("kind") or ("decision" if actor_notes else "opening" if cursor == 0
                                               else "final" if cursor == self.manifest["total"] - 1 else "state")
        if not actor_notes:
            return event, True
        seat, note = actor_notes[0]
        if stored is not None and (stored.get("id"), stored.get("actor_seat")) != (note.get("id"), seat):
            raise ValueError("La anotación del evaluador no coincide con la decisión archivada.")
        decision = trace.get(note["id"])
        if decision is not None and not self._matches_annotation(decision, note, seat):
            decision = None
        if decision is not None:
            result = _evaluator_note(note, seat, self.manifest["rulesets"][seat], decision, base_policy=base_policy)
        elif stored is not None:
            result = stored
        else:
            result = _evaluator_note(note, seat, self.manifest["rulesets"][seat], base_policy=base_policy)
        event["decision"] = {**result, "actor_player_id": players[seat]}
        if result.get("selected") or result.get("rule_id"):
            event["log"] = _decision_log(result, event["t"])
        return event, decision is not None or stored is not None

    @staticmethod
    def _matches_annotation(decision, note, seat):
        picked = decision.get("chosen") or {}
        rule = decision.get("rule_id")
        source = "ruleset" if rule else "fallback" if decision.get("fallback") else "engine"
        return ((decision.get("seat"), decision.get("decision"), rule, source)
                == (seat, note.get("kind"), note.get("rule_id"), note.get("source"))
                and note.get("selected") in (_choice(picked), _choice(picked, legacy=True)))


class NativeReplay:
    """Build one reusable replay at a time and publish it after verification."""

    def __init__(self, engine_factory=_exporter, *, archived_engine_factory=None):
        self._engine = engine_factory
        self._archived_engine = archived_engine_factory
        self._lock = Lock()
        self._key = self._bundle = self._scratch = None

    def close(self):
        if self._scratch is not None:
            self._scratch.cleanup()
            self._scratch = None
            self._key = self._bundle = None

    def _load(self, revision, bots, match, game, *, base_policy=None):
        key = revision, game["id"]
        if self._key == key:
            return self._bundle
        if self._scratch is None:
            self._scratch = TemporaryDirectory(prefix="solving-mtg-native-")
        directory = Path(self._scratch.name)
        staging = directory / "staging.zip"
        result = None
        try:
            request = _capture_request(game["request"], bots, game["id"])
            archived = self._archived_engine(engine_revision) if self._archived_engine and (
                engine_revision := match.get("engine_version")
            ) else None
            with (archived or self._engine()) as engine, closing(engine.stream_replay(request)) as messages:
                def frames():
                    nonlocal result
                    for message in messages:
                        if "native_frame" not in message:
                            result = message
                            return
                        yield message["native_frame"]

                count = _write_bundle(staging, frames(), revision[0], bots, match, game, base_policy=base_policy)
            self._verify(result, game, count)
            current = directory / "verified.playmat-replay.zip"
            staging.replace(current)
            self._bundle = PortableReplay(current)
            self._key = key
            return self._bundle
        finally:
            staging.unlink(missing_ok=True)

    @staticmethod
    def _verify(result, game, count):
        if result is None or any(result.get(field) != game.get(field) for field in ("status", "winner", "turns")):
            raise ValueError("La reconstrucción difiere del resultado archivado.")
        if result.get("decisions") != game.get("decisions"):
            raise ValueError("La reconstrucción difiere de las decisiones archivadas.")
        if not count or (result.get("native_replay") or {}).get("version") != 1:
            raise ValueError("El motor no produjo fotogramas de replay compatibles.")

    @staticmethod
    def _append(frame, index, pages, bots, decisions, rules):
        views = frame.get("views", [])
        if frame.get("cursor") != index or len(views) != 2:
            raise ValueError("El motor produjo una secuencia de replay inválida.")
        decision = decisions.get(frame.get("decision_id"))
        evaluation = None
        for seat, view in enumerate(views):
            if (view.get("myPlayerId") == views[1 - seat].get("myPlayerId")
                or not any(player.get("playerId") == view.get("myPlayerId") and player.get("name") == bots[seat]
                           for player in view.get("players", []))):
                raise ValueError("La orientación de asiento de la reconstrucción difiere del archivo.")
            event = {"cursor": index, "t": frame["t"], "view": view}
            if frame.get("kind"):
                event["kind"] = frame["kind"]
            if decision and (note := _explanation(decision, seat, bots, rules)):
                event["decision"] = note
                if seat == decision["seat"]:
                    evaluation = note
                if note["rule_id"] or note["excluded"]:
                    event["log"] = _decision_log(note, frame["t"])
            pages[seat].append(event)
        return evaluation

    @staticmethod
    def _flush(archive, pages, evaluation, offset):
        for seat, page in enumerate(pages):
            _json_write(archive, f"events/{seat}/{offset}.json", page, MAX_EVENT_PAGE)
            page.clear()
        _json_write(archive, f"evaluation/{offset}.json", evaluation, MAX_EVALUATION_PAGE)
        evaluation.clear()

    def page(self, revision, bots, match, game, bot, start, limit):
        with self._lock:
            return self._load(revision, bots, match, game).page(bot, start, limit)

    def evaluator_page(self, revision, bots, match, game, start, limit, *, base_policy=None):
        with self._lock:
            return self._load(revision, bots, match, game, base_policy=base_policy).evaluator_page(
                start, limit, game=game, base_policy=base_policy)

    def export(self, revision, bots, match, game, *, base_policy=None):
        with self._lock:
            return self._load(revision, bots, match, game, base_policy=base_policy).path.read_bytes()


def _write_bundle(path, frames, round_number, bots, match, game, *, base_policy, strict_decisions=False, compact=False):
    rulesets = [{**ruleset, "bot": bot} for bot, ruleset in zip(bots, game["request"]["rulesets"], strict=True)]
    rules = [{rule["id"]: rule for rule in ruleset["rules"]} for ruleset in rulesets]
    decisions = {item["id"]: item for item in game["decisions"]}
    if strict_decisions and (len(decisions) != len(game["decisions"]) or any(
        type(key) is not int or key < 1 or type(row.get("seat")) is not int or row["seat"] not in (0, 1)
        for key, row in decisions.items()
    )):
        raise ValueError("El motor produjo un registro de decisiones inválido.")
    pages = [[], []]
    evaluation = []
    count = 0
    last_decision_id = 0
    compression, level = (ZIP_ZSTANDARD, 6) if compact and ZIP_ZSTANDARD is not None else (ZIP_DEFLATED, 3)
    with ZipFile(path, "w", compression=compression, compresslevel=level) as archive:
        for frame in frames:
            if count >= MAX_FRAMES:
                raise ValueError("El juego supera el máximo de fotogramas del replay.")
            decision_id = frame.get("decision_id")
            if strict_decisions and (frame.get("kind") == "decision" or decision_id is not None):
                if type(decision_id) is not int or decision_id <= last_decision_id or decision_id not in decisions:
                    raise ValueError("Un fotograma no coincide con una decisión del juego.")
                last_decision_id = decision_id
            note = NativeReplay._append(frame, count, pages, bots, decisions, rules)
            if note is not None:
                decision = decisions[note["id"]]
                seat = decision["seat"]
                note = _evaluator_note(note, seat, rulesets[seat], decision, base_policy=base_policy)
            evaluation.append(note)
            count += 1
            if count % CHUNK == 0:
                NativeReplay._flush(archive, pages, evaluation, count - CHUNK)
        if pages[0]:
            NativeReplay._flush(archive, pages, evaluation, count - len(pages[0]))
        _json_write(archive, "manifest.json", {
            "format": FORMAT, "version": 1, "page_size": CHUNK, "total": count,
            "game": _metadata(round_number, bots, match, game), "rulesets": rulesets,
            "evaluation": {"version": 1, "base_policy": base_policy},
        }, MAX_MANIFEST, compression=ZIP_DEFLATED)
    return count
