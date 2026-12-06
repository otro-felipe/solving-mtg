"""Bounded, seat-scoped evidence for tournament authors and judges."""

from collections import Counter, defaultdict
from hashlib import sha256
import json

from .analytics import (_BASE_METRICS, _HAND_STAGES, _at_seat, _filtered, _game_projection,
                        _json_bytes, _main_deck, _names, _page, _read_game_page, _records, _statistics)
from .rule_analytics import _own_decisions, _source_fields


CARD_EXPOSURES = {
    "in_main": "The seat's actual main deck for this game, after any sideboarding.",
    "initial_7": "The seat's first opening hand, before mulligans.",
    "kept_pre_bottom": "The hand the seat kept, before putting cards on the bottom.",
    "kept_post_bottom": "The seat's final opening hand, after putting cards on the bottom.",
    "observed_in_hand": "The final opening hand or a recorded hand snapshot after mulligans. Includes cards added by effects.",
    "observed_on_stack": "An own spell observed on the stack. Presence alone does not establish payment or resolution.",
    "selected_from_hand": "A card from the seat's hand selected at priority. Includes lands and uncompleted spell attempts.",
}
RESULT_BYTES = 24_576
DEFAULT_JUDGE_PER_OUTCOME = 2


def _exposed_cards(game, seat, exposure):
    if exposure == "in_main":
        main = _main_deck(game, seat)
        return None if main is None else {name for name, copies in main.items() if copies > 0}

    hand_record = _at_seat(game.get("hands"), seat)
    hand = hand_record if isinstance(hand_record, dict) else {}
    if exposure in _HAND_STAGES:
        cards = _names(hand.get(exposure))
        return None if cards is None else set(cards)

    decisions = _own_decisions(game, seat)
    if exposure == "selected_from_hand":
        choices = [row["chosen"] for row in decisions if row.get("decision") == "priority"
                   and isinstance(row.get("chosen"), dict)]
        return None if not choices else {choice["card"] for choice in choices if choice.get("zone") == "hand"
                                         and isinstance(choice.get("card"), str)}

    observations = [row["observation"] for row in decisions if isinstance(row.get("observation"), dict)
                    and row.get("decision") not in {"mulligan", "bottom"}]
    if exposure == "observed_in_hand":
        snapshots = [cards for view in observations if (cards := _names(view.get("own_hand"))) is not None]
        if (kept := _names(hand.get("kept_post_bottom"))) is not None:
            snapshots.append(kept)
        return None if not snapshots else {name for cards in snapshots for name in cards}

    stacks = [view["stack"] for view in observations if isinstance(view.get("stack"), list)]
    return None if not stacks else {item["card"] for stack in stacks for item in stack if isinstance(item, dict)
                                    and item.get("kind") == "spell" and item.get("controller") == "self"
                                    and isinstance(item.get("card"), str)}


def _card_examples(entries, card, limit):
    examples = {label: [] for label in ("with", "without", "unknown")}
    for row, exposure, _ in entries:
        label = "unknown" if exposure is None else "with" if card in exposure else "without"
        if len(examples[label]) < limit:
            examples[label].append({"game_id": row["id"], "match_id": row["match_id"], "outcome": row["outcome"]})
    return examples


def _card_rows(entries, names, requested_card):
    known, unknown, with_card = Counter(), Counter(), defaultdict(Counter)
    for row, exposure, main in entries:
        if requested_card is None and main is not None:
            names.update(main)
        if exposure is None:
            unknown[row["outcome"]] += 1
            continue
        known[row["outcome"]] += 1
        for card in exposure if requested_card is None else exposure & {requested_card}:
            names.add(card)
            with_card[card][row["outcome"]] += 1
    for card in sorted(names, key=lambda name: (name.casefold(), name)):
        yield {"card": card, **{label: _statistics(counter, "game", _BASE_METRICS) for label, counter in (
            ("with", with_card[card]), ("without", known - with_card[card]), ("unknown", unknown),
        )}}


def card_winrate(archive, *, bot_id, filters=None, card=None, exposure="kept_post_bottom",
                 by_matchup=True, limit=20, cursor=None, example_limit=0):
    """Compare observable cohorts without treating missing evidence as a card's absence."""
    if not isinstance(exposure, str) or exposure not in CARD_EXPOSURES:
        raise ValueError("unknown card exposure")
    if card is not None and (not isinstance(card, str) or not card.strip()):
        raise ValueError("card must be a nonempty name")
    if type(by_matchup) is not bool:
        raise ValueError("by_matchup must be a boolean")
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("limit must be an integer from 1 to 50")
    if type(example_limit) is not int or not 0 <= example_limit <= 3:
        raise ValueError("example_limit must be an integer from 0 to 3")

    grouped = defaultdict(list)
    for row, game, seat, _ in _filtered(archive, bot_id, "game", filters):
        opponent = (row["opponent_bot_id"], row["opponent_archetype"]) if by_matchup else (None, None)
        names = _exposed_cards(game, seat, exposure)
        grouped[opponent].append((row, names, _main_deck(game, seat) if card is None else None))

    rows = []
    for (opponent, archetype), entries in sorted(grouped.items()):
        matchup = {"opponent_bot_id": opponent, "opponent_archetype": archetype} if by_matchup else {}
        names = {card} if card is not None else set()
        rows.extend({**matchup, **row} for row in _card_rows(entries, names, card))
    source = _source_fields(archive)
    scope = ["card_winrate", source, bot_id, filters, card, exposure, by_matchup, example_limit, rows]
    page, next_cursor = _page(rows, limit, cursor, scope)
    if example_limit:
        for row in page:
            key = row.get("opponent_bot_id"), row.get("opponent_archetype")
            for label, examples in _card_examples(grouped[key], row["card"], example_limit).items():
                row[label]["examples"] = examples
    return {**source, "bot_id": bot_id, "unit": "game", "association": "descriptive",
            "exposure": exposure, "evidence": CARD_EXPOSURES[exposure], "filters": filters or {},
            "by_matchup": by_matchup, "total_rows": len(rows), "rows": page, "next_cursor": next_cursor}


def compact_game_history(archive, *, bot_id, game_id, limit=25, cursor=None, option_limit=5,
                         turn_min=None, turn_max=None, decision=None, mode="full"):
    """Give each page a standalone visible state and compact sequential changes."""
    projection = _game_projection(archive, bot_id=bot_id, game_id=game_id)
    return _compact_game_page(projection, _source_fields(archive), limit=limit, cursor=cursor, option_limit=option_limit,
                              turn_min=turn_min, turn_max=turn_max, decision=decision, mode=mode)


def _automatic_prompt(record):
    """Omit only evidenced forced passes or completions with no explicit strategy or failure."""
    if (record.get("rule_id") or record.get("guarded") or record.get("excluded_by")
            or record.get("accepted") is False or record.get("decision") in {"mulligan", "bottom"}):
        return False
    chosen = record.get("chosen") or {}
    options = record.get("options") or []
    return len(options) == 1 and options[0] == chosen and chosen.get("type") in {"pass", "done", "decline", "stop"}


def _inside_history_window(record, turn_min, turn_max, decision):
    if decision is not None and record.get("decision") != decision:
        return False
    if turn_min is None and turn_max is None:
        return True
    turn = record.get("turn")
    return type(turn) is int and (turn_min is None or turn >= turn_min) and (turn_max is None or turn <= turn_max)


def _compact_game_page(projection, source, *, limit=25, cursor=None, option_limit=5,
                       turn_min=None, turn_max=None, decision=None, mode="full"):
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("limit must be an integer from 1 to 50")
    if type(option_limit) is not int or not 0 <= option_limit <= 12:
        raise ValueError("option_limit must be an integer from 0 to 12")
    for field, value in (("turn_min", turn_min), ("turn_max", turn_max)):
        if value is not None and (type(value) is not int or value < 0):
            raise ValueError(f"{field} must be a nonnegative integer")
    if turn_min is not None and turn_max is not None and turn_min > turn_max:
        raise ValueError("turn_min cannot exceed turn_max")
    if decision is not None and (not isinstance(decision, str) or not decision.strip()):
        raise ValueError("decision must be a nonempty prompt name")
    if mode not in ("full", "focused"):
        raise ValueError("mode must be full or focused")
    row, bot_id, all_decisions = projection["game"], projection["bot_id"], projection["decisions"]
    filters = {field: value for field, value in (("turn_min", turn_min), ("turn_max", turn_max), ("decision", decision))
               if value is not None}
    if mode == "focused":
        filters["mode"] = mode
    matched = (all_decisions if not filters else
               [record for record in all_decisions if _inside_history_window(record, turn_min, turn_max, decision)])
    selected = [record for record in matched if not _automatic_prompt(record)] if mode == "focused" else matched
    scope = ["compact_game_history", source, bot_id, row, option_limit, selected]
    if filters:
        scope.append(filters)
    page, next_cursor = _page(selected, limit, cursor, scope)
    initial_state = page[0].get("observation", {}) if page else {}
    previous = initial_state
    compact = []
    for decision in page:
        state = decision.get("observation", {})
        item = {key: value for key, value in decision.items() if key not in {"observation", "options"}}
        if "options" in decision:
            item["option_count"] = len(decision["options"])
            if option_limit:
                item["options"] = decision["options"][:option_limit]
        changes = {key: value for key, value in state.items() if key not in previous or previous[key] != value}
        removed = sorted(previous.keys() - state.keys())
        if changes:
            item["state_changes"] = changes
        if removed:
            item["state_removed"] = removed
        compact.append(item)
        previous = state
    coverage = ({"filters": filters, "recorded_decisions": len(all_decisions), "matched_decisions": len(matched),
                 "omitted_automatic_decisions": len(matched) - len(selected)} if filters else {})
    return {**source, "bot_id": bot_id, "game": row, "format": "seat_trace_delta_v1", **coverage,
            "hand": projection["hand"] if cursor is None else None,
            "sideboard_changes": projection["sideboard_changes"], "initial_state": initial_state, "decisions": compact,
            "total_decisions": len(selected), "next_cursor": next_cursor}


def _batch_references(games):
    if not isinstance(games, list) or not 1 <= len(games) <= 9:
        raise ValueError("games must contain one to nine evidence references")
    allowed = {"game_id", "decision_id", "turn_min", "turn_max"}
    references = []
    for item in games:
        if not isinstance(item, dict) or item.keys() - allowed:
            raise ValueError("each game accepts game_id, decision_id, turn_min and turn_max")
        game_id = item.get("game_id")
        if not isinstance(game_id, str) or not game_id.strip():
            raise ValueError("each game requires a nonempty game_id")
        for field in allowed - {"game_id"}:
            if field in item and (type(item[field]) is not int or item[field] < 0):
                raise ValueError(f"{field} must be a nonnegative integer")
        if "decision_id" in item and ({"turn_min", "turn_max"} & item.keys()):
            raise ValueError("use either decision_id or a turn window for each game")
        if {"turn_min", "turn_max"} <= item.keys() and item["turn_min"] > item["turn_max"]:
            raise ValueError("turn_min cannot exceed turn_max")
        if item in references:
            raise ValueError("each evidence reference must be unique")
        references.append(item)
    return references


def _batch_game(projection, source, reference, decision_limit, option_limit):
    if "decision_id" in reference:
        row = _read_game_page(projection, decision_id=reference["decision_id"], limit=1)
        decisions = [{**record, "option_count": len(record.get("options", [])),
                      "options": record.get("options", [])[:option_limit]} for record in row["decisions"]]
        return {**row, "decisions": decisions}

    filters = {key: reference[key] for key in ("turn_min", "turn_max") if key in reference}
    query = {"mode": "focused", "limit": decision_limit, "option_limit": option_limit, **filters}
    row = _compact_game_page(projection, source, **query)
    if row["next_cursor"]:
        row["continue_with"] = {"game_id": reference["game_id"], "cursor": row["next_cursor"], **query}
    return row


def read_game_batch(archive, *, bot_id, games, limit=3, cursor=None, decision_limit=4, option_limit=4,
                    opponent_bot_id=None, project_game=None):
    """Read specific decisions or compact history excerpts for several references from one seat."""
    references = _batch_references(games)
    for field, value, low, high in (("limit", limit, 1, 9), ("decision_limit", decision_limit, 1, 8),
                                   ("option_limit", option_limit, 0, 12)):
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f"{field} must be an integer from {low} to {high}")
    source = _source_fields(archive)
    scope = ["read_game_batch", source, bot_id, opponent_bot_id, references, decision_limit, option_limit]
    projected, views = {}, {}

    while True:
        page, next_cursor = _page(references, limit, cursor, scope)
        for reference in page:
            key = _json_bytes(reference)
            if key in views:
                continue
            game_id = reference["game_id"]
            if game_id not in projected:
                projected[game_id] = (_game_projection(archive, bot_id=bot_id, game_id=game_id,
                                                       opponent_bot_id=opponent_bot_id)
                                      if project_game is None else project_game(game_id))
            views[key] = _batch_game(projected[game_id], source, reference, decision_limit, option_limit)
        result = {**source, "bot_id": bot_id, "total_references": len(references),
                  "games": [views[_json_bytes(reference)] for reference in page], "next_cursor": next_cursor}
        if len(json.dumps(result, ensure_ascii=False).encode()) <= RESULT_BYTES:
            return result
        if limit == 1:
            raise ValueError("One evidence reference exceeds the response limit. Lower option_limit or decision_limit.")
        limit = max(1, limit // 2)


def sample_judge_matches(archive, *, bot_id, seed, filters=None, per_outcome=DEFAULT_JUDGE_PER_OUTCOME):
    """Select completed match wins and losses without replacement."""
    if type(seed) is not int:
        raise ValueError("seed must be an explicit integer")
    if type(per_outcome) is not int or per_outcome < 1:
        raise ValueError("per_outcome must be a positive integer")
    by_outcome = {"win": [], "loss": []}
    for row, _, _, _ in _filtered(archive, bot_id, "match", filters):
        if row["outcome"] in by_outcome:
            by_outcome[row["outcome"]].append(row)

    source = _source_fields(archive)
    selected = []
    for outcome, matches in by_outcome.items():
        matches.sort(key=lambda row: sha256(_json_bytes([seed, source, bot_id, outcome, row["match_id"]])).digest())
        selected.extend(matches[:per_outcome])
    game_rows = {row["match_id"]: [] for row in selected}
    for row, _, _, _ in _records(archive, bot_id, "game", match_ids=game_rows.keys(), metadata_only=True):
        game_rows[row["match_id"]].append({key: row[key] for key in ("id", "game_number", "outcome", "play_draw", "turns")})
    sample = {**source, "bot_id": bot_id, "unit": "match", "sampling_seed": seed, "filters": filters or {},
              "eligible": {outcome: len(rows) for outcome, rows in by_outcome.items()},
              "shortfall": {outcome: max(0, per_outcome - len(rows)) for outcome, rows in by_outcome.items()},
              "matches": [{**row, "games": game_rows[row["match_id"]]} for row in selected]}
    if per_outcome != DEFAULT_JUDGE_PER_OUTCOME:
        sample["per_outcome"] = per_outcome
    return sample
