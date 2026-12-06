"""Read-only, seat-scoped land and mana evidence from a closed round or training batch."""

from collections import Counter
import re

from .analytics import _BASE_METRICS, _fields, _filtered, _page, _scope, _statistics
from .rule_analytics import _own_decisions, _source_fields


_COLORS = "WUBRGC"
_MANA_TOKEN = re.compile(r"\{([WUBRGC]|[0-9]+)\}")
_MAX_COST_MANA = 24
_COUNTS = ("opening_lands", "lands_seen", "lands_drawn", "lands_played", "lands_entered_untapped")
_CARD_COUNTS = {
    "seen_cards": "land_cards_seen", "drawn_cards": "land_cards_drawn",
    "played_cards": "land_cards_played", "entered_untapped_cards": "land_cards_entered_untapped",
}
_PAYMENT_CONTEXTS = {
    "unrestricted": "fixed_noncreature_spell_cost_at_any_checkpoint",
    "creature_spell": "fixed_creature_spell_cost_at_any_checkpoint",
    "land_ability": "fixed_land_ability_cost_at_any_checkpoint",
}
_DEFAULT_GROUP = ("opponent_bot_id", "opponent_archetype")


def _nonnegative(value):
    return type(value) is int and value >= 0


def _mana_cost(value):
    if value is None:
        return None, None
    if not isinstance(value, str):
        raise ValueError("mana_cost must be a fixed cost such as {2}{B}")
    cost = value.strip().upper()
    if len(cost) > 3 * _MAX_COST_MANA + 4:
        raise ValueError(f"mana_cost is limited to {_MAX_COST_MANA} mana")
    tokens = _MANA_TOKEN.findall(cost)
    if not tokens or "".join(f"{{{token}}}" for token in tokens) != cost:
        raise ValueError("mana_cost must use fixed generic and W, U, B, R, G or C symbols")
    colors = tuple(tokens.count(color) for color in _COLORS)
    generic = sum(int(token) for token in tokens if token.isdigit())
    if sum(colors) + generic > _MAX_COST_MANA:
        raise ValueError(f"mana_cost is limited to {_MAX_COST_MANA} mana")
    return cost, (colors, generic)


def _mana_filters(filters, cost):
    if filters is None:
        return {}
    if not isinstance(filters, dict):
        raise ValueError("mana_filters must be an object")
    amounts = {f"{name}_at_{bound}" for name in _COUNTS for bound in ("least", "most")}
    for field, value in filters.items():
        if field in amounts:
            if not _nonnegative(value):
                raise ValueError(f"{field} must be a nonnegative integer")
        elif field == "can_pay":
            if cost is None or type(value) is not bool:
                raise ValueError("a can_pay boolean filter requires mana_cost")
        elif field in _CARD_COUNTS:
            if not isinstance(value, list) or not value or not all(
                isinstance(card, str) and card.strip() for card in value
            ):
                raise ValueError(f"{field} must be a list of card names")
        else:
            raise ValueError(f"unsupported mana filter: {field}")
    return filters


def _groups(group_by, cost):
    if group_by is None:
        return list(_DEFAULT_GROUP)
    available = _fields("game") | set(_COUNTS) | {"manabase_status"}
    if cost is not None:
        available.add("can_pay")
    if not isinstance(group_by, list) or not all(isinstance(key, str) and key in available for key in group_by):
        raise ValueError("group_by must use supported game or manabase fields")
    if len(set(group_by)) != len(group_by):
        raise ValueError("group_by fields must be distinct")
    return group_by


def _remaining(colors, generic, supply):
    remaining = tuple(max(need - have, 0) for need, have in zip(colors, supply))
    surplus = sum(max(have - need, 0) for need, have in zip(colors, supply))
    return remaining, max(generic - surplus, 0)


def _can_pay(snapshot, cost, purpose):
    colors, generic = cost
    pool = snapshot.get("pool")
    sources = snapshot.get("sources")
    unsupported = snapshot.get("unsupported_sources")
    if not isinstance(pool, dict) or not all(_nonnegative(pool.get(color)) for color in _COLORS):
        return True if not any(colors) and not generic else None
    uncertain = snapshot.get("coverage") != "exact" or not isinstance(unsupported, list) or bool(unsupported)
    colors, generic = _remaining(colors, generic, tuple(pool[color] for color in _COLORS))
    if not any(colors) and not generic:
        return True
    if not isinstance(sources, list):
        return None

    productions = []
    for source in sources:
        options = source.get("options") if isinstance(source, dict) else None
        if not isinstance(options, list):
            uncertain = True
            continue
        vectors = set()
        for option in options:
            restriction = option.get("restriction") if isinstance(option, dict) else None
            if not isinstance(restriction, str) or restriction not in _PAYMENT_CONTEXTS:
                uncertain = True
                continue
            if restriction not in ("unrestricted", purpose):
                continue
            mana = option.get("mana")
            if not isinstance(mana, list) or len(mana) != len(_COLORS) \
                    or not all(_nonnegative(amount) for amount in mana):
                uncertain = True
            elif any(mana):
                vectors.add(tuple(mana))
        if vectors:
            productions.append(vectors)

    # Matching color first leaves all surplus usable for generic costs. A source contributes
    # at most one option. For identical remaining colors only the lowest generic debt matters.
    if sum(colors) + generic > sum(max(map(sum, options)) for options in productions):
        return None if uncertain else False
    if any(need > sum(max(vector[index] for vector in options) for options in productions)
           for index, need in enumerate(colors)):
        return None if uncertain else False

    states = {colors: generic}
    for options in productions:
        after = states.copy()
        for remaining_colors, remaining_generic in states.items():
            for mana in options:
                next_colors, next_generic = _remaining(remaining_colors, remaining_generic, mana)
                if not any(next_colors) and not next_generic:
                    return True
                if next_colors not in after or next_generic < after[next_colors]:
                    after[next_colors] = next_generic
        states = after
    return None if uncertain else False


def _reach(row, decisions, turn):
    active_turns = {}
    for decision in decisions:
        number = decision.get("turn")
        view = decision.get("observation")
        active = view.get("your_turn") if isinstance(view, dict) else None
        if type(number) is int and number > 0 and type(active) is bool:
            active_turns[number] = active
    if sum(active_turns.values()) >= turn:
        return "missing_checkpoint", "turns_in_trace"
    last = row["turns"]
    if _nonnegative(last) and len(active_turns) == last == max(active_turns, default=0):
        return "turn_not_reached", "turns_in_trace"

    if row["play_draw"] is None:
        return "unknown_reach", None
    on_play = row["play_draw"] == "play"
    if any(active != (bool(number % 2) == on_play) for number, active in active_turns.items()):
        return "unknown_reach", None
    expected = 2 * turn - int(on_play)
    if max(active_turns, default=0) >= expected:
        return "missing_checkpoint", "inferred_alternating_turns"
    if _nonnegative(last):
        status = "turn_not_reached" if last < expected else "missing_checkpoint"
        return status, "inferred_alternating_turns"
    return "unknown_reach", None


def _turn_evidence(row, game, seat, turn, cost, purpose, card_fields):
    decisions = _own_decisions(game, seat)
    windows = []
    for decision in decisions:
        if decision.get("step") != "PRECOMBAT_MAIN" or decision.get("decision") != "priority":
            continue
        view = decision.get("observation")
        value = view.get("manabase") if isinstance(view, dict) and view.get("your_turn") is not False else None
        if isinstance(value, dict) and type(value.get("version")) is int and value["version"] == 1 \
                and type(value.get("own_turn")) is int and value["own_turn"] == turn:
            windows.append((decision["id"], value))

    counts = {
        metric: max((value[metric] for _, value in windows if _nonnegative(value.get(metric))), default=None)
        for metric in _COUNTS
    }
    if card_fields:
        for name in card_fields:
            maps = (value.get(_CARD_COUNTS[name]) for _, value in windows)
            reported = [copies for copies in maps if isinstance(copies, dict)]
            counts[name] = {card for cards in reported for card, copies in cards.items()
                            if isinstance(card, str) and _nonnegative(copies) and copies} if reported else None

    anchor = max((identifier for identifier, _ in windows), default=None)
    if cost is not None:
        outcomes = [(identifier, _can_pay(value, cost, purpose)) for identifier, value in windows]
        payable = min((identifier for identifier, state in outcomes if state is True), default=None)
        if payable is not None:
            counts["can_pay"] = True
            anchor = payable
        else:
            counts["can_pay"] = False if outcomes and all(state is False for _, state in outcomes) else None
    status, basis = ("observed", "checkpoint") if windows else _reach(row, decisions, turn)
    return {**counts, "decision_id": anchor, "manabase_status": status, "turn_reach_basis": basis}


def _matches_evidence(evidence, filters):
    for field, wanted in filters.items():
        if field in _CARD_COUNTS:
            observed = evidence[field]
            if observed is None or not observed.issuperset(wanted):
                return False
        elif field == "can_pay":
            if evidence[field] is not wanted:
                return False
        else:
            name, bound = field.rsplit("_at_", 1)
            observed = evidence[name]
            if observed is None or (observed < wanted if bound == "least" else observed > wanted):
                return False
    return True


def _outcomes(rows, match_outcomes):
    matches = {row["match_id"] for row in rows}
    return {
        "games": _statistics(Counter(row["outcome"] for row in rows), "game", _BASE_METRICS),
        "matches": _statistics(Counter(match_outcomes[match] for match in matches), "match", _BASE_METRICS),
    }


def query_matches(archive, *, bot_id, turn, mana_cost=None, mana_purpose=None, filters=None, mana_filters=None,
                  group_by=None, view="summary", limit=20, cursor=None):
    """Measure land evidence and up to 24 mana of a fixed spell cost on a bot's own turn."""
    _scope(archive, bot_id)
    if type(turn) is not int or not 1 <= turn <= 150:
        raise ValueError("turn must be an own-turn number from 1 to 150")
    if view not in ("summary", "games"):
        raise ValueError("view must be summary or games")
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("limit must be an integer from 1 to 50")
    mana_cost, cost = _mana_cost(mana_cost)
    if mana_purpose is not None:
        if cost is None:
            raise ValueError("mana_purpose requires mana_cost")
        if not isinstance(mana_purpose, str) or mana_purpose not in _PAYMENT_CONTEXTS:
            raise ValueError("mana_purpose must be unrestricted, creature_spell or land_ability")
    purpose = (mana_purpose or "unrestricted") if cost is not None else None
    mana_filters = _mana_filters(mana_filters, cost)
    groups = _groups(group_by, cost)
    card_fields = _CARD_COUNTS.keys() & mana_filters.keys()
    coverage = Counter()
    known = dict.fromkeys(_COUNTS, 0)
    selected = []
    for row, game, seat, _ in _filtered(archive, bot_id, "game", filters):
        evidence = _turn_evidence(row, game, seat, turn, cost, purpose, card_fields)
        coverage["eligible_games"] += 1
        coverage[evidence["manabase_status"]] += 1
        coverage["inferred_reach_games"] += evidence["turn_reach_basis"] == "inferred_alternating_turns"
        for field in _COUNTS:
            known[field] += evidence[field] is not None
        if cost is not None:
            coverage[{True: "payable", False: "not_payable", None: "unknown_payability"}[evidence["can_pay"]]] += 1
        if _matches_evidence(evidence, mana_filters):
            selected.append({**row, **{key: value for key, value in evidence.items() if key not in _CARD_COUNTS}})

    match_ids = {row["match_id"] for row in selected}
    match_outcomes = {row["match_id"]: row["outcome"] for row, _, _, _ in
                      _filtered(archive, bot_id, "match", None, match_ids=match_ids)} if match_ids else {}
    total = _outcomes(selected, match_outcomes)
    if view == "games":
        rows = [{"game_id": row["id"], **{key: value for key, value in row.items() if key != "id"},
                 "match_outcome": match_outcomes[row["match_id"]]} for row in selected]
    else:
        grouped = {}
        if groups:
            for row in selected:
                grouped.setdefault(tuple(row[key] for key in groups), []).append(row)
        rows = [{"key": dict(zip(groups, key)), **_outcomes(games, match_outcomes)}
                for key, games in grouped.items()]

    scope = ["query-matches-manabase-v1", _source_fields(archive), bot_id, turn, mana_cost, purpose, filters or {},
             mana_filters, groups, view, rows]
    page, next_cursor = _page(rows, limit, cursor, scope)
    counts = {
        "eligible_games": coverage["eligible_games"],
        "reached_turn_games": coverage["observed"] + coverage["missing_checkpoint"],
        "not_reached_turn_games": coverage["turn_not_reached"],
        "unknown_reach_games": coverage["unknown_reach"],
        "inferred_reach_games": coverage["inferred_reach_games"],
        "observed_games": coverage["observed"],
        "missing_checkpoint_games": coverage["missing_checkpoint"],
        "metric_known_games": known,
    }
    result = {
        **_source_fields(archive), "bot_id": bot_id, "turn": turn, "mana_cost": mana_cost,
        "window": "own_precombat_main_priority", "filters": filters or {},
        "mana_filters": mana_filters, "group_by": groups, "view": view,
        "association": "descriptive", "match_cohort": "at_least_one_selected_game",
        "coverage": counts, "total": total, "total_rows": len(rows), "rows": page, "next_cursor": next_cursor,
    }
    if cost is not None:
        result.update(mana_purpose=purpose, can_pay_context=_PAYMENT_CONTEXTS[purpose])
        counts.update({f"{key}_games": coverage[key] for key in ("payable", "not_payable", "unknown_payability")})
    return result
