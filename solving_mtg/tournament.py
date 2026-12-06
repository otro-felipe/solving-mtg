"""Staged local round robin driven by a single-game Magic engine adapter."""

from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
from copy import deepcopy
import fcntl
from functools import partial
from gzip import GzipFile, compress as compress_gzip
from hashlib import sha256
import hmac
from itertools import combinations, groupby, islice
import json
import os
from pathlib import Path
import re
import secrets
from stat import S_ISDIR, S_ISREG
from tempfile import NamedTemporaryFile
from unicodedata import category, normalize
from uuid import uuid4
from zlib import error as CompressionError


GameAdapter = Callable[[dict], dict]
DEFAULT_PRACTICE_ROUNDS = 2
MAX_ROUNDS = 6
_ROUND_FILENAME = re.compile(r"round-([1-9][0-9]*)\.json")
_INDEXED_TRACES = "checkpoints-v1"
_PRIVATE_GAME_FIELDS = {"request", "decisions", "hands", "seen", "profiles", "inferred_archetypes"}
_PIONEER_COMPANIONS = {"Yorion, Sky Nomad": 80}


def _seed(master: int, *parts) -> int:
    payload = json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode()
    digest = hmac.digest(str(master).encode(), payload, sha256)
    return int.from_bytes(digest[:8], "big", signed=True)


def _positive_int(value, field, minimum=1):
    if type(value) is not int or value < minimum:
        raise ValueError(f"{field} must be an integer >= {minimum}")
    return value


def _name(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a nonempty string")
    return value


def _label(value, field):
    value = normalize("NFC", _name(value, field).strip())
    if len(value) > 100 or any(category(character) == "Cc" for character in value):
        raise ValueError(f"{field} must contain up to 100 printable characters")
    return value


def _card_counts(value, field):
    if not isinstance(value, dict):
        raise ValueError(f"{field} must map card names to quantities")
    return {_name(name, field): _positive_int(count, f"{field}/{name}") for name, count in value.items()}


def _validated_deck(deck):
    if not isinstance(deck, dict):
        raise ValueError("deck must contain a main deck and a sideboard")
    result = {
        "main": _card_counts(deck.get("main"), "main"),
        "sideboard": _card_counts(deck.get("sideboard", {}), "sideboard"),
    }
    if sum(result["main"].values()) < 60 or sum(result["sideboard"].values()) > 15:
        raise ValueError("Pioneer requires at least 60 main cards and at most 15 sideboard cards")
    companion = deck.get("companion")
    if companion is not None:
        if not isinstance(companion, str) or companion not in _PIONEER_COMPANIONS:
            raise ValueError("unsupported declared companion")
        minimum = _PIONEER_COMPANIONS[companion]
        if sum(result["main"].values()) < minimum or companion not in result["sideboard"]:
            raise ValueError(f"{companion} requires at least {minimum} main cards and a sideboard copy as companion")
        result["companion"] = companion
    return result


def _content_digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def deck_changes(before, after):
    """Signed copy-count differences between complete deck snapshots."""
    changes = {}
    for zone in ("main", "sideboard"):
        old, new = before.get(zone, {}), after.get(zone, {})
        changes[zone] = {card: new.get(card, 0) - old.get(card, 0) for card in sorted(old.keys() | new.keys())
                         if old.get(card, 0) != new.get(card, 0)}
    return changes


def validate_ruleset(ruleset, deck):
    """Validate and copy the strategy and its registered sideboard plans."""
    deck = _validated_deck(deck)
    if not isinstance(ruleset, dict):
        raise ValueError("ruleset must be an object")
    _name(ruleset.get("id"), "ruleset id")
    _name(ruleset.get("archetype"), "ruleset archetype")
    version = ruleset.get("version")
    if type(version) is int:
        _positive_int(version, "ruleset version")
    else:
        _name(version, "ruleset version")
    if not isinstance(ruleset.get("rules"), list):
        raise ValueError("ruleset rules must be a list")
    plans = ruleset.get("sideboard", [])
    if not isinstance(plans, list):
        raise ValueError("ruleset sideboard must be a list")

    plan_ids = set()
    for plan in plans:
        if not isinstance(plan, dict):
            raise ValueError("sideboard plan must be an object")
        plan_id = _name(plan.get("id"), "sideboard plan id")
        if plan_id in plan_ids:
            raise ValueError(f"duplicate sideboard plan id: {plan_id}")
        plan_ids.add(plan_id)
        when = plan.get("when", {})
        if not isinstance(when, dict) or set(when) - {"opponent_has_played", "opponent_is_archetype"}:
            raise ValueError(f"unsupported sideboard condition: {plan_id}")
        if "opponent_has_played" in when:
            cards = when["opponent_has_played"]
            if not isinstance(cards, list) or not cards:
                raise ValueError("opponent_has_played requires a nonempty list of card names")
            for card in cards:
                _name(card, "opponent_has_played card")
        if "opponent_is_archetype" in when:
            _name(when["opponent_is_archetype"], "opponent_is_archetype")
        incoming = _card_counts(plan.get("in", {}), f"{plan_id}/in")
        outgoing = _card_counts(plan.get("out", {}), f"{plan_id}/out")
        if incoming.keys() & outgoing.keys() or not (incoming or outgoing):
            raise ValueError(f"invalid sideboard moves: {plan_id}")
        for name, count in (incoming | outgoing).items():
            if count > deck["main"].get(name, 0) + deck["sideboard"].get(name, 0):
                raise ValueError(f"sideboard plan {plan_id} exceeds the registered count of {name}")
    return deepcopy(ruleset)


def _move_cards(source, destination, moves):
    for name, quantity in moves.items():
        left = source[name] - quantity
        if left:
            source[name] = left
        else:
            del source[name]
        destination[name] = destination.get(name, 0) + quantity


def _sideboard(deck, plans, applied, seen, belief):
    for plan in plans:
        if plan["id"] in applied:
            continue
        condition = plan.get("when", {})
        evidence = {name.casefold() for name in seen}
        if not all(card.casefold() in evidence for card in condition.get("opponent_has_played", [])):
            continue
        archetype = condition.get("opponent_is_archetype")
        if archetype is not None and (belief is None or archetype.casefold() != belief.casefold()):
            continue
        incoming = plan.get("in", {})
        outgoing = plan.get("out", {})
        if any(quantity > deck["sideboard"].get(name, 0) for name, quantity in incoming.items()):
            continue
        if any(quantity > deck["main"].get(name, 0) for name, quantity in outgoing.items()):
            continue
        main_size = sum(deck["main"].values()) + sum(incoming.values()) - sum(outgoing.values())
        side_size = sum(deck["sideboard"].values()) + sum(outgoing.values()) - sum(incoming.values())
        companion = deck.get("companion")
        if main_size < _PIONEER_COMPANIONS.get(companion, 60) or side_size > 15:
            continue
        if companion and deck["sideboard"][companion] - incoming.get(companion, 0) < 1:
            continue
        _move_cards(deck["sideboard"], deck["main"], incoming)
        _move_cards(deck["main"], deck["sideboard"], outgoing)
        applied.add(plan["id"])
        return plan["id"]
    return None


def _observed_result(play_game, request):
    try:
        response = play_game(deepcopy(request))
        if not isinstance(response, Mapping):
            raise ValueError("adapter response must be an object")
        status = response["status"]
        winner = response["winner"]
        if status not in {"complete", "turn_limit", "error"}:
            raise ValueError("unknown adapter status")
        if winner is not None and (type(winner) is not int or winner not in (0, 1) or status != "complete"):
            raise ValueError("invalid adapter winner")
        turns = _positive_int(response["turns"], "turns", minimum=0)
        seen = response["seen"]
        if not isinstance(seen, list) or len(seen) != 2 or not all(
            isinstance(cards, list) and all(isinstance(card, str) for card in cards) for cards in seen
        ):
            raise ValueError("adapter seen must contain public card names by seat")
        result = {"status": status, "winner": winner, "turns": turns, "seen": seen}
        for field in ("hands", "decisions"):
            if not isinstance(response[field], list):
                raise ValueError(f"adapter {field} must be a list")
            result[field] = response[field]
        for field in ("profiles", "inferred_archetypes"):
            if field in response:
                result[field] = response[field]
        return result
    except Exception as exc:
        return {
            "status": "error", "winner": None, "turns": 0, "seen": [[], []],
            "hands": [], "decisions": [], "error_type": type(exc).__name__,
        }


def _belief(game, seat):
    profiles = game.get("profiles")
    if isinstance(profiles, list) and len(profiles) == 2 and isinstance(profiles[seat], dict):
        profile = profiles[seat]
        name = profile.get("archetype")
        return name if profile.get("basis") == "inferred" and isinstance(name, str) else None
    inferred = game.get("inferred_archetypes")
    if isinstance(inferred, list) and len(inferred) == 2 and isinstance(inferred[seat], str):
        return inferred[seat]
    return None


def play_match(
    *, decks, rulesets, seed, first, play_game: GameAdapter, open_archetypes=False,
    postboard_archetypes=True, turn_cap=150, game_cap=12, on_game=None, match_id="match", index=0, checkpoint=None,
    record_game: Callable[[str, dict], dict] | None = None,
):
    """Play to two wins. Declare archetypes before sideboard and mulligan from G2 onward."""
    if len(decks) != 2 or len(rulesets) != 2 or type(first) is not int or first not in (0, 1):
        raise ValueError("a match needs two decks, two rulesets and a starting seat")
    _positive_int(turn_cap, "turn_cap")
    _positive_int(game_cap, "game_cap", minimum=2)
    current_decks = [_validated_deck(deck) for deck in decks]
    rulesets = [validate_ruleset(ruleset, deck) for ruleset, deck in zip(rulesets, current_decks)]
    archetypes = [ruleset["archetype"] for ruleset in rulesets]
    if checkpoint is None:
        match = {"id": match_id, "index": index, "first": first, "status": "running", "winner": None,
                 "wins": [0, 0], "games": [], "failed_attempts": []}
    else:
        match = checkpoint
        if match["status"] in {"complete", "game_limit"}:
            return match
        match["status"] = "running"
        if match["games"] and match["games"][-1]["status"] != "complete":
            failed = match["games"].pop()
            match["failed_attempts"].append({
                key: value for key, value in failed.items() if key in {"id", "game_number", "status", "turns", "error_type"}
            })

    prior_seen = [[], []]
    applied = [set(), set()]
    inferred = [None, None]
    wins = [0, 0]
    for prior_game in match["games"]:
        current_decks = deepcopy(prior_game["request"]["decks"])
        for seat, plan in enumerate(prior_game["sideboard_plans"]):
            if plan is not None:
                applied[seat].add(plan)
        for seat in (0, 1):
            prior_seen[seat] = list(dict.fromkeys(prior_seen[seat] + prior_game["seen"][seat]))
            inferred[seat] = _belief(prior_game, seat)
        winner = prior_game["winner"]
        first = prior_game["request"]["first"] if winner is None else 1 - winner
        if winner is not None:
            wins[winner] += 1

    for game_number in range(len(match["games"]) + 1, game_cap + 1):
        plans = [None, None]
        declare_archetypes = open_archetypes or (postboard_archetypes and game_number > 1)
        if game_number > 1:
            for seat in (0, 1):
                belief = archetypes[1 - seat] if declare_archetypes else inferred[seat]
                plans[seat] = _sideboard(
                    current_decks[seat], rulesets[seat].get("sideboard", []), applied[seat], prior_seen[seat], belief,
                )
        request = {
            "seed": _seed(seed, "game", game_number), "first": first, "decks": deepcopy(current_decks),
            "rulesets": rulesets, "archetypes": archetypes, "open_archetypes": declare_archetypes,
            "prior_seen": deepcopy(prior_seen), "turn_cap": turn_cap, "record_manabase": True,
        }
        game_id = f"{match_id}-g{game_number}"
        adapter = play_game if record_game is None else partial(record_game, game_id)
        result = _observed_result(adapter, request)
        match["games"].append({
            "id": game_id, "game_number": game_number, "first": first,
            "sideboard_plans": plans, "request": request, **result,
        })
        winner = result["winner"]
        if result["status"] != "complete":
            match["status"] = result["status"]
        else:
            for seat in (0, 1):
                prior_seen[seat] = list(dict.fromkeys(prior_seen[seat] + result["seen"][seat]))
                inferred[seat] = _belief(result, seat)
            if winner is not None:
                wins[winner] += 1
                first = 1 - winner
                if wins[winner] == 2:
                    match.update(status="complete", winner=winner)
            if game_number == game_cap and match["status"] == "running":
                match["status"] = "game_limit"
        match["wins"] = list(wins)
        if on_game is not None:
            on_game(match)
        if match["status"] != "running":
            break
    return match


def score_confrontation(matches, expected):
    """Score exact half-points and leave incomplete confrontations pending."""
    _positive_int(expected, "expected matches")
    complete = [match for match in matches if match["status"] == "complete"]
    wins = [sum(match["winner"] == seat for match in complete) for seat in (0, 1)]
    draws = sum(match["winner"] is None for match in complete)
    if sum(wins) + draws != len(complete) or len(matches) > expected:
        raise ValueError("unexpected confrontation matches")
    half_points = [2 * won + draws for won in wins]
    status = "complete" if len(complete) == expected else "pending"
    winner = None
    if status == "complete" and abs(half_points[0] - expected) * 500 > expected:
        winner = 0 if half_points[0] > half_points[1] else 1
    return {
        "status": status, "winner": winner, "wins": wins, "draws": draws, "completed": len(complete),
        "incomplete": len(matches) - len(complete), "expected": expected, "points": [p / 2 for p in half_points],
        "percentages": [50 * p / expected for p in half_points] if status == "complete" else None,
    }


def rank_confrontations(bots, confrontations):
    totals = dict.fromkeys(bots, 0)
    direct_wins = []
    for confrontation in confrontations:
        score = confrontation["score"]
        if score["status"] != "complete":
            raise ValueError("standings require complete confrontations")
        if score["winner"] is not None:
            winner = confrontation["bots"][score["winner"]]
            loser = confrontation["bots"][1 - score["winner"]]
            totals[winner] += 1
            direct_wins.append((winner, loser))

    standings = []
    ordered = sorted(totals, key=lambda bot: (-totals[bot], bot))
    for wins, group in groupby(ordered, key=totals.__getitem__):
        tied = dict.fromkeys(group, 0)
        for winner, loser in direct_wins:
            if winner in tied and loser in tied:
                tied[winner] += 1
        ordered_tied = sorted(tied, key=lambda bot: (-tied[bot], bot))
        for direct, position_group in groupby(ordered_tied, key=tied.__getitem__):
            position = len(standings) + 1
            standings.extend({"bot_id": bot, "position": position, "wins": wins, "tiebreak_wins": direct}
                             for bot in position_group)
    return standings


def _read_json(path):
    with path.open("rb") as raw:
        if raw.peek(2)[:2] != b"\x1f\x8b":
            return json.load(raw)
        try:
            with GzipFile(fileobj=raw, mode="rb") as expanded:
                return json.load(expanded)
        except (EOFError, CompressionError) as error:
            raise ValueError("invalid compressed JSON archive") from error


def _write_json(path, value, *, compress=False):
    content = (json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode()
    if compress:
        content = compress_gzip(content, compresslevel=3, mtime=0)
    temporary = None
    try:
        with NamedTemporaryFile("wb", dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _parallel_matches(play, jobs, workers):
    """Keep at most one in-flight match per worker and consume whichever finishes next."""
    with ThreadPoolExecutor(max_workers=workers) as executor:
        pending = {executor.submit(play, job) for job in islice(jobs, workers)}
        while pending:
            completed, pending = wait(pending, return_when=FIRST_COMPLETED)
            for future in completed:
                yield future.result()
                if (job := next(jobs, None)) is not None:
                    pending.add(executor.submit(play, job))


def _match_view(match):
    return {**match, "games": [{key: value for key, value in game.items() if key not in _PRIVATE_GAME_FIELDS}
                               for game in match["games"]]}


def _round_view(round_data):
    result = {key: value for key, value in round_data.items()
              if key not in ("published_versions", "published_decks", "trace_storage")}
    result["confrontations"] = [
        {**cross, "matches": [_match_view(match) for match in cross["matches"]]}
        for cross in round_data["confrontations"]
    ]
    return result


class _ArchivedMatches(Sequence):
    """Hold a compact match index and open at most one private BO3 at a time."""

    def __init__(self, tournament, archive, summaries):
        self.tournament = tournament
        self.archive = {field: archive[field] for field in ("round", "trace_storage")}
        self.summaries = summaries

    def __len__(self):
        return len(self.summaries)

    def __getitem__(self, index):
        if isinstance(index, slice):
            return [self.tournament.archived_match(self.archive, match) for match in self.summaries[index]]
        return self.tournament.archived_match(self.archive, self.summaries[index])

    def for_game(self, game_id):
        for summary in self.summaries:
            if any(game["id"] == game_id for game in summary["games"]):
                yield self.tournament.archived_match(self.archive, summary)


def indexed_matches(matches, *, game_id=None, match_ids=None, metadata_only=False):
    """Use compact indexes when available, keeping historical inlined archives readable."""
    if isinstance(matches, _ArchivedMatches):
        if game_id is not None:
            return matches.for_game(game_id)
        if match_ids is not None:
            return (summary if metadata_only else matches.tournament.archived_match(matches.archive, summary)
                    for summary in matches.summaries if summary["id"] in match_ids)
        if metadata_only:
            return matches.summaries
    if match_ids is not None:
        return (match for match in matches if match["id"] in match_ids)
    return matches


def game_request_from_archive(archive, game_id, bot_id, decision_id):
    """Read a private engine request after authorizing the decision's seat."""
    if archive["status"] != "closed":
        raise ValueError("game replay requires a closed archive")
    for cross in archive["confrontations"]:
        for match in indexed_matches(cross["matches"], game_id=game_id):
            for game in match["games"]:
                if game["id"] != game_id:
                    continue
                if bot_id not in cross["bots"]:
                    raise PermissionError("bot did not play the selected game")
                seat = cross["bots"].index(bot_id)
                if type(decision_id) is not int or not any(
                    decision["id"] == decision_id and decision["seat"] == seat for decision in game["decisions"]
                ):
                    raise PermissionError("decision is outside the selected bot's view")
                return game["request"]
    scope = "training batch" if archive.get("stage") == "training" else "round"
    raise ValueError(f"game does not exist in the selected {scope}")


class Tournament:
    """Manually started rounds with reserved seeds and resumable match checkpoints."""

    def __init__(self, path):
        self.path = Path(path)

    def settings(self):
        """Read local configuration without opening the round archives."""
        return _read_json(self.path / "tournament.json")

    def engine_version(self):
        return _read_json(self.path / "tournament.json")["engine_version"]

    @classmethod
    def create(
        cls, path, *, matches_per_round, decks=None, name=None, seed=None, open_archetypes=False, turn_cap=150, game_cap=12,
        engine_version="unversioned", base_policy="playmat-rust-quick", save_replays=False,
        practice_rounds=None, open_ended=False,
    ):
        if decks is not None and (not isinstance(decks, dict) or len(decks) < 2):
            raise ValueError("a tournament needs at least two registered bots")
        local_registration = decks is None or name is not None or open_ended
        if local_registration and decks is not None and len(decks) > 8:
            raise ValueError("a local tournament supports up to eight bots")
        if type(open_archetypes) is not bool or (seed is not None and type(seed) is not int):
            raise ValueError("open_archetypes must be boolean and seed must be an integer")
        if type(save_replays) is not bool:
            raise ValueError("save_replays must be a boolean")
        if type(open_ended) is not bool or (open_ended and practice_rounds is not None):
            raise ValueError("open_ended must be boolean and cannot be combined with practice_rounds")
        if practice_rounds is None:
            practice_rounds = DEFAULT_PRACTICE_ROUNDS
        if type(practice_rounds) is not int or not 0 <= practice_rounds < MAX_ROUNDS:
            raise ValueError(f"practice_rounds must be an integer from 0 to {MAX_ROUNDS - 1}")
        config = {
            "schema_version": 1, "decks": {_name(bot, "bot id"): _validated_deck(deck)
                                           for bot, deck in (decks or {}).items()},
            "matches_per_round": _positive_int(matches_per_round, "matches_per_round"),
            "open_archetypes": open_archetypes, "turn_cap": _positive_int(turn_cap, "turn_cap"),
            "game_cap": _positive_int(game_cap, "game_cap", minimum=2),
            "engine_version": _name(engine_version, "engine version"), "base_policy": _name(base_policy, "base policy"),
        }
        if local_registration:
            config["name"] = _label("Solving MTG" if name is None else name, "tournament name")
        if open_ended:
            config["open_ended"] = True
        if practice_rounds != DEFAULT_PRACTICE_ROUNDS:
            config["practice_rounds"] = practice_rounds
        if save_replays:
            config["save_replays"] = True
        tournament = cls(path)
        tournament.path.mkdir(parents=True, exist_ok=True)
        config_path = tournament.path / "tournament.json"
        seed_path = tournament.path / ".seeds.json"
        with tournament._lock():
            if config_path.exists():
                existing = _read_json(config_path)
                if local_registration:
                    existing.pop("local_id", None)
                    existing.pop("bots", None)
                    existing.pop("finished_after_round", None)
                    if all(existing["decks"].get(bot) == deck for bot, deck in config["decks"].items()):
                        existing["decks"] = config["decks"]
                if existing != config:
                    raise ValueError("tournament already exists with different settings")
            if seed_path.exists():
                if seed is not None and _read_json(seed_path)["master"] != seed:
                    raise ValueError("tournament already has a different seed")
            else:
                _write_json(seed_path, {"master": secrets.randbits(128) if seed is None else seed})
            if not config_path.exists():
                if local_registration:
                    config.update(local_id=str(uuid4()), bots={})
                _write_json(config_path, config)
        return tournament

    @contextmanager
    def _lock(self):
        with (self.path / ".lock").open("a", encoding="utf-8") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            yield

    def round_numbers(self):
        try:
            config = self.settings()
        except FileNotFoundError:
            config = {}  # Standalone legacy round archives.
        return self._round_numbers(config)

    def _latest_round(self):
        number = max((int(match[1]) for path in self.path.glob("round-*.json")
                      if (match := _ROUND_FILENAME.fullmatch(path.name))), default=0)
        return _read_json(self.path / f"round-{number}.json") if number else None

    def _round_numbers(self, config):
        if not config.get("open_ended"):
            return range(1, config.get("practice_rounds", DEFAULT_PRACTICE_ROUNDS) + 2)
        if "finished_after_round" in config:
            return range(1, config["finished_after_round"] + 1)
        latest = self._latest_round()
        if latest is None:
            return range(1, 2)
        return range(1, latest["round"] + (2 if latest["status"] == "closed" else 1))

    def next_round_number(self):
        """Return the draft or running round that can accept work."""
        config = self.settings()
        numbers = self._round_numbers(config)
        if config.get("open_ended"):
            return None if "finished_after_round" in config else numbers[-1]
        return next((number for number in numbers if self._round(number, config, numbers)["status"] != "closed"), None)

    def finish(self):
        """End an open-ended league without rewriting the latest round or its replays."""
        with self._lock():
            config = self.settings()
            if not config.get("open_ended"):
                raise ValueError("only an open-ended local tournament can be finished manually")
            if "finished_after_round" not in config:
                latest = self._latest_round()
                if latest is None or latest["status"] != "closed":
                    raise ValueError("the latest round must be closed before finishing the tournament")
                config["finished_after_round"] = latest["round"]
                _write_json(self.path / "tournament.json", config)
        return self.snapshot()

    def _round_path(self, number, *, numbers=None):
        if numbers is None:
            numbers = self.round_numbers()
        if type(number) is not int or number not in numbers:
            raise ValueError("round_number is outside this tournament")
        return self.path / f"round-{number}.json"

    def _round(self, number, config=None, numbers=None):
        if config is None:
            try:
                config = self.settings()
            except FileNotFoundError:
                config = {}
        if numbers is None:
            numbers = self._round_numbers(config)
        path = self._round_path(number, numbers=numbers)
        if path.exists():
            return _read_json(path)
        stage = "final" if not config.get("open_ended") and number == numbers[-1] else "practice"
        return {"round": number, "stage": stage, "status": "draft",
                "rulesets": {}, "confrontations": []}

    def _require_previous_round(self, number):
        if number > 1 and self._round(number - 1)["status"] != "closed":
            raise ValueError("the previous round must be closed first")

    def _effective_decks(self, round_data, registered):
        if round_data["status"] != "draft":
            return round_data["settings"]["decks"]
        number = round_data["round"]
        inherited = self._round(number - 1)["settings"]["decks"] if number > 1 else registered
        return {**inherited, **round_data.get("staged_decks", {})}

    def decks_for_round(self, number):
        """Return the frozen or next staged card pools without changing the tournament."""
        round_data = self._round(number)
        self._require_previous_round(number)
        return self._effective_decks(round_data, self.settings()["decks"])

    def register_bot(self, *, bot_id, name, archetype, deck):
        if not isinstance(bot_id, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", bot_id):
            raise ValueError("bot id must be a lowercase identifier of up to 64 characters")
        identity = {"name": _label(name, "bot name"), "archetype": _label(archetype, "archetype")}
        deck = _validated_deck(deck)
        with self._lock():
            config_path = self.path / "tournament.json"
            config = _read_json(config_path)
            decks = config["decks"]
            bots = config.setdefault("bots", {})
            if bots.get(bot_id) == identity and decks.get(bot_id) == deck:
                return {"bot_id": bot_id, **identity}
            if self._round(1)["status"] != "draft":
                raise ValueError("the bot roster is frozen after round one starts")
            names = (bots.get(bot, {}).get("name", bot).casefold() for bot in decks)
            if bot_id in decks or identity["name"].casefold() in names:
                raise ValueError("a bot with that id or name already exists")
            if len(decks) >= 8:
                raise ValueError("a local tournament supports up to eight bots")
            decks[bot_id] = deck
            bots[bot_id] = identity
            _write_json(config_path, config)
            return {"bot_id": bot_id, **identity}

    def publish_ruleset(self, round_number, bot_id, ruleset, *, deck=None):
        with self._lock():
            config = _read_json(self.path / "tournament.json")
            numbers = self._round_numbers(config)
            round_data = self._round(round_number, config, numbers)
            self._require_previous_round(round_number)
            if bot_id not in config["decks"]:
                raise ValueError(f"unknown bot: {bot_id}")
            current_deck = self._effective_decks(round_data, config["decks"])[bot_id]
            deck = current_deck if deck is None else _validated_deck(deck)
            ruleset = validate_ruleset(ruleset, deck)
            registered = config.get("bots", {}).get(bot_id)
            if registered and ruleset["archetype"] != registered["archetype"]:
                raise ValueError("the ruleset archetype must match the registered archetype")
            if round_data["rulesets"].get(bot_id) == ruleset and deck == current_deck:
                return _round_view(round_data)
            if round_data["status"] != "draft":
                raise ValueError("published rulesets and decks are frozen after a round starts")
            version_key = json.dumps([ruleset["id"], ruleset["version"]], ensure_ascii=False)
            digest = _content_digest(ruleset)
            deck_digest = _content_digest(deck)
            for number in range(1, round_number + 1):
                previous_round = round_data if number == round_number else self._round(number, config, numbers)
                version_history = previous_round.get("published_versions", {}).get(bot_id, {})
                if version_key in version_history and version_history[version_key] != digest:
                    raise ValueError("published ruleset versions are immutable")
                previous = previous_round["rulesets"].get(bot_id)
                same_version = (previous is not None and
                                (previous["id"], previous["version"]) == (ruleset["id"], ruleset["version"]))
                if same_version and previous != ruleset:
                    raise ValueError("published ruleset versions are immutable")
                if same_version or version_key in version_history:
                    previous_digest = previous_round.get("published_decks", {}).get(bot_id, {}).get(version_key)
                    if previous_digest is None:
                        previous_digest = _content_digest(config["decks"][bot_id])
                    if previous_digest != deck_digest:
                        raise ValueError("published deck and ruleset versions are immutable")
            round_data.setdefault("published_versions", {}).setdefault(bot_id, {})[version_key] = digest
            round_data.setdefault("published_decks", {}).setdefault(bot_id, {})[version_key] = deck_digest
            round_data["rulesets"][bot_id] = ruleset
            if deck != current_deck:
                round_data.setdefault("staged_decks", {})[bot_id] = deck
            _write_json(self._round_path(round_number), round_data)
            return _round_view(round_data)

    def run_round(self, round_number, play_game: GameAdapter, *, engine_version=None, workers=1):
        """Play or resume a round. Multiple workers require a thread-safe game adapter."""
        if type(workers) is not int or not 1 <= workers <= 8:
            raise ValueError("workers must be an integer between 1 and 8")
        with self._lock():
            config = _read_json(self.path / "tournament.json")
            round_data = self._round(round_number)
            self._require_previous_round(round_number)
            if round_data["status"] == "closed":
                return _round_view(round_data)
            starting = round_data["status"] == "draft"
            required_engine = config["engine_version"] if starting else round_data["settings"]["engine_version"]
            if engine_version is not None and required_engine != engine_version:
                raise ValueError("engine version differs from the frozen round configuration")
            if len(config["decks"]) < 2:
                raise ValueError("a tournament needs at least two registered bots")
            rulesets = round_data["rulesets"]
            if starting and round_number > 1 and ("local_id" in config or "practice_rounds" in config):
                rulesets = {**self._round(round_number - 1)["rulesets"], **rulesets}
            if set(rulesets) != set(config["decks"]):
                raise ValueError("all bots must publish a ruleset before a round starts")
            settings = ({**config, "postboard_archetypes": True,
                         "decks": self._effective_decks(round_data, config["decks"])}
                        if starting else round_data["settings"])
            save_replays = settings.get("save_replays", False)
            if save_replays and not callable(getattr(play_game, "stream_replay", None)):
                raise ValueError("replay recording requires an engine that streams Playmat frames")
            if starting:
                if "local_id" in config and engine_version is not None:
                    for bot, ruleset in rulesets.items():
                        deck = settings["decks"][bot]
                        if deck != config["decks"][bot]:
                            validation = play_game({"validate_deck": deepcopy(deck)})
                            if validation.get("valid") is not True:
                                raise ValueError(f"invalid deck for {bot}: {validation.get('error') or 'engine rejected deck'}")
                        validation = play_game({"validate_ruleset": deepcopy(ruleset)})
                        if validation.get("valid") is not True:
                            raise ValueError(f"invalid ruleset for {bot}: {validation.get('error') or 'engine rejected ruleset'}")
                round_data.update(status="running", settings=settings, rulesets=rulesets)
                round_data.pop("staged_decks", None)
                bot_count = len(settings["decks"])
                match_count = bot_count * (bot_count - 1) // 2 * settings["matches_per_round"]
                if (settings.get("open_ended") or match_count > 100
                        or settings.get("practice_rounds", DEFAULT_PRACTICE_ROUNDS) == MAX_ROUNDS - 1):
                    round_data["trace_storage"] = _INDEXED_TRACES
                _write_json(self._round_path(round_number), round_data)
            # An already running round keeps the policy under which its checkpoints were made.
            postboard_archetypes = settings.get("postboard_archetypes", False)

            master = _read_json(self.path / ".seeds.json")["master"]
            checkpoint_dir = self.path / f"round-{round_number}-checkpoints"
            checkpoint_dir.mkdir(mode=0o700, exist_ok=True)
            indexed = round_data.get("trace_storage") == _INDEXED_TRACES
            pairings = tuple(enumerate(combinations(settings["decks"], 2), 1))
            matches_per_pair = settings["matches_per_round"]

            def run_match(job):
                pairing, bots, index = job
                match_id = f"r{round_number}-c{pairing}-m{index + 1}"
                path = checkpoint_dir / f"{match_id}.json"
                checkpoint = _read_json(path) if path.exists() else None

                def play_recorded_game(game_id, request):
                    from .native_replay import record_replay

                    return record_replay(
                        play_game, request, path=self.path / "replays" / f"{game_id}.playmat-replay.zip",
                        round_number=round_number, match_id=match_id, game_id=game_id,
                        bots=list(bots), base_policy=settings["base_policy"], stage=round_data["stage"],
                    )

                result = play_match(
                    decks=[settings["decks"][bot] for bot in bots],
                    rulesets=[round_data["rulesets"][bot] for bot in bots],
                    seed=_seed(master, "match", round_number, *bots, index), first=index % 2,
                    play_game=play_game, open_archetypes=settings["open_archetypes"],
                    postboard_archetypes=postboard_archetypes,
                    turn_cap=settings["turn_cap"], game_cap=settings["game_cap"], match_id=match_id, index=index,
                    checkpoint=checkpoint,
                    on_game=lambda snapshot: _write_json(path, snapshot, compress=indexed and round_number > 1),
                    record_game=play_recorded_game if save_replays else None,
                )
                summary = _match_view(result) if indexed else result
                return pairing, index, summary

            if workers == 1:
                jobs = ((pairing, bots, index) for pairing, bots in pairings for index in range(matches_per_pair))
                played = map(run_match, jobs)
            else:
                jobs = ((pairing, bots, index) for index in range(matches_per_pair) for pairing, bots in pairings)
                played = _parallel_matches(run_match, jobs, workers)

            by_pairing = [[None] * matches_per_pair for _ in pairings]
            for pairing, index, result in played:
                by_pairing[pairing - 1][index] = result
            confrontations = [
                {"bots": list(bots), "matches": matches, "score": score_confrontation(matches, matches_per_pair)}
                for (_, bots), matches in zip(pairings, by_pairing, strict=True)
            ]
            round_data["confrontations"] = confrontations
            if all(cross["score"]["status"] == "complete" for cross in confrontations):
                round_data["status"] = "closed"
            _write_json(self._round_path(round_number), round_data)
            return _round_view(round_data)

    def read_round(self, round_number):
        """Return closed archive data for trusted, seat-scoped analytics."""
        round_data = self._round(round_number)
        if round_data["status"] != "closed":
            raise ValueError("analytics require a closed round")
        if round_data.get("trace_storage") == _INDEXED_TRACES:
            round_data["confrontations"] = [
                {**cross, "matches": _ArchivedMatches(self, round_data, cross["matches"])}
                for cross in round_data["confrontations"]
            ]
        return round_data

    def archived_match(self, archive, summary):
        """Read the selected private BO3 without expanding the entire round index."""
        if archive.get("trace_storage") != _INDEXED_TRACES:
            return summary
        round_number = archive["round"]
        match_id = summary["id"]
        if not re.fullmatch(rf"r{round_number}-c[1-9]\d*-m[1-9]\d*", match_id):
            raise ValueError("invalid indexed match identifier")
        directory = self.path / f"round-{round_number}-checkpoints"
        path = directory / f"{match_id}.json"
        if not S_ISDIR(directory.lstat().st_mode) or not S_ISREG(path.lstat().st_mode):
            raise ValueError("invalid indexed match checkpoint path")
        match = _read_json(path)
        if _match_view(match) != summary:
            raise ValueError("indexed match checkpoint disagrees with its public result")
        return match

    def game_request(self, round_number, game_id, bot_id, decision_id):
        """Return the private engine request after authorizing a closed-game decision."""
        return game_request_from_archive(self.read_round(round_number), game_id, bot_id, decision_id)

    def snapshot(self, *, include_private=False):
        config = _read_json(self.path / "tournament.json")
        numbers = self._round_numbers(config)
        rounds = [self._round(number, config, numbers) for number in numbers]
        open_ended = config.get("open_ended", False)
        candidates = reversed(rounds) if open_ended else rounds[-1:]
        ranked = next((item for item in candidates if item["status"] == "closed"), None)
        standings = rank_confrontations(config["decks"], ranked["confrontations"]) if ranked else []
        if include_private:
            # The explicit private snapshot includes all traces. Normal queries stream one match at a time.
            for item in rounds:
                if item.get("trace_storage") == _INDEXED_TRACES:
                    for cross in item["confrontations"]:
                        cross["matches"] = [self.archived_match(item, match) for match in cross["matches"]]
        else:
            rounds = [_round_view(item) for item in rounds]
        result = {**config, "rounds": rounds, "standings": standings}
        if open_ended:
            result.update(standings_round=ranked["round"] if ranked else None,
                          next_round=next((item["round"] for item in rounds if item["status"] != "closed"), None))
        return result
