"""Publish a finished local tournament without transmitting its simulation inputs."""

import base64
from collections import Counter, defaultdict, deque
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from contextlib import closing
from dataclasses import dataclass
import fcntl
from functools import partial
import gzip
import hashlib
from itertools import groupby, islice
import json
from multiprocessing import get_context
import os
from pathlib import Path
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import NAMESPACE_URL, UUID, uuid5

from .league_evidence import _exposed_cards
from .native_replay import PortableReplay


DEFAULT_SERVER = "https://mtg.eigen.cl"
UPLOAD_TOKEN = "PLAYMAT_UPLOAD_TOKEN"
API = "/api/playtesting/bot-tournaments"
MAX_REPLAY_BYTES = 16 * 1024 * 1024
MAX_RESULTS_BYTES = 8 * 1024 * 1024
MAX_REPLAY_WORKERS = 4
PAGE_RAW_BYTES = 12 * 1024 * 1024


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _origin(value):
    origin = urlsplit(value)
    if (not origin.hostname or origin.username is not None or origin.password is not None
            or origin.path not in ("", "/") or origin.query or origin.fragment
            or (origin.scheme != "https"
                and not (origin.scheme == "http" and origin.hostname in ("localhost", "127.0.0.1", "::1")))):
        raise ValueError("Indica un origen HTTPS de Playmat o una dirección local de prueba.")
    return f"{origin.scheme}://{origin.netloc}"


def _json_bytes(payload):
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def _post(origin, path, payload, token):
    body = _json_bytes(payload)
    limit = MAX_RESULTS_BYTES if path == API + "/import" else MAX_REPLAY_BYTES
    if len(body) > limit:
        raise ValueError("El paquete excede el límite de carga de Playmat.")
    for attempt in range(5):
        request = Request(origin + path, data=body, method="POST", headers={
            "Content-Type": "application/json", "Accept": "application/json",
            "Authorization": "Bearer " + token(),
        })
        retry_seconds = 1.5 * (attempt + 1)
        try:
            with build_opener(_NoRedirect()).open(request, timeout=55) as response:
                document = json.loads(response.read(1024 * 1024))
            if not isinstance(document, dict):
                raise ValueError("Playmat devolvió una respuesta inesperada.")
            return document
        except HTTPError as error:
            status = error.code
            retry_after = error.headers.get("Retry-After", "")
            if retry_after.isascii() and retry_after.isdecimal() and len(retry_after) <= 3:
                retry_seconds = max(retry_seconds, min(30, int(retry_after)))
            error.close()
            if status not in (408, 429, 500, 502, 503, 504) or attempt == 4:
                if status in (401, 403):
                    raise ValueError("La cuenta debe autorizar biblioteca y administración de torneos en Playmat.") from None
                if status == 409:
                    raise ValueError("La carga entra en conflicto con una versión ya publicada o con un bot de tu cuenta.") from None
                raise ValueError(f"Playmat rechazó la carga (HTTP {status}).") from None
        except (TimeoutError, URLError):
            if attempt == 4:
                raise ValueError("No se pudo conectar con Playmat. Puedes reintentar la misma carga.") from None
        time.sleep(retry_seconds)


@dataclass(frozen=True)
class GameUpload:
    file: Path
    remote_id: str
    expected: dict
    bots: tuple[str, str]
    read_match: Callable[[], dict] | None = None


def _local_identity(config, rounds):
    stored = config.get("local_id")
    if stored:
        try:
            return UUID(stored)
        except (TypeError, ValueError, AttributeError):
            raise ValueError("El identificador local del torneo es inválido.") from None
    # Legacy runs lack an ID. The finished result's own content remains stable if moved.
    digest = hashlib.sha256(_json_bytes([config["engine_version"], rounds])).hexdigest()
    return uuid5(NAMESPACE_URL, "solving-mtg:legacy-finished-tournament:" + digest)


def _deck_rows(deck, zone):
    return [{'name': name, 'count': count} for name, count in sorted(deck.get(zone, {}).items())]


def _deck_snapshot(deck):
    result = {zone: _deck_rows(deck, zone) for zone in ('main', 'sideboard')}
    if deck.get('companion'):
        result['companion'] = deck['companion']
    return result


class _OpeningStats:
    def __init__(self, seats, decks):
        self.seats = seats
        self.names = [set(decks[bot]['main']) | set(decks[bot].get('sideboard', {})) for bot in seats]
        self.totals = [Counter(), Counter()]
        self.by_card = [defaultdict(Counter), defaultdict(Counter)]

    def include(self, game):
        for seat in range(2):
            exposed = _exposed_cards(game, seat, 'kept_post_bottom')
            if exposed is None:
                continue
            winner = game['winner']
            outcome = 'draws' if winner is None else ('wins' if winner == seat else 'losses')
            self.totals[seat][outcome] += 1
            for name in exposed & self.names[seat]:
                self.by_card[seat][name][outcome] += 1

    def rows(self):
        for seat, bot in enumerate(self.seats):
            for name in sorted(self.names[seat]):
                present = self.by_card[seat][name]
                yield {'botId': bot, 'opponentBotId': self.seats[1 - seat], 'name': name,
                       'with': {key: present[key] for key in ('wins', 'draws', 'losses')},
                       'without': {key: self.totals[seat][key] - present[key] for key in ('wins', 'draws', 'losses')}}


def _results(tournament, *, publish_strategy=False):
    config = tournament.settings()
    if config.get("open_ended"):
        raise ValueError("Las ligas abiertas se consultan en el visor local.")
    bot_ids = list(config["decks"])
    if not 2 <= len(bot_ids) <= 8 or not 1 <= config["matches_per_round"] <= 100:
        raise ValueError("Playmat admite entre dos y ocho bots y hasta cien BO3 por enfrentamiento.")
    registered = config.get("bots", {})
    round_count = config.get('practice_rounds', 2) + 1
    payload = {
        "version": 2 if publish_strategy or round_count != 3 else 1, "name": config.get("name") or tournament.path.name,
        "format": "Pioneer", "bestOf": 3, "matchesPerPair": config["matches_per_round"],
        "engineRevision": config["engine_version"], "rounds": [],
    }
    games, signature = [], []
    for number in range(1, round_count + 1):
        try:
            round_data = tournament.read_round(number)
        except ValueError:
            raise ValueError(f"Cierra la ronda {number} antes de subir el torneo.") from None
        if number == 1:
            payload["bots"] = [
                {"id": bot_id, "name": registered.get(bot_id, {}).get("name", bot_id),
                 "archetype": registered.get(bot_id, {}).get("archetype", round_data["rulesets"][bot_id]["archetype"])}
                for bot_id in bot_ids
            ]
        settings = round_data.get('settings', {})
        decks = settings.get('decks', config['decks'])
        round_result = {'number': number, 'matches': []}
        revision = settings.get('engine_version', config['engine_version'])
        if payload['version'] == 2 and revision != config['engine_version']:
            round_result['engineRevision'] = revision
        if publish_strategy:
            round_result['versions'] = [
                {'botId': bot, 'deck': _deck_snapshot(decks[bot]),
                 'ruleset': round_data['rulesets'][bot]} for bot in bot_ids]
            round_result['cardWinrates'] = []
        for crossing in round_data["confrontations"]:
            seats = tuple(crossing["bots"])
            cohort = _OpeningStats(seats, decks) if publish_strategy else None
            matches = crossing["matches"]
            for position, recorded in enumerate(matches):
                if recorded["status"] != "complete":
                    raise ValueError(f"La partida {recorded['id']} quedó incompleta.")
                read_match = partial(matches.__getitem__, position) if round_data.get('trace_storage') else None
                match = {"id": recorded["id"], "a": seats[0], "b": seats[1], "winner": recorded["winner"], "games": []}
                if not config.get('local_id'):
                    signature.append([number, seats, recorded["id"], match["winner"],
                                      [game.get("request", {}).get("seed") for game in recorded["games"]]])
                for index, game in enumerate(recorded["games"], 1):
                    if game["status"] != "complete":
                        raise ValueError(f"El juego {game['id']} quedó incompleto.")
                    summary = {"winner": game["winner"], "turns": game["turns"], "startSeat": game["first"]}
                    match["games"].append(summary)
                    if cohort is not None:
                        cohort.include(game)
                    local_id = game["id"]
                    expected_id = f"{recorded['id']}-g{index}"
                    if local_id != expected_id or "/" in local_id or chr(92) in local_id:
                        raise ValueError("El archivo contiene un identificador de juego inválido.")
                    games.append((local_id, match, index, summary, seats, read_match))
                round_result['matches'].append(match)
            if cohort is not None:
                round_result['cardWinrates'].extend(cohort.rows())
        payload['rounds'].append(round_result)
        del round_data
    identity = _local_identity(config, [signature, payload["rounds"]])
    payload["localId"] = str(identity)
    for round_ in payload["rounds"]:
        for match in round_["matches"]:
            match["id"] = str(uuid5(identity, match["id"]))
    jobs = [GameUpload(tournament.path / "replays" / f"{local_id}.playmat-replay.zip",
                       f"{match['id']}-g{index}", summary, seats, read_match)
            for local_id, match, index, summary, seats, read_match in games]
    if len(_json_bytes(payload)) > MAX_RESULTS_BYTES:
        raise ValueError("El marcador del torneo excede el límite de carga de Playmat.")
    return payload, jobs, config.get("base_policy", "playmat-rust-quick")


def _open_replay(game):
    try:
        archive = PortableReplay(game.file)
    except ValueError:
        raise ValueError(f"Falta un replay válido para {game.file.name}.") from None
    meta = archive.game
    winner = game.expected["winner"]
    expected_winner = game.bots[winner] if winner in (0, 1) else None
    if (meta["id"] + ".playmat-replay.zip" != game.file.name or tuple(meta["bots"]) != game.bots
            or meta["winner"] != expected_winner or meta["turns"] != game.expected["turns"]
            or meta["first"] != game.bots[game.expected["startSeat"]]):
        raise ValueError(f"El replay {game.file.name} no coincide con el resultado de la partida.")
    return archive


def _replay_pages(events, *, use_zstd=False):
    decisions = [_decision_projection(frame["decision"]) for frame in events if "decision" in frame]
    content = _json_bytes({"events": events, "decisions": decisions})
    if len(content) > PAGE_RAW_BYTES and len(events) > 1:
        middle = len(events) // 2
        yield from _replay_pages(events[:middle], use_zstd=use_zstd)
        yield from _replay_pages(events[middle:], use_zstd=use_zstd)
    elif len(content) > PAGE_RAW_BYTES:
        raise ValueError("Un cuadro individual supera el límite del replay público.")
    else:
        compress = None
        if use_zstd:
            try:
                from compression.zstd import compress
            except ImportError:
                pass  # Python 3.11–3.13 retain the compatible gzip format.
        packed = compress(content, level=9) if compress else gzip.compress(content, compresslevel=4, mtime=0)
        yield {
            "firstCursor": events[0]["cursor"], "frameCount": len(events), "rawBytes": len(content),
            "sha256": hashlib.sha256(packed).hexdigest(), "data": base64.b64encode(packed).decode("ascii"),
            **({"encoding": "zstd"} if compress else {}),
        }


def _publishable_frame(event, names, rules):
    frame = {key: event[key] for key in ("cursor", "t", "kind", "view")}
    view = frame["view"]
    # Keep player IDs and their cards. Playmat's board also uses names as hand aliases.
    view["players"] = [{**player, "name": names.get(player.get("name"), player.get("name"))}
                       for player in view["players"]]
    view["watchedHands"] = {names.get(key, key): hand for key, hand in view["watchedHands"].items()}
    decision = event.get("decision")
    if decision:
        decision = {**decision, "actor": names.get(decision["actor"], decision["actor"])}
        rule = rules[decision["actor_seat"]].get(decision.get("rule_id"))
        if rule:
            decision["rule"] = rule
        frame["decision"] = decision
    return frame


def _decision_projection(decision):
    provenance = decision.get("provenance") or {}
    profile = decision.get("opponent_profile") or {}
    context = decision.get("context") or {}
    kind = provenance.get("kind")
    return {
        "id": decision["id"], "seat": decision["actor_seat"], "decision": decision.get("kind"),
        "rule_id": decision.get("rule_id"), "chosen": decision.get("chosen"), "options": decision.get("options", []),
        "fallback": decision.get("source") == "fallback", "guarded": kind == "guard", "overridden": kind == "override",
        "step": context.get("step"), "turn": context.get("turn"),
        "observation": {
            **context, "opponent_archetype": profile.get("archetype"), "archetype_basis": profile.get("basis"),
            "archetype_evidence": profile.get("evidence", []),
        },
    }


def _replay_payload(game, display_names, base_policy, *, use_zstd=False, trace=None):
    archive = _open_replay(game)
    decisions, pages = 0, []
    source = archive.manifest
    rules = [{rule["id"]: rule for rule in bot.get("rules", [])} for bot in source["rulesets"]]
    for block in archive.evaluator_pages(game=trace, base_policy=base_policy):
        events = [_publishable_frame(frame, display_names, rules) for frame in block]
        decisions += sum("decision" in frame for frame in events)
        pages.extend(_replay_pages(events, use_zstd=use_zstd))
    return {"artifact": {"frameCount": source["total"], "decisionCount": decisions,
                         "basePolicy": base_policy}, "pages": pages}


def _replay_groups(prepared, batch_size):
    group = []
    envelope_bytes = len(_json_bytes({'replays': []}))
    group_bytes = envelope_bytes
    for record in prepared:
        if batch_size == 1:
            yield [record]
            continue
        size = len(_json_bytes(record[0]))
        if group and group_bytes + size + 1 > MAX_REPLAY_BYTES:
            yield group
            group, group_bytes = [], envelope_bytes
        group_bytes += size + bool(group)
        group.append(record)
        if len(group) == batch_size:
            yield group
            group, group_bytes = [], envelope_bytes
    if group:
        yield group


def _send_replay_group(origin, route, group, token_source):
    items = [item for item, _ in group]
    if len(items) == 1:
        item, = items
        payload = {key: item[key] for key in ('artifact', 'pages')}
        reply = _post(origin, f"{route}/games/{item['gameId']}/replay", payload, token_source)
        if reply.get('replayAvailable') is True:
            return
    else:
        reply = _post(origin, route + '/replays', {'replays': items}, token_source)
        expected = [{'gameId': item['gameId'], 'replayAvailable': True} for item in items]
        if reply.get('replays') == expected:
            return
    raise ValueError('Playmat no confirmó todos los replays del envío.')


def _prepare_match_replays(pending, display_names, policy, use_zstd):
    return list(_prepare_replays(pending, display_names, policy, use_zstd=use_zstd))


def _prepare_parallel_replays(pending, display_names, policy, *, use_zstd, workers):
    # Decoding the JSON board and encoding the public document are CPU-bound under the GIL.
    # Read one BO3 per work unit so its private checkpoint stays in a single child.
    groups = (list(group) for _, group in groupby(
        pending, key=lambda item: item[0].read_match or item[0].remote_id
    ))
    prepare = partial(_prepare_match_replays, display_names=display_names, policy=policy, use_zstd=use_zstd)
    with ProcessPoolExecutor(max_workers=workers, mp_context=get_context("spawn")) as executor:
        futures = deque()
        try:
            futures.extend(executor.submit(prepare, group) for group in islice(groups, workers))
            while futures:
                ready = futures.popleft().result()
                if (group := next(groups, None)) is not None:
                    futures.append(executor.submit(prepare, group))
                yield from ready
        except BrokenProcessPool as error:
            raise ValueError("Se interrumpió la preparación local de los replays.") from error
        finally:
            for future in futures:
                future.cancel()


def _prepare_replays(pending, display_names, policy, *, use_zstd, workers=1):
    if workers > 1:
        yield from _prepare_parallel_replays(pending, display_names, policy, use_zstd=use_zstd, workers=workers)
        return
    read_match = None
    traces = {}
    for game, stamp in pending:
        if game.read_match is not read_match:
            read_match = game.read_match
            traces = {item['id'] + '.playmat-replay.zip': item for item in read_match()['games']} if read_match else {}
        payload = _replay_payload(game, display_names, policy, use_zstd=use_zstd, trace=traces.get(game.file.name))
        yield {'gameId': game.remote_id, **payload}, stamp


def _upload_replays(tournament, jobs, payload, policy, origin, public_id, token_source, progress=None, *, batch_size=1):
    checkpoint_dir = tournament.path / 'publication'
    checkpoint_dir.mkdir(mode=0o700, exist_ok=True)
    checkpoint_id = hashlib.sha256(f'{origin}:{public_id}'.encode()).hexdigest()
    file = os.open(checkpoint_dir / f'{checkpoint_id}.jsonl', os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    display_names = {bot['id']: bot['name'] for bot in payload['bots']}
    use_zstd = payload['version'] == 2 and all('versions' in round_ for round_ in payload['rounds'])
    sent = 0
    with os.fdopen(file, 'a+', encoding='utf-8') as checkpoint:
        fcntl.flock(checkpoint, fcntl.LOCK_EX)
        checkpoint.seek(0)
        confirmed = {}
        for line in checkpoint:
            try:
                game_id, size, modified = json.loads(line)
                confirmed[game_id] = (size, modified)
            except (ValueError, TypeError):
                continue
        pending = []
        for game in jobs:
            info = game.file.stat() if game.file.is_file() else None
            stamp = (info.st_size, info.st_mtime_ns) if info else (None, None)
            if confirmed.get(game.remote_id) != stamp:
                pending.append((game, stamp))
        done = len(jobs) - len(pending)
        reported = -1
        workers = min(MAX_REPLAY_WORKERS, os.cpu_count() or 1)
        main_file = getattr(sys.modules.get("__main__"), "__file__", None)
        if len(pending) < workers * 3 or not main_file or not Path(main_file).is_file():
            workers = 1
        with closing(_prepare_replays(pending, display_names, policy, use_zstd=use_zstd, workers=workers)) as prepared:
            for group in _replay_groups(prepared, batch_size):
                _send_replay_group(origin, f'{API}/{public_id}', group, token_source)
                for item, stamp in group:
                    checkpoint.write('\n' + json.dumps([item['gameId'], *stamp]) + '\n')
                checkpoint.flush()
                done += len(group)
                sent += len(group)
                if progress and (done // 100 > reported or done == len(jobs)):
                    progress({'replays_confirmed': done, 'replays_total': len(jobs), 'sent_this_time': sent})
                    reported = done // 100
    return sent


def upload_tournament(tournament, *, server=DEFAULT_SERVER, dry_run=False, results_only=False, publish_strategy=False,
                      token=None, authorize=None, progress=None):
    """Upload a closed local tournament with exactly the public evidence selected by its operator."""
    origin = _origin(server)
    payload, jobs, policy = _results(tournament, publish_strategy=publish_strategy)
    if not results_only:
        for job in jobs:
            _open_replay(job)
    preview = {"localId": payload["localId"], "name": payload["name"], "bots": payload["bots"],
               "matches": sum(len(round_["matches"]) for round_ in payload["rounds"]),
               "games": len(jobs), "replays": 0 if results_only else len(jobs)}
    if dry_run:
        return preview
    secret = token or os.environ.get(UPLOAD_TOKEN)
    if not secret and authorize:
        secret = authorize(origin)
    if not secret:
        raise ValueError("Autoriza la carga desde la CLI o configura PLAYMAT_UPLOAD_TOKEN en el entorno del MCP.")
    token_source = secret if callable(secret) else lambda: secret
    receipt = _post(origin, API + "/import", payload, token_source)
    try:
        public_id = str(UUID(receipt["tournamentId"]))
    except (KeyError, ValueError, TypeError, AttributeError):
        raise ValueError("Playmat no devolvió el identificador del torneo publicado.") from None
    public_url = f"{origin}/tournaments/bots/{public_id}"
    result = {**preview, "tournamentId": public_id, "publicUrl": public_url, "replaysUploaded": 0}
    if results_only:
        return result
    batch_size = receipt.get('replayBatchSize')
    if type(batch_size) is not int or not 1 <= batch_size <= 8:
        batch_size = 1
    try:
        result['replaysSentThisTime'] = _upload_replays(tournament, jobs, payload, policy, origin, public_id,
                                                       token_source, progress, batch_size=batch_size)
        result['replaysUploaded'] = len(jobs)
    except (OSError, ValueError) as error:
        raise ValueError(f"{error} El marcador está en {public_url}. Repite la carga para completar los replays.") from None
    return result
