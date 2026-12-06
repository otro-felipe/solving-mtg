"""Summarize seat-visible decisions and compare observed choices in eligible games."""

from collections import Counter
from hashlib import sha256
import json

from .analytics import _BASE_METRICS, _filtered, _options, _page, _query_filters, _records, _scalars, _scope, _statistics
from .rule_analytics import _own_decisions, _source_fields


_OPTION_FIELDS = ("type", "card", "player", "zone", "controller", "index", "value", "action_kind")
_NON_CHOICES = {"stop", "unknown"}


def _option_key(option):
    return tuple((field, type(option[field]), option[field]) for field in _OPTION_FIELDS if field in option)


def _selectors(choices):
    if choices is None:
        return None
    if not isinstance(choices, list) or not 2 <= len(choices) <= 4:
        raise ValueError("choices must be a list of two to four labeled options")
    labels, option_keys = set(), set()
    for choice in choices:
        if not isinstance(choice, dict) or choice.keys() != {"label", "option"}:
            raise ValueError("each choice needs a label and an option selector")
        label, option = choice["label"], choice["option"]
        if not isinstance(label, str) or not label.strip() or label in labels:
            raise ValueError("choice labels must be nonempty and unique")
        labels.add(label)
        if not isinstance(option, dict) or not option or option.keys() - set(_OPTION_FIELDS):
            raise ValueError("option selectors must use supported exact option fields")
        for field, value in option.items():
            if field == "index":
                valid = type(value) is int and value >= 0
            elif field == "value":
                valid = type(value) in (bool, int, str)
            else:
                valid = isinstance(value, str) and bool(value.strip())
            if not valid:
                raise ValueError(f"invalid option selector field {field}")
        key = _option_key(option)
        if key in option_keys:
            raise ValueError("option selectors must be distinct")
        option_keys.add(key)
    return choices


def _meaningful_options(record):
    raw_options = record.get("options")
    if not isinstance(raw_options, list):
        return {}
    options = {}
    for raw_option in raw_options:
        if not isinstance(raw_option, dict):
            continue
        option = _options(raw_option)
        kind = option.get("type")
        if isinstance(kind, str) and kind and kind not in _NON_CHOICES:
            options.setdefault(_option_key(option), option)
    if len(options) < 2 or all(option["type"] == "pass" for option in options.values()):
        return {}
    return options


def _has_cost(costs, kind):
    return isinstance(costs, list) and any(
        isinstance(cost, dict) and (cost.get("kind") == kind or _has_cost(cost.get("alternatives"), kind))
        for cost in costs
    )


def _matches_prompt(record, decision=None, step=None, source_card=None, opponent_card=None,
                    your_turn=None, revolt=None, choice_reason=None, cost_kind=None):
    if decision is not None and record.get("decision") != decision:
        return False
    if step is not None and record.get("step") != step:
        return False
    if all(value is None for value in (source_card, opponent_card, your_turn, revolt, choice_reason, cost_kind)):
        return True
    view = record.get("observation")
    if not isinstance(view, dict):
        return False
    if any(expected is not None and view.get(field) != expected for field, expected in (
        ("source_card", source_card), ("your_turn", your_turn), ("revolt", revolt),
    )):
        return False
    if choice_reason is not None or cost_kind is not None:
        choice = view.get("choice_context")
        if (not isinstance(choice, dict) or (choice_reason is not None and choice.get("reason") != choice_reason)
                or (cost_kind is not None and not _has_cost(choice.get("costs"), cost_kind))):
            return False
    if opponent_card is None:
        return True
    battlefield = view.get("battlefield")
    return isinstance(battlefield, list) and any(
        isinstance(card, dict) and card.get("controller") == "opponent" and card.get("card") == opponent_card
        for card in battlefield
    )


def _origin(record):
    if record.get("guarded") is True:
        return "guard", None
    rule_id = record.get("rule_id")
    if isinstance(rule_id, str) and rule_id:
        return "rule", rule_id
    if record.get("overridden") is True:
        return "override", None
    return "fallback" if record.get("fallback") is True else "engine", None


def _example(row, record):
    source, rule_id = _origin(record)
    chosen = record.get("chosen")
    return {"game_id": row["id"], "decision_id": record["id"], "game_outcome": row["outcome"],
            **_scalars(record, ("decision", "step", "turn")), "source": source, "rule_id": rule_id,
            "chosen": _options(chosen) if isinstance(chosen, dict) else None}


def _choice_cohorts(options, choices):
    matches = [set() for _ in choices]
    for key, option in options.items():
        for cohort, choice in zip(matches, choices):
            if all(type(option.get(field)) is type(value) and option[field] == value
                   for field, value in choice["option"].items()):
                cohort.add(key)
    unique_options = set().union(*matches)
    if not all(matches) or len(unique_options) < len(choices):
        return None, False
    return matches, len(unique_options) < sum(map(len, matches))


def decision_stats(archive, *, bot_id, filters=None, decision=None, step=None, source_card=None,
                   opponent_card=None, your_turn=None, revolt=None, choice_reason=None, cost_kind=None,
                   choices=None, limit=20):
    """Count choices the engine offered. Outcome cohorts are descriptive, per game."""
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("limit must be an integer from 1 to 50")
    prompt_filters = {"decision": decision, "step": step, "source_card": source_card, "opponent_card": opponent_card}
    prompt_filters.update((key, value) for key, value in (("choice_reason", choice_reason), ("cost_kind", cost_kind))
                          if value is not None)
    for field, value in prompt_filters.items():
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise ValueError(f"{field} must be a nonempty string")
    for field, value in (("your_turn", your_turn), ("revolt", revolt)):
        if value is not None and type(value) is not bool:
            raise ValueError(f"{field} must be a boolean")
        if value is not None:
            prompt_filters[field] = value
    alternatives = _selectors(choices)
    coverage = dict.fromkeys(("eligible_games", "traced_games", "missing_trace_games", "recorded_prompts",
                              "matching_prompts", "discretionary_prompts", "discretionary_games"), 0)
    groups = {}
    qualifying_prompts = ambiguous_prompts = 0
    outcomes = [Counter() for _ in (alternatives or []) + [None, None]]
    examples = [[] for _ in outcomes]

    for row, game, seat, _ in _filtered(archive, bot_id, "game", filters):
        decisions = _own_decisions(game, seat)
        coverage["eligible_games"] += 1
        coverage["traced_games" if decisions else "missing_trace_games"] += 1
        coverage["recorded_prompts"] += len(decisions)
        discretionary = False
        first_qualifying = None
        for record in decisions:
            if not _matches_prompt(record, **prompt_filters):
                continue
            coverage["matching_prompts"] += 1
            options = _meaningful_options(record)
            if not options:
                continue
            discretionary = True
            coverage["discretionary_prompts"] += 1
            if alternatives is None:
                source, rule_id = _origin(record)
                kind, phase = (record.get(key) for key in ("decision", "step"))
                identity = (kind if isinstance(kind, str) else None, phase if isinstance(phase, str) else None,
                            rule_id, source)
                count, games, samples = groups.setdefault(identity, (Counter(), set(), []))
                count["decisions"] += 1
                games.add(row["id"])
                if len(samples) < 3:
                    samples.append(_example(row, record))
                continue
            matches, ambiguous = _choice_cohorts(options, alternatives)
            if ambiguous:
                ambiguous_prompts += 1
                continue
            if matches is None:
                continue
            qualifying_prompts += 1
            if first_qualifying is None or record["id"] < first_qualifying[0]["id"]:
                first_qualifying = record, matches

        coverage["discretionary_games"] += discretionary
        if first_qualifying is None:
            continue
        record, matches = first_qualifying
        selected = record.get("chosen")
        selected_key = _option_key(_options(selected)) if isinstance(selected, dict) else ()
        cohort = -1 if record.get("guarded") is True else next(
            (i for i, offered in enumerate(matches) if selected_key in offered), -2)
        outcomes[cohort][row["outcome"]] += 1
        if len(examples[cohort]) < limit:
            examples[cohort].append(_example(row, record))

    report = {**_source_fields(archive), "bot_id": bot_id, "filters": filters or {},
              **prompt_filters, "association": "descriptive", "coverage": coverage}
    if alternatives is None:
        ranked = sorted(groups.items(), key=lambda item: (-item[1][0]["decisions"],
                                                         tuple(value or "" for value in item[0])))
        report.update(total_groups=len(ranked), groups=[
            {"decision": kind, "step": phase, "rule_id": rule_id, "source": source,
             "decisions": count["decisions"], "games": len(games), "examples": samples}
            for (kind, phase, rule_id, source), (count, games, samples) in ranked[:limit]
        ])
        return report

    cohorts = [{"outcomes": _statistics(count, "game", _BASE_METRICS), "examples": samples}
               for count, samples in zip(outcomes, examples)]
    report["comparison"] = {
        "qualifying_prompts": qualifying_prompts,
        "qualifying_games": sum(cohort["outcomes"]["attempted"] for cohort in cohorts),
        "ambiguous_prompts": ambiguous_prompts,
        "choices": [{**choice, **cohort} for choice, cohort in zip(alternatives, cohorts)],
        "other": cohorts[-2], "guard": cohorts[-1],
    }
    return report


def _decision_row(row, record, *, chosen_card=None):
    raw_choice = record.get("chosen")
    if not isinstance(raw_choice, dict):
        return None
    chosen = {key: value for key, value in _options(raw_choice).items() if key in _OPTION_FIELDS}
    if chosen_card is not None and chosen.get("card") != chosen_card:
        return None
    if _option_key(chosen) not in _meaningful_options(record):
        return None
    mode = raw_choice.get("mode")
    if isinstance(mode, dict):
        chosen["mode"] = _scalars(mode, ("text", "additional_mana_cost"))
    observation = record.get("observation")
    observed_source = observation.get("source_card") if isinstance(observation, dict) else None
    source, rule_id = _origin(record)
    return {
        "opponent_bot_id": row["opponent_bot_id"], "opponent_archetype": row["opponent_archetype"],
        **_scalars(record, ("decision", "step")),
        "source": source, "source_card": observed_source if isinstance(observed_source, str) else None,
        "rule_id": rule_id, "chosen": chosen,
    }


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _decision_row_id(source, bot_id, metadata):
    return _digest(["decision-row-v1", source, bot_id, metadata])


def decision_matchup_stats(archive, *, bot_id, filters=None, decision=None, step=None, rule_id=None,
                           source_card=None, chosen_card=None, choice_reason=None, cost_kind=None, min_games=1, sort="win_rate",
                           limit=20, cursor=None, example_limit=1):
    """Report the outcomes of games with a concrete choice, using the acting seat's trace."""
    if type(limit) is not int or not 1 <= limit <= 50:
        raise ValueError("limit must be an integer from 1 to 50")
    if type(example_limit) is not int or not 0 <= example_limit <= 3:
        raise ValueError("example_limit must be an integer from 0 to 3")
    if type(min_games) is not int or min_games < 1:
        raise ValueError("min_games must be a positive integer")
    if sort not in ("win_rate", "delta", "activations"):
        raise ValueError("sort must be win_rate, delta or activations")
    for field, value in (("decision", decision), ("step", step), ("rule_id", rule_id),
                         ("source_card", source_card), ("chosen_card", chosen_card),
                         ("choice_reason", choice_reason), ("cost_kind", cost_kind)):
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise ValueError(f"{field} must be a nonempty string")
    strategy = _scope(archive, bot_id)[bot_id]
    titles = {rule["id"]: rule.get("title") for rule in strategy.get("rules", [])}
    archive_source = _source_fields(archive)
    groups, baselines = {}, {}
    for row, game, seat, _ in _filtered(archive, bot_id, "game", filters):
        opponent = row["opponent_bot_id"]
        baseline = baselines.setdefault(opponent, Counter())
        baseline[row["outcome"]] += 1
        counted = set()
        for record in _own_decisions(game, seat):
            if not _matches_prompt(record, decision, step, source_card, choice_reason=choice_reason, cost_kind=cost_kind):
                continue
            if rule_id is not None and _origin(record)[1] != rule_id:
                continue
            metadata = _decision_row(row, record, chosen_card=chosen_card)
            if metadata is None:
                continue
            key = _decision_row_id(archive_source, bot_id, metadata)
            group = groups.setdefault(key, {**metadata, "decision_row_id": key, "rule_title": titles.get(metadata["rule_id"]),
                                            "activations": 0, "outcomes": Counter(), "examples": []})
            group["activations"] += 1
            if key not in counted:
                counted.add(key)
                group["outcomes"][row["outcome"]] += 1
                if len(group["examples"]) < example_limit:
                    group["examples"].append(_example(row, record))

    rows = []
    for group in groups.values():
        stats = _statistics(group.pop("outcomes"), "game", _BASE_METRICS)
        if stats["games"] < min_games:
            continue
        baseline = _statistics(baselines[group["opponent_bot_id"]], "game", _BASE_METRICS)
        rows.append({**group, **stats, "matchup_games": baseline["games"], "matchup_win_rate": baseline["win_rate"],
                     "delta_win_rate": stats["win_rate"] - baseline["win_rate"]})
    order = {"win_rate": lambda row: row["win_rate"], "delta": lambda row: row["delta_win_rate"],
             "activations": lambda row: -row["activations"]}[sort]
    rows.sort(key=lambda row: (order(row), -row["games"], row["opponent_bot_id"], row["rule_id"] or ""))
    scope = ["decision-matchups", archive_source, bot_id, filters or {}, decision, step, rule_id, source_card, chosen_card,
             choice_reason, cost_kind,
             min_games, sort, example_limit, rows]
    page, next_cursor = _page(rows, limit, cursor, scope)
    return {
        **archive_source, "bot_id": bot_id, "ruleset_version": strategy.get("version"),
        "association": "descriptive", "unit": "game", "filters": filters or {}, "sort": sort,
        "min_games": min_games, "total_rows": len(rows), "rows": page, "next_cursor": next_cursor,
    }


def _sampling_anchor(row, game, seat, archive_source, bot_id, decision_row_id, rule_id, prompt_filters):
    def matches(record):
        if not _matches_prompt(record, **prompt_filters):
            return False
        if rule_id is not None:
            return _origin(record)[1] == rule_id
        metadata = _decision_row(row, record)
        return metadata is not None and _decision_row_id(archive_source, bot_id, metadata) == decision_row_id

    record = min((record for record in _own_decisions(game, seat) if matches(record)),
                 key=lambda record: record["id"], default=None)
    return _example(row, record) if record is not None else None


def _sample_game(row, anchor, match_outcome):
    return {"game_id": row["id"], "match_id": row["match_id"], "game_number": row["game_number"],
            "opponent_bot_id": row["opponent_bot_id"], "opponent_archetype": row["opponent_archetype"],
            "outcome": row["outcome"], "match_outcome": match_outcome, "anchor": anchor}


def sample_decision_evidence(archive, *, bot_id, unit, outcome, seed, filters=None, count=2,
                             decision_row_id=None, rule_id=None, choice_reason=None, cost_kind=None):
    """Sample unique completed games or BO3 by outcome and an own decision."""
    if unit not in ("game", "match") or outcome not in ("win", "loss", "draw"):
        raise ValueError("unit must be game or match and outcome must be win, loss or draw")
    if type(seed) is not int:
        raise ValueError("seed must be an explicit integer")
    if type(count) is not int or not 1 <= count <= 3:
        raise ValueError("count must be an integer from 1 to 3")
    if (decision_row_id is None) == (rule_id is None):
        raise ValueError("provide exactly one of decision_row_id and rule_id")
    for field, value in (("decision_row_id", decision_row_id), ("rule_id", rule_id),
                         ("choice_reason", choice_reason), ("cost_kind", cost_kind)):
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise ValueError(f"{field} must be a nonempty string")

    archive_source = _source_fields(archive)
    prompt_filters = {key: value for key, value in (("choice_reason", choice_reason), ("cost_kind", cost_kind))
                      if value is not None}
    expected, _ = _query_filters(filters, "game")
    matchup = {key: expected[key] for key in ("match_id", "opponent_bot_id", "opponent_archetype") if key in expected}
    match_filters = {**matchup, "outcome": outcome} if unit == "match" else matchup
    matches = {row["match_id"]: row for row, _, _, _ in _filtered(archive, bot_id, "match", match_filters)}

    # The BO3 outcome and any game filters independently define membership and anchor eligibility.
    candidates, anchors = {}, {}
    for row, game, seat, _ in _filtered(archive, bot_id, "game", filters, match_ids=matches.keys()):
        if unit == "game" and row["outcome"] != outcome:
            continue
        anchor = _sampling_anchor(row, game, seat, archive_source, bot_id, decision_row_id, rule_id, prompt_filters)
        if anchor is None:
            continue
        match_id, game_id = row["match_id"], row["id"]
        anchors[game_id] = anchor
        key = match_id if unit == "match" else game_id
        candidates[key] = matches[match_id] if unit == "match" else _sample_game(row, anchor, matches[match_id]["outcome"])

    def rank(identifier):
        return _digest(["decision-sample-v1", seed, archive_source, bot_id, unit, outcome, identifier])

    selected = sorted(candidates, key=rank)[:count]
    samples = [candidates[identifier] for identifier in selected]
    if unit == "match" and selected:
        game_rows = {identifier: [] for identifier in selected}
        for row, _, _, _ in _records(archive, bot_id, "game", match_ids=game_rows.keys(),
                                     metadata_only=True, filters=matchup):
            match_id = row["match_id"]
            game_rows[match_id].append(_sample_game(row, anchors.get(row["id"]), matches[match_id]["outcome"]))
        samples = [{**sample, "games": sorted(game_rows[sample["match_id"]], key=lambda item: item["game_number"])}
                   for sample in samples]
    selector = {"rule_id": rule_id} if rule_id is not None else {"decision_row_id": decision_row_id}
    return {**archive_source, "bot_id": bot_id, "unit": unit, "outcome": outcome, "selector": {**selector, **prompt_filters},
            "filters": filters or {}, "sampling_seed": seed, "requested": count,
            "total_eligible": len(candidates), "samples": samples}
