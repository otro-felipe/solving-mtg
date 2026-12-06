"""Seat-scoped rule activity and descriptive outcomes for immutable game traces."""

from collections import Counter

from .analytics import _BASE_METRICS, _filtered, _page, _records, _scope, _statistics


_KINDS = ("chosen", "excluded", "sideboard")


def _source_fields(round_data):
    return {key: round_data[key] for key in ("round", "training_id") if key in round_data}


def _own_decisions(game, seat):
    decisions = game.get("decisions")
    if not isinstance(decisions, list):
        return []
    return [d for d in decisions if isinstance(d, dict) and type(d.get("seat")) is int
            and d["seat"] == seat and type(d.get("id")) is int]


def _sideboard_plan(game, seat):
    plans = game.get("sideboard_plans")
    if not isinstance(plans, list) or len(plans) <= seat:
        return False, None
    plan = plans[seat]
    return plan is None or isinstance(plan, str), plan


def _events(game_number, decisions, sideboard_plan):
    has_plan_evidence, plan = sideboard_plan
    if game_number > 1 and has_plan_evidence and plan:
        yield "sideboard", plan, None
    for decision in decisions:
        rule_id = decision.get("rule_id")
        if isinstance(rule_id, str) and rule_id:
            yield "chosen", rule_id, decision
        excluded = decision.get("excluded_by")
        if isinstance(excluded, list):
            for rule_id in dict.fromkeys(value for value in excluded if isinstance(value, str) and value):
                yield "excluded", rule_id, decision


def _outcomes(round_data, bot_id):
    return {row["match_id"]: row["outcome"] for row, _, _, _ in _records(round_data, bot_id, "match")}


def _summary(ids, outcomes, unit):
    return _statistics(Counter(outcomes[identifier] for identifier in ids), unit, _BASE_METRICS)


def _frozen_definitions(records):
    return {record["id"]: {key: record[key] for key in ("title", "explanation", "decision", "priority") if key in record}
            for record in records}


def _associate(active, covered, eligible, game_matches, game_outcomes, match_outcomes):
    active_matches = {game_matches[game] for game in active}
    eligible_matches = Counter(game_matches[game] for game in eligible)
    covered_matches = Counter(game_matches[game] for game in covered)
    known_absent = {match for match, games in eligible_matches.items() if covered_matches[match] == games} - active_matches

    def cohort(game_ids, match_ids):
        return {"games": _summary(game_ids, game_outcomes, "game"),
                "matches": _summary(match_ids, match_outcomes, "match")}

    return {
        **cohort(active, active_matches),
        "without_activation": cohort(covered - active, known_absent),
        "evidence_unknown": cohort(eligible - (covered | active), set(eligible_matches) - active_matches - known_absent),
    }


def rule_stats(round_data, *, bot_id, filters=None):
    """Count emitted activations and unique outcome cohorts. Correlations are descriptive."""
    ruleset = _scope(round_data, bot_id)[bot_id]
    matches = _outcomes(round_data, bot_id)
    rule_defs = _frozen_definitions(ruleset.get("rules", []))
    plan_defs = _frozen_definitions(ruleset.get("sideboard", []))
    games, game_matches = {}, {}
    traced, sideboard_games, sideboard_trace = set(), set(), set()
    rule_uses = {rule_id: (Counter(), set()) for rule_id in rule_defs}
    plan_uses = {rule_id: (Counter(), set()) for rule_id in plan_defs}

    for row, game, seat, _ in _filtered(round_data, bot_id, "game", filters):
        game_id = row["id"]
        games[game_id] = row["outcome"]
        game_matches[game_id] = row["match_id"]
        decisions = _own_decisions(game, seat)
        if decisions:
            traced.add(game_id)
        plan = _sideboard_plan(game, seat)
        if row["game_number"] > 1:
            sideboard_games.add(game_id)
            if plan[0]:
                sideboard_trace.add(game_id)
        for kind, rule_id, _ in _events(row["game_number"], decisions, plan):
            uses = plan_uses if kind == "sideboard" else rule_uses
            if rule_id not in uses:
                uses[rule_id] = (Counter(), set())
            counts, active_games = uses[rule_id]
            counts[kind] += 1
            active_games.add(game_id)

    eligible = set(games)
    rules = [
        {"rule_id": rule_id, "defined": rule_id in rule_defs, **rule_defs.get(rule_id, {}),
         "chosen": counts["chosen"], "excluded": counts["excluded"],
         **_associate(active, traced, eligible, game_matches, games, matches)}
        for rule_id, (counts, active) in rule_uses.items()
    ]
    sideboard_plans = [
        {"rule_id": rule_id, "defined": rule_id in plan_defs, **plan_defs.get(rule_id, {}),
         "applications": counts["sideboard"],
         **_associate(active, sideboard_trace, sideboard_games, game_matches, games, matches)}
        for rule_id, (counts, active) in plan_uses.items()
    ]
    return {
        **_source_fields(round_data), "bot_id": bot_id, "ruleset_version": ruleset.get("version"),
        "filters": filters or {}, "association": "descriptive",
        "match_scope": "matches_with_at_least_one_filtered_game",
        "cohort": {
            "games": _summary(eligible, games, "game"),
            "matches": _summary(set(game_matches.values()), matches, "match"),
            "decision_trace_games": _summary(traced, games, "game"),
            "sideboard_eligible_games": _summary(sideboard_games, games, "game"),
            "sideboard_evidence_games": _summary(sideboard_trace, games, "game"),
        },
        "rules": rules, "sideboard_plans": sideboard_plans,
    }


def find_rule_activations(round_data, *, bot_id, rule_id=None, kind=None, filters=None, limit=30, cursor=None):
    """Page observed rule events, retaining only identifiers and public context for the bot."""
    if rule_id is not None and (not isinstance(rule_id, str) or not rule_id.strip()):
        raise ValueError("rule_id must be a nonempty string")
    if kind is not None and kind not in _KINDS:
        raise ValueError("kind must be chosen, excluded or sideboard")
    matches = _outcomes(round_data, bot_id)
    events = []
    for row, game, seat, _ in _filtered(round_data, bot_id, "game", filters):
        context = {
            "game_id": row["id"], "game_number": row["game_number"], "match_id": row["match_id"],
            "opponent_bot_id": row["opponent_bot_id"], "opponent_archetype": row["opponent_archetype"],
            "game_outcome": row["outcome"], "match_outcome": matches[row["match_id"]],
            "play_draw": row["play_draw"], "ruleset_version": row["ruleset_version"],
        }
        for event_kind, event_rule, decision in _events(row["game_number"], _own_decisions(game, seat),
                                                        _sideboard_plan(game, seat)):
            if (rule_id is not None and event_rule != rule_id) or (kind is not None and event_kind != kind):
                continue
            prompt = {"decision_id": None} if decision is None else {
                "decision_id": decision["id"], "decision": decision.get("decision"),
                "turn": decision.get("turn"), "step": decision.get("step"),
            }
            events.append({**context, **prompt, "kind": event_kind, "rule_id": event_rule})
    source = _source_fields(round_data)
    scope = ["rule_activations", source, bot_id, rule_id, kind, filters or {}, events]
    page, next_cursor = _page(events, limit, cursor, scope)
    return {**source, "bot_id": bot_id, "rule_id": rule_id, "kind": kind, "filters": filters or {},
            "matched": len(events), "activations": page, "next_cursor": next_cursor}
