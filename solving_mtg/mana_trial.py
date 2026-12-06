"""Rehearse a deck change with frozen rulesets, rivals, and paired seeds."""

from .mana_analytics import query_matches
from .tournament import _name, _seed, _validated_deck, deck_changes, validate_ruleset
from .training import MAX_TRAINING_MATCHES, compare_training, read_training, run_training


_QUERY_FIELDS = {"turn", "mana_cost", "mana_purpose", "filters", "mana_filters", "group_by", "view", "limit"}


def _match_count(value):
    if type(value) is not int or not 1 <= value <= MAX_TRAINING_MATCHES:
        raise ValueError(f"matches per opponent must be an integer between 1 and {MAX_TRAINING_MATCHES}")
    return value


def _trial_opponents(opponents, roster, bot_id, matches_per_opponent):
    if opponents is None:
        matches = _match_count(matches_per_opponent)
        opponents = [{"bot_id": rival, "matches": matches} for rival in roster if rival != bot_id]
    if not isinstance(opponents, list) or not opponents:
        raise ValueError("opponents must be a nonempty list of bot_id and matches")
    result = {}
    for opponent in opponents:
        if not isinstance(opponent, dict) or opponent.keys() != {"bot_id", "matches"}:
            raise ValueError("each opponent needs exactly bot_id and matches")
        rival = _name(opponent["bot_id"], "opponent bot_id")
        if rival not in roster or rival == bot_id or rival in result:
            raise ValueError("opponents must be distinct other bots from the closed round")
        result[rival] = _match_count(opponent["matches"])
    return result


def _prepared_round(tournament, closed):
    following = closed["round"] + 1
    if following not in tournament.round_numbers() or tournament._round(following)["status"] != "draft":
        return None
    settings = tournament.settings()
    active = settings["engine_version"]
    archived = closed["settings"]["engine_version"]
    if archived != active and any(
        transition["round_number"] == following and transition["previous_engine_version"] == archived
        and transition["engine_version"] == active for transition in settings.get("engine_transitions", [])
    ):
        return following
    return None


def _summary_query(query, closed, bot_id, rival):
    if not isinstance(query, dict) or "turn" not in query or query.keys() - _QUERY_FIELDS:
        raise ValueError("query must specify turn and supported manabase summary fields")
    if query.get("view", "summary") != "summary":
        raise ValueError("manabase trials accept only the summary view")
    # The trial result is already grouped by rival. Additional grouping is optional.
    arguments = {"group_by": [], **query, "bot_id": bot_id}
    # Validate the same query before spending games, without opening any archived traces.
    query_matches({"round": 0, "status": "closed", "rulesets": closed["rulesets"],
                   "confrontations": [{"bots": [bot_id, rival], "matches": []}]}, **arguments)
    return arguments


def _arm_summary(tournament, archive_id, arguments):
    report = query_matches(read_training(tournament, archive_id), **arguments)
    return {key: report[key] for key in ("coverage", "total", "total_rows", "rows", "next_cursor")}


def run_manabase_trial(tournament, engine_factory, *, bot_id, round_number, candidate_deck, seed, query,
                       opponents=None, workers=1, archived_engine_factory=None, matches_per_opponent=4):
    """Compare one bot's candidate deck against each rival from a closed round."""
    _name(bot_id, "bot_id")
    if type(seed) is not int:
        raise ValueError("seed must be an explicit integer")
    if type(workers) is not int or not 1 <= workers <= 8:
        raise ValueError("workers must be an integer between 1 and 8")
    closed = tournament.read_round(round_number)
    roster = closed["rulesets"]
    if bot_id not in roster:
        raise ValueError("bot_id must identify a participant in this round")
    rivals = _trial_opponents(opponents, roster, bot_id, matches_per_opponent)
    arguments = _summary_query(query, closed, bot_id, next(iter(rivals)))
    candidate_deck = _validated_deck(candidate_deck)
    if not any(deck_changes(closed["settings"]["decks"][bot_id], candidate_deck).values()):
        raise ValueError("candidate_deck must change the frozen main or sideboard")
    validate_ruleset(roster[bot_id], candidate_deck)

    prepared = _prepared_round(tournament, closed)
    result = {"bot_id": bot_id, "source_round": round_number, "query": query, "opponents": []}
    if prepared is not None:
        result["prepared_for_round"] = prepared
    for rival, matches in rivals.items():
        params = {
            "bots": [bot_id, rival], "rulesets": {bot_id: roster[bot_id], rival: roster[rival]},
            "matches": matches, "seed": _seed(seed, "manabase-trial-v1", round_number, bot_id, rival),
            "workers": workers, "round_number": round_number, "prepared_for_round": prepared,
            "archived_engine_factory": archived_engine_factory,
        }
        baseline = run_training(tournament, engine_factory, **params)["training_id"]
        candidate = run_training(tournament, engine_factory, decks={bot_id: candidate_deck}, **params)["training_id"]
        bo3 = compare_training(tournament, baseline_id=baseline, candidate_id=candidate, bot_id=bot_id)
        if result.setdefault("engine_version", bo3["engine_version"]) != bo3["engine_version"]:
            raise ValueError("all manabase trial opponents must use the same engine revision")
        result["opponents"].append({
            "bot_id": rival, "matches": matches, "baseline_id": baseline, "candidate_id": candidate, "bo3": bo3,
            "mana": {arm: _arm_summary(tournament, archive_id, arguments)
                     for arm, archive_id in (("baseline", baseline), ("candidate", candidate))},
        })
    return result
