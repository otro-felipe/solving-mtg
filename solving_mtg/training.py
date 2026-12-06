"""Run documented BO3 training away from the official round files and reserved seeds."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import fcntl
from hashlib import sha256
import json
import re

from .tournament import (_name, _read_json, _seed, _validated_deck, _write_json, deck_changes, play_match,
                         score_confrontation, validate_ruleset)
from .trials import _paired_comparison, _report


MAX_TRAINING_MATCHES = 100
_ID = re.compile(r"t-[0-9a-f]{24}\Z")
_SETTINGS = ("engine_version", "base_policy", "turn_cap", "game_cap", "open_archetypes")


def _inputs(tournament, bots, rulesets, matches, seed, workers, deck_overrides, round_number, prepared_for_round):
    if not isinstance(bots, list) or len(bots) != 2:
        raise ValueError("bots must be a pair of registered bot IDs in seating order")
    for bot in bots:
        _name(bot, "bot ID")
    if bots[0] == bots[1]:
        raise ValueError("training requires two different registered bots")
    if not isinstance(rulesets, dict) or rulesets.keys() != set(bots):
        raise ValueError("rulesets must supply one complete candidate for each bot in the pair")
    if type(matches) is not int or not 1 <= matches <= MAX_TRAINING_MATCHES:
        raise ValueError(f"matches must be an integer between 1 and {MAX_TRAINING_MATCHES}")
    if type(seed) is not int:
        raise ValueError("seed must be an explicit integer")
    if type(workers) is not int or not 1 <= workers <= 8:
        raise ValueError("workers must be an integer between 1 and 8")
    config = tournament.settings()
    if any(bot not in config["decks"] for bot in bots):
        raise ValueError("bots must both describe registered decks")
    if not isinstance(deck_overrides, dict) or deck_overrides.keys() - set(bots):
        raise ValueError("decks must provide complete main and sideboard lists for the selected bots only")
    source = None if round_number is None else tournament._round(round_number)
    if source is not None:
        tournament._require_previous_round(round_number)
    base_decks = config["decks"] if source is None else tournament._effective_decks(source, config["decks"])
    decks = [_validated_deck(deck_overrides.get(bot, base_decks[bot])) for bot in bots]
    validated = {bot: validate_ruleset(rulesets[bot], deck) for bot, deck in zip(bots, decks, strict=True)}
    source_settings = source.get("settings", config) if source is not None else config
    settings = {field: source_settings[field] for field in _SETTINGS}
    archived_revision = settings["engine_version"] if source and source["status"] == "closed" else None
    if prepared_for_round is not None:
        if (archived_revision is None or type(prepared_for_round) is not int or prepared_for_round != round_number + 1
            or tournament._round(prepared_for_round)["status"] != "draft"
            or not any(transition["round_number"] == prepared_for_round
                       and transition["previous_engine_version"] == archived_revision
                       and transition["engine_version"] == config["engine_version"]
                       for transition in config.get("engine_transitions", []))):
            raise ValueError("training needs a prepared engine for the immediate next draft round")
        settings["engine_version"] = config["engine_version"]
        archived_revision = None
    settings["postboard_archetypes"] = True
    return decks, validated, settings, archived_revision


def _batch_id(bots, decks, rulesets, matches, seed, settings, provenance):
    inputs = [1, bots, decks, rulesets, matches, seed, settings]
    if provenance:
        inputs.append(provenance)
    spec = json.dumps(inputs,
                      ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return "t-" + sha256(spec.encode()).hexdigest()[:24]


def read_training(tournament, training_id):
    """Load a private, closed training artifact for a seat-scoped analytics caller."""
    if not isinstance(training_id, str) or not _ID.fullmatch(training_id):
        raise ValueError("invalid training_id")
    try:
        archive = _read_json(tournament.path / "training" / f"{training_id}.json")
    except FileNotFoundError as error:
        raise ValueError("training_id does not identify a completed training archive") from error
    if archive.get("training_id") != training_id or archive.get("stage") != "training" or archive.get("status") != "closed":
        raise ValueError("training archive does not match the requested training_id")
    return archive


def _summary(archive):
    cross = archive["confrontations"][0]
    matches = cross["matches"]
    statuses = Counter(match["status"] for match in matches)
    return {
        "training_id": archive["training_id"], "stage": "training", "status": archive["status"],
        "bots": cross["bots"], "ruleset_versions": {bot: ruleset["version"] for bot, ruleset in archive["rulesets"].items()},
        "engine_version": archive["settings"]["engine_version"], "base_policy": archive["settings"]["base_policy"],
        "score": cross["score"], "matches": len(matches), "matches_by_status": dict(sorted(statuses.items())),
        "side_starts": [sum(match["first"] == seat for match in matches) for seat in (0, 1)],
        **{key: archive[key] for key in ("source_round", "prepared_for_round") if key in archive},
    }


def run_training(tournament, engine_factory, *, bots, rulesets, matches, seed, workers=1, decks=None, round_number=None,
                 prepared_for_round=None, archived_engine_factory=None):
    """Try both candidate rulesets and publish an isolated, replayable training archive."""
    deck_overrides = {} if decks is None else decks
    decks, rulesets, settings, archived_revision = _inputs(tournament, bots, rulesets, matches, seed, workers,
                                                         deck_overrides, round_number, prepared_for_round)
    engine_context = (archived_engine_factory(revision=archived_revision) if archived_revision and archived_engine_factory
                      else engine_factory())
    with engine_context as engine:
        versioned = hasattr(engine, "version")
        if versioned:
            version = engine.version()
            if settings["engine_version"] not in ("unversioned", version):
                raise ValueError("training engine version differs from the tournament configuration")
            settings["engine_version"] = version
        provenance = {key: value for key, value in (("source_round", round_number),
                      ("prepared_for_round", prepared_for_round)) if value is not None}
        training_id = _batch_id(bots, decks, rulesets, matches, seed, settings, provenance)
        directory = tournament.path / "training"
        directory.mkdir(mode=0o700, exist_ok=True)
        path = directory / f"{training_id}.json"
        with (directory / f"{training_id}.lock").open("a", encoding="utf-8") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            if path.is_file():
                return _summary(read_training(tournament, training_id))
            if versioned:
                for deck in (_validated_deck(deck) for deck in deck_overrides.values()):
                    response = engine({"validate_deck": deck})
                    if response.get("valid") is not True:
                        raise ValueError(response.get("error", "training deck is invalid"))
                for ruleset in rulesets.values():
                    response = engine({"validate_ruleset": ruleset})
                    if response.get("valid") is not True:
                        raise ValueError(response.get("error", "training ruleset is invalid"))

            def run_match(index):
                match_seed = _seed(seed, "pre-round-training-v1", bots, index // 2)
                return play_match(
                    decks=decks, rulesets=[rulesets[bot] for bot in bots], seed=match_seed, first=index % 2,
                    play_game=engine, open_archetypes=settings["open_archetypes"], turn_cap=settings["turn_cap"],
                    postboard_archetypes=settings["postboard_archetypes"],
                    game_cap=settings["game_cap"], match_id=f"{training_id}-m{index + 1}", index=index,
                )

            pool = ThreadPoolExecutor(max_workers=workers) if workers > 1 else nullcontext()
            with pool as executor:
                execute = executor.map if executor is not None else map
                results = list(execute(run_match, range(matches)))
            archive = {
                "round": 0, "stage": "training", "status": "closed", "training_id": training_id,
                "rulesets": rulesets, "settings": settings, "training_seed": seed,
                **provenance,
                "confrontations": [{"bots": bots, "matches": results, "score": score_confrontation(results, matches)}],
            }
            _write_json(path, archive, compress=True)
            return _summary(archive)


def _opening_requests(archive):
    return [match["games"][0]["request"] for match in archive["confrontations"][0]["matches"]]


def _comparison_conditions(archive, openings):
    cross = archive["confrontations"][0]
    starts = [(request["seed"], request["first"]) for request in openings]
    return cross["bots"], archive["settings"], archive["training_seed"], starts


def compare_training(tournament, *, baseline_id, candidate_id, bot_id):
    """Compare completed paired seed blocks for one bot's alternative strategy."""
    _name(bot_id, "bot_id")
    baseline, candidate = [read_training(tournament, item) for item in (baseline_id, candidate_id)]
    old_openings, new_openings = _opening_requests(baseline), _opening_requests(candidate)
    if _comparison_conditions(baseline, old_openings) != _comparison_conditions(candidate, new_openings):
        raise ValueError("baseline and candidate must share training conditions: pair, engine, seed and play/draw schedule")
    bots = baseline["confrontations"][0]["bots"]
    if bot_id not in bots:
        raise ValueError("bot_id must identify a bot in the training pair")
    seat = bots.index(bot_id)
    opponent = bots[1 - seat]
    if baseline["rulesets"][opponent] != candidate["rulesets"][opponent]:
        raise ValueError("comparison requires the same opponent ruleset")
    if any(old["decks"][1 - seat] != new["decks"][1 - seat] for old, new in zip(old_openings, new_openings, strict=True)):
        raise ValueError("comparison requires the same opponent deck")
    changes = deck_changes(old_openings[0]["decks"][seat], new_openings[0]["decks"][seat])
    old, new = baseline["rulesets"][bot_id], candidate["rulesets"][bot_id]
    if (old == new and not any(changes.values())) or any(old[field] != new[field] for field in ("id", "archetype")):
        raise ValueError("comparison requires a changed deck or ruleset with the same bot ID and archetype")
    arms = [archive["confrontations"][0]["matches"] for archive in (baseline, candidate)]
    comparison = _paired_comparison(arms, seat, baseline["training_seed"])
    before_rules, after_rules = ({rule["id"]: rule for rule in ruleset["rules"]} for ruleset in (old, new))
    return {
        "stage": "training", "baseline_id": baseline_id, "candidate_id": candidate_id, "bot_id": bot_id,
        "opponent_bot_id": opponent, "opponent_ruleset_version": baseline["rulesets"][opponent]["version"],
        "engine_version": baseline["settings"]["engine_version"],
        "baseline": _report(arms[0], seat, old["version"]), "candidate": _report(arms[1], seat, new["version"]),
        "comparison": {**comparison, "unpaired_matches_per_arm": len(arms[0]) % 2},
        "deck_changes": changes,
        "changed_rule_ids": sorted(rule_id for rule_id in before_rules.keys() | after_rules.keys()
                                   if before_rules.get(rule_id) != after_rules.get(rule_id)),
    }
