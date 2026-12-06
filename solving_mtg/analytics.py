"""Read-only analytics for a closed tournament round, projected to one bot's seat."""

from base64 import urlsafe_b64decode, urlsafe_b64encode
from binascii import Error as Base64Error
from collections import Counter
from hashlib import sha256
import json

from .tournament import indexed_matches


_HAND_STAGES = {"initial_7", "kept_pre_bottom", "kept_post_bottom"}
_PRESENCES = ("contains", "without", "unknown")
_OUTCOMES = {"win", "draw", "loss", "incomplete"}
_COMMON_FIELDS = {"outcome", "status", "opponent_archetype", "opponent_bot_id", "ruleset_version", "match_id"}
_GAME_FIELDS = {"game_number", "play_draw", "sideboarded"}
_BASE_METRICS = ("wins", "draws", "losses", "win_rate")


def _scope(round_data, bot_id):
    if round_data.get("status") != "closed":
        raise ValueError("only a closed round can be queried")
    rulesets = round_data.get("rulesets", {})
    if not isinstance(bot_id, str) or bot_id not in rulesets:
        raise ValueError("bot_id must identify a participant in this round")
    return rulesets


def _at_seat(items, seat):
    if isinstance(items, list) and seat < len(items):
        return items[seat]
    return None


def _outcome(result, seat):
    if result.get("status") != "complete":
        return "incomplete"
    winner = result.get("winner")
    if winner is None:
        return "draw"
    return "win" if winner == seat else "loss"


def _main_deck(game, seat):
    deck = _at_seat(game.get("request", {}).get("decks"), seat)
    return Counter(deck["main"]) if isinstance(deck, dict) and "main" in deck else None


def _sideboard_changes(game, initial_main, seat):
    current = _main_deck(game, seat)
    if initial_main is None or current is None:
        return None
    return {"in": dict(current - initial_main), "out": dict(initial_main - current)}


def _records(round_data, bot_id, unit, *, game_id=None, match_ids=None, metadata_only=False, filters=None):
    rulesets = _scope(round_data, bot_id)
    filters = filters or {}
    if "match_id" in filters:
        requested = {filters["match_id"]}
        match_ids = requested if match_ids is None else requested.intersection(match_ids)
    for confrontation in round_data.get("confrontations", []):
        bots = confrontation["bots"]
        if bot_id not in bots:
            continue
        seat = bots.index(bot_id)
        opponent = bots[1 - seat]
        opponent_archetype = rulesets.get(opponent, {}).get("archetype")
        if filters.get("opponent_bot_id", opponent) != opponent or filters.get("opponent_archetype", opponent_archetype) != opponent_archetype:
            continue
        for match in indexed_matches(confrontation.get("matches", []), game_id=game_id, match_ids=match_ids,
                                     metadata_only=metadata_only or unit == "match"):
            summary = {
                "match_id": match["id"],
                "opponent_bot_id": opponent,
                "opponent_archetype": opponent_archetype,
                "ruleset_version": rulesets[bot_id].get("version"),
            }
            if unit == "match":
                yield {**summary, "status": match["status"], "outcome": _outcome(match, seat)}, None, seat, None
                continue
            games = match.get("games", [])
            initial_main = _main_deck(games[0], seat) if games else None
            for game in games:
                if game_id is not None and game["id"] != game_id:
                    continue
                first = game.get("request", {}).get("first", game.get("first"))
                play_draw = ("play" if first == seat else "draw") if first in (0, 1) else None
                changes = _sideboard_changes(game, initial_main, seat)
                yield {
                    **summary,
                    "id": game["id"],
                    "status": game["status"],
                    "outcome": _outcome(game, seat),
                    "game_number": game["game_number"],
                    "turns": game.get("turns"),
                    "play_draw": play_draw,
                    "sideboarded": any(changes.values()) if changes is not None else None,
                }, game, seat, changes


def _hand_condition(value, *, filtering):
    allowed = {"hand_stage", "contains", "min_copies"} | ({"presence"} if filtering else set())
    if not isinstance(value, dict) or value.keys() - allowed:
        raise ValueError("invalid hand condition")
    stage = value.get("hand_stage")
    if not isinstance(stage, str) or stage not in _HAND_STAGES:
        raise ValueError("invalid hand_stage")
    card = value.get("contains")
    if not isinstance(card, str) or not card.strip():
        raise ValueError("contains must be a card name")
    copies = value.get("min_copies", 1)
    if type(copies) is not int or copies < 1:
        raise ValueError("min_copies must be a positive integer")
    presence = value.get("presence", "contains")
    if presence not in _PRESENCES:
        raise ValueError("invalid hand presence")
    return stage, card, copies, presence


def _names(items):
    return list(items) if isinstance(items, list) and all(isinstance(card, str) for card in items) else None


def _hand_presence(game, seat, condition):
    stage, card, min_copies, _ = condition
    hand = _at_seat(game.get("hands"), seat)
    cards = _names(hand.get(stage)) if isinstance(hand, dict) else None
    if cards is None:
        return "unknown"
    return "contains" if cards.count(card) >= min_copies else "without"


def _fields(unit):
    if unit == "game":
        return _COMMON_FIELDS | _GAME_FIELDS
    if unit == "match":
        return _COMMON_FIELDS
    raise ValueError("unit must be game or match")


def _query_filters(filters, unit):
    if filters is None:
        filters = {}
    fields = _fields(unit)
    if not isinstance(filters, dict):
        raise ValueError("filters must be an object")
    unsupported = filters.keys() - (fields | ({"hand"} if unit == "game" else set()))
    if unsupported:
        raise ValueError(f"unsupported {unit} filters: {', '.join(sorted(unsupported))}")
    direct = {key: value for key, value in filters.items() if key != "hand"}
    for key, value in direct.items():
        if key in {"sideboarded", "game_number", "ruleset_version"}:
            expected = {"sideboarded": (bool,), "game_number": (int,), "ruleset_version": (int, str)}[key]
            if type(value) not in expected or (key == "game_number" and value < 1):
                raise ValueError(f"invalid {key} filter")
        elif not isinstance(value, str) or not value:
            raise ValueError(f"invalid {key} filter")
    if direct.get("outcome", "win") not in _OUTCOMES or direct.get("play_draw", "play") not in {"play", "draw"}:
        raise ValueError("invalid outcome or play_draw filter")
    hand = _hand_condition(filters["hand"], filtering=True) if "hand" in filters else None
    return direct, hand


def _filtered(round_data, bot_id, unit, filters, *, match_ids=None):
    expected, hand = _query_filters(filters, unit)
    for row, game, seat, changes in _records(round_data, bot_id, unit, filters=expected, match_ids=match_ids):
        if any(row[key] != value for key, value in expected.items()):
            continue
        if hand is not None and _hand_presence(game, seat, hand) != hand[3]:
            continue
        yield row, game, seat, changes


def _group_keys(group_by, unit):
    if group_by is None:
        return []
    if not isinstance(group_by, list):
        raise ValueError("group_by must be a list")
    groups = {}
    for item in group_by:
        if isinstance(item, dict) and unit == "game":
            name, source = "hand_presence", _hand_condition(item, filtering=False)
        elif isinstance(item, str) and item in _fields(unit):
            name, source = item, item
        else:
            raise ValueError(f"unsupported {unit} grouping")
        if name in groups:
            raise ValueError(f"duplicate grouping {name}")
        groups[name] = source
    return list(groups.items())


def _metric_names(metrics, unit):
    if metrics is None:
        return _BASE_METRICS
    allowed = {*_BASE_METRICS, "attempted", "incomplete", "games" if unit == "game" else "matches"}
    if not isinstance(metrics, list) or not all(isinstance(value, str) for value in metrics):
        raise ValueError("metrics must be a list of strings")
    invalid = set(metrics) - allowed
    if invalid:
        raise ValueError(f"unsupported metrics: {', '.join(sorted(invalid))}")
    return metrics


def _statistics(counter, unit, metrics):
    wins, draws, losses = (counter[status] for status in ("win", "draw", "loss"))
    complete = wins + draws + losses
    measures = {"wins": wins, "draws": draws, "losses": losses, "win_rate": wins / complete if complete else None}
    result = {
        "attempted": complete + counter["incomplete"],
        "games" if unit == "game" else "matches": complete,
        "incomplete": counter["incomplete"],
    }
    result.update({key: measures[key] for key in metrics if key in measures})
    return result


def query_round(round_data, *, bot_id, unit="game", filters=None, group_by=None, metrics=None):
    """Aggregate eligible outcomes. Win rates are fractions; failures are reported separately."""
    groups = _group_keys(group_by, unit)
    metrics = _metric_names(metrics, unit)
    names = [name for name, _ in groups]
    grouped = {(value,): Counter() for value in _PRESENCES} if names == ["hand_presence"] else {}
    total = Counter()
    for row, game, seat, _ in _filtered(round_data, bot_id, unit, filters):
        outcome = row["outcome"]
        total[outcome] += 1
        if groups:
            category = tuple(_hand_presence(game, seat, source) if name == "hand_presence" else row[source]
                             for name, source in groups)
            grouped.setdefault(category, Counter())[outcome] += 1
    return {
        "round": round_data["round"], "bot_id": bot_id, "unit": unit,
        "filters": filters or {}, "group_by": group_by or [],
        "total": _statistics(total, unit, metrics),
        "groups": [{"key": dict(zip(names, key)), **_statistics(value, unit, metrics)} for key, value in grouped.items()],
    }


def _json_bytes(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def _page(items, limit, cursor, scope):
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("limit must be an integer from 1 to 200")
    digest = sha256(_json_bytes(scope)).hexdigest()
    offset = 0
    if cursor is not None:
        try:
            token = json.loads(urlsafe_b64decode(cursor))
            offset = token["offset"]
            if token["scope"] != digest or type(offset) is not int or not 0 < offset < len(items):
                raise ValueError("cursor scope or offset does not match")
        except (ValueError, TypeError, KeyError, UnicodeError, Base64Error) as exc:
            raise ValueError("invalid cursor for this query") from exc
    end = offset + limit
    next_cursor = None
    if end < len(items):
        next_cursor = urlsafe_b64encode(_json_bytes({"scope": digest, "offset": end})).decode()
    return items[offset:end], next_cursor


def find_games(round_data, *, bot_id, filters=None, sample="sequential", seed=None, limit=20, cursor=None):
    """List games or traverse a repeatable shuffled sample without replacement."""
    if sample not in ("sequential", "random"):
        raise ValueError("sample must be sequential or random")
    if (sample == "random" and type(seed) is not int) or (sample == "sequential" and seed is not None):
        raise ValueError("seed must be an integer for random sampling only")
    rows = [row for row, _, _, _ in _filtered(round_data, bot_id, "game", filters)]
    if sample == "random":
        rows.sort(key=lambda row: sha256(_json_bytes([seed, row["id"]])).digest())
    scope = ["games", round_data["round"], bot_id, filters or {}, sample, seed, rows]
    page, next_cursor = _page(rows, limit, cursor, scope)
    return {"round": round_data["round"], "bot_id": bot_id, "matched": len(rows), "sample": sample,
            "sampling_seed": seed, "filters": filters or {}, "games": page, "next_cursor": next_cursor}


def _scalars(record, fields):
    return {
        key: record[key] for key in fields
        if key in record and type(record[key]) in (str, int, bool, float, type(None))
    }


def _hand_evidence(record):
    if not isinstance(record, dict):
        return None
    hand = {stage: cards for stage in sorted(_HAND_STAGES) if (cards := _names(record.get(stage))) is not None}
    redraws = record.get("mulligan_draws")
    if isinstance(redraws, list) and all(_names(draw) is not None for draw in redraws):
        hand["mulligan_draws"] = [list(draw) for draw in redraws]
    return hand


def _options(record):
    return _scalars(record, ("id", "type", "card", "player", "controller", "index", "zone", "value", "action_kind"))


def _resource_cost(record):
    if not isinstance(record, dict) or not isinstance(record.get("kind"), str):
        return None
    cost = _scalars(record, ("kind", "amount", "mana"))
    if isinstance(record.get("reduction"), dict):
        cost["reduction"] = _scalars(record["reduction"], ("announced_x", "generic_before", "per_card",
            "max_useful_exiles", "generic_saved", "redundant_cards"))
    alternatives = record.get("alternatives")
    if isinstance(alternatives, list):
        cost["alternatives"] = [_scalars(item, ("kind", "amount", "mana")) for item in alternatives
                                if isinstance(item, dict) and isinstance(item.get("kind"), str)]
    return cost


def _costs(record, field, output):
    values = record.get(field)
    if isinstance(values, list):
        output[field] = [cost for value in values if (cost := _resource_cost(value)) is not None]


def _choice_context(record):
    if not isinstance(record, dict):
        return None
    context = _scalars(record, ("reason", "stage", "source_controller", "affected_card"))
    _costs(record, "costs", context)
    if (names := _names(record.get("offered_cards"))) is not None:
        context["offered_cards"] = names
    return context or None


_PUBLIC_TARGET_ZONES = ("battlefield", "graveyard", "stack", "exile", "command")
_RELATIVE_SEATS = ("self", "opponent")


def _selection_context(record):
    if not isinstance(record, dict) or record.get("kind") not in ("untap_permanents", "targets", "cards"):
        return None
    context = {"kind": record["kind"]}
    for field in ("minimum", "maximum", "selected_count"):
        value = record.get(field)
        if (type(value) is int and value >= 0) or (field == "maximum" and field in record and value is None):
            context[field] = value
    if not isinstance(record.get("selected"), list):
        return context
    selected = []
    for target in record["selected"]:
        if not isinstance(target, dict):
            continue
        if target.get("kind") == "player" and target.get("player") in _RELATIVE_SEATS:
            selected.append({"kind": "player", "player": target["player"]})
        elif target.get("kind") == "card":
            card = {"kind": "card"}
            controller, zone = target.get("controller"), target.get("zone")
            if controller in _RELATIVE_SEATS:
                card["controller"] = controller
            if zone in (*_PUBLIC_TARGET_ZONES, "hand", "library", "outside"):
                card["zone"] = zone
            if (zone in _PUBLIC_TARGET_ZONES or controller == "self") and isinstance(target.get("card"), str):
                if not (target.get("face_down") or target.get("exiled_face_down")):
                    card["card"] = target["card"]
            selected.append(card)
    context["selected"] = selected
    return context


def _public_targets(records):
    targets = []
    for target in records if isinstance(records, list) else []:
        if not isinstance(target, dict):
            continue
        if target.get("type") == "player" and target.get("player") in _RELATIVE_SEATS:
            targets.append({"type": "player", "player": target["player"]})
        elif (target.get("type") == "card" and target.get("zone") in _PUBLIC_TARGET_ZONES
              and target.get("controller") in _RELATIVE_SEATS):
            public = _scalars(target, ("type", "zone", "controller"))
            if not (target.get("face_down") or target.get("exiled_face_down")) and isinstance(target.get("card"), str):
                public["card"] = target["card"]
            targets.append(public)
    return targets


def _combat_permanent(record):
    return _scalars(record, ("permanent_id", "card", "controller", "loyalty")) if isinstance(record, dict) else {}


def _visible_combat(record):
    if not isinstance(record, dict):
        return {}
    result = _scalars(record, ("attacking", "blocked", "minimum_blockers"))
    if isinstance(defender := record.get("defender"), dict) and defender.get("player") in _RELATIVE_SEATS:
        if defender.get("type") == "player":
            result["defender"] = _scalars(defender, ("type", "player"))
        elif defender.get("type") == "permanent" and (permanent := _combat_permanent(defender.get("permanent"))):
            result["defender"] = {**_scalars(defender, ("type", "player")), "permanent": permanent}
    for field in ("blocking", "blocked_by"):
        if isinstance(roles := record.get(field), list):
            result[field] = [permanent for item in roles if (permanent := _combat_permanent(item))]
    return result


def _stack_with_targets(records):
    if not isinstance(records, list):
        return []
    return [{**_scalars(record, ("card", "controller", "kind")), "targets": targets}
            for record in records if isinstance(record, dict) and record.get("zone") == "stack"
            and (targets := _public_targets(record.get("targets")))]


def _visible_card(record):
    card = _scalars(record, ("card", "controller", "kind", "zone", "power", "toughness", "tapped",
                             "summoning_sick", "mana_value", "token", "ward", "loyalty", "permanent_id"))
    for field in ("types", "produces", "keywords"):
        if (names := _names(record.get(field))) is not None:
            card[field] = names
    _costs(record, "ward_costs", card)
    if (combat := _visible_combat(record.get("combat"))):
        card["combat"] = combat
    if record.get("zone") == "stack" and (targets := _public_targets(record.get("targets"))):
        card["targets"] = targets
    return card


def _visible_combat_damage(record):
    if not isinstance(record, dict) or not (source := _combat_permanent(record.get("source"))):
        return {}
    recipients = record.get("recipients")
    if not isinstance(recipients, list):
        return {}
    visible = []
    for recipient in recipients:
        if not isinstance(recipient, dict):
            continue
        permanent = _combat_permanent(recipient.get("permanent"))
        amount = recipient.get("amount")
        if permanent and type(amount) is int and amount >= 0:
            visible.append({"permanent": permanent, "amount": amount})
    return {"source": source, "recipients": visible}


def _visible_option(option):
    output = _options(option)
    if isinstance(option.get("ability_text"), str):
        output["ability_text"] = option["ability_text"]
    if isinstance(option.get("mode"), dict):
        output["mode"] = _scalars(option["mode"], ("text", "additional_mana_cost", "mana_affordable"))
    output.update(_scalars(option, ("legendary", "same_name_on_battlefield", "same_name_on_battlefield_targeted_by_opponent",
                                    "mana_affordable", "mana_affordable_without_reduction")))
    if (types := _names(option.get("card_types"))) is not None:
        output["card_types"] = types
    if (mana := _names(option.get("spendable_mana"))) is not None and all(symbol in ("W", "U", "B", "R", "G", "C") for symbol in mana):
        output["spendable_mana"] = mana
    if isinstance(option.get("battlefield"), dict):
        output["battlefield"] = _visible_card(option["battlefield"])
    if (cost := _resource_cost(option.get("choice_cost"))) is not None:
        output["choice_cost"] = cost
    _costs(option, "additional_costs", output)
    if (damage := _visible_combat_damage(option.get("combat_damage"))):
        output["combat_damage"] = damage
    return output


def _manabase_context(record):
    if not isinstance(record, dict) or type(record.get("version")) is not int or record["version"] != 1:
        return None
    colors = "WUBRGC"
    restrictions = ("unrestricted", "creature_spell", "land_ability")
    fields = ("own_turn", "opening_lands", "lands_seen", "lands_drawn", "lands_played", "lands_entered_untapped")
    context = {"version": 1}
    context.update({key: value for key in fields if type(value := record.get(key)) is int and value >= 0})
    if record.get("coverage") in ("exact", "partial"):
        context["coverage"] = record["coverage"]
    if isinstance(pool := record.get("pool"), dict):
        context["pool"] = {color: value for color in colors
                           if type(value := pool.get(color)) is int and value >= 0}
    if (unsupported := _names(record.get("unsupported_sources"))) is not None:
        context["unsupported_sources"] = unsupported
    if isinstance(sources := record.get("sources"), list):
        visible = []
        for source in sources:
            if not isinstance(source, dict) or not isinstance(source.get("options"), list):
                continue
            options = []
            for option in source["options"]:
                if not isinstance(option, dict) or option.get("restriction") not in restrictions:
                    continue
                mana = option.get("mana")
                if isinstance(mana, list) and len(mana) == len(colors) and all(
                    type(amount) is int and amount >= 0 for amount in mana
                ):
                    options.append({"mana": list(mana), "restriction": option["restriction"]})
            card = source.get("card")
            visible.append({"card": card if isinstance(card, str) else None, "options": options})
        context["sources"] = visible
    return context


def _decision(record, *, include_manabase=False):
    output = _scalars(record, ("id", "decision", "rule_id", "turn", "step", "fallback", "accepted", "guarded"))
    if isinstance(preference := record.get("preference"), dict):
        output["preference"] = _scalars(preference, ("rank", "card_group", "group_position", "next_option_id"))
    if isinstance(exclusions := record.get("policy_exclusions"), list):
        output["policy_exclusions"] = [
            _scalars(item, ("card", "reason")) for item in exclusions
            if isinstance(item, dict) and isinstance(item.get("card"), str)
            and item.get("reason") == "terminal_mana_payment"
        ]
    if (rules := _names(record.get("excluded_by"))) is not None:
        output["excluded_by"] = rules
    if isinstance(record.get("options"), list):
        output["options"] = [_visible_option(option) for option in record["options"] if isinstance(option, dict)]
    if isinstance(record.get("chosen"), dict):
        output["chosen"] = _visible_option(record["chosen"])
    view = record.get("observation")
    if isinstance(view, dict):
        observation = _scalars(view, ("own_life", "opponent_life", "opponent_archetype", "archetype_basis",
                                      "source_card", "your_turn", "on_play", "own_mana_pool", "opponent_hand_count",
                                      "revolt", "remaining_mana_cost", "announcing_x"))
        for field in ("own_hand", "seen_opponent", "revealed_opponent", "archetype_evidence"):
            if (names := _names(view.get(field))) is not None:
                observation[field] = names
        for field in ("battlefield", "stack", "graveyard"):
            if isinstance(view.get(field), list):
                observation[field] = [_visible_card(card) for card in view[field] if isinstance(card, dict)]
        if (context := _choice_context(view.get("choice_context"))) is not None:
            observation["choice_context"] = context
        if (selection := _selection_context(view.get("selection"))) is not None:
            observation["selection"] = selection
        if include_manabase:
            if (manabase := _manabase_context(view.get("manabase"))) is not None:
                observation["manabase"] = manabase
        output["observation"] = observation
    return output


def _game_projection(round_data, *, bot_id, game_id, opponent_bot_id=None):
    filters = {"opponent_bot_id": opponent_bot_id} if opponent_bot_id is not None else None
    for row, game, seat, changes in _records(round_data, bot_id, "game", game_id=game_id, filters=filters):
        decisions = [_decision(item, include_manabase=True) for item in game.get("decisions") or [] if isinstance(item, dict)
                     and type(item.get("seat")) is int and item["seat"] == seat and type(item.get("id")) is int]
        hand = _hand_evidence(_at_seat(game.get("hands"), seat))
        return {"round": round_data["round"], "bot_id": bot_id, "game": row, "hand": hand,
                "seen_opponent": _names(_at_seat(game.get("seen"), seat)),
                "sideboard_changes": changes, "decisions": decisions}
    raise ValueError("game does not belong to the requested bot and round")


def _read_game_page(projection, *, decision_id=None, cursor=None, limit=30):
    if decision_id is not None and cursor is not None:
        raise ValueError("decision_id cannot be combined with a cursor")
    decisions = projection["decisions"]
    if decision_id is not None:
        decisions = [item for item in decisions if str(item.get("id")) == str(decision_id)]
        if not decisions:
            raise ValueError("decision was not recorded for this seat")
    scope = ["decisions", projection["round"], projection["bot_id"], projection["game"], decisions]
    page, next_cursor = _page(decisions, limit, cursor, scope)
    return {**projection, "decisions": page, "next_cursor": next_cursor}


def read_game(round_data, *, bot_id, game_id, decision_id=None, cursor=None, limit=30):
    """Read a decision or page of decisions from one bot's recorded perspective."""
    projection = _game_projection(round_data, bot_id=bot_id, game_id=game_id)
    return _read_game_page(projection, decision_id=decision_id, cursor=cursor, limit=limit)
