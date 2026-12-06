"""Read-only opening-hand scenarios for the registered list and standalone sideboard plans."""

from copy import deepcopy

from .tournament import _name, _sideboard, _validated_deck, validate_ruleset


def _probabilities(main, requirements, turns, max_mulligans):
    from .probabilities import analyze_probabilities

    return analyze_probabilities(main, requirements, turns, max_mulligans)


def _candidate_plans(plans, deck):
    if plans is None:
        return []
    if not isinstance(plans, list) or len(plans) > 8:
        raise ValueError("sideboard_plans must be a list of up to eight candidates")
    if any(not isinstance(plan, dict) or set(plan) != {"id", "in", "out"} for plan in plans):
        raise ValueError("candidate sideboard plans require exactly id, in, and out")
    return validate_ruleset({"id": "mulligan-lab", "archetype": "candidate", "version": 1,
                             "rules": [], "sideboard": plans}, deck)["sideboard"]


def _apply_plan(deck, plan, *, assumed_archetype=None):
    scenario_deck = deepcopy(deck)
    applied = _sideboard(scenario_deck, [plan], set(), seen=[], belief=assumed_archetype)
    return scenario_deck if applied is not None else None


def _scenario(identifier, source, deck, plan=None):
    changes = {field: plan.get(field, {}) for field in ("in", "out")} if plan is not None else {}
    return ({"id": identifier, "source": source, "main_size": sum(deck["main"].values()), **changes}, deck["main"])


def _frozen_plan_scenarios(deck, plans, assumed_archetype):
    scenarios, skipped = [], []
    for plan in plans:
        identifier = plan["id"]
        when = plan.get("when", {})
        if required := when.get("opponent_has_played"):
            skipped.append({"id": identifier, "reason": "missing_public_evidence", "required_public_cards": required})
        elif (required := when.get("opponent_is_archetype")) is not None and required.casefold() != assumed_archetype.casefold():
            skipped.append({"id": identifier, "reason": "archetype_mismatch", "required_archetype": required})
        elif (postboard := _apply_plan(deck, plan, assumed_archetype=assumed_archetype)) is None:
            skipped.append({"id": identifier, "reason": "unavailable_from_registered_list"})
        else:
            scenario, main = _scenario(identifier, "frozen_sideboard", postboard, plan)
            scenarios.append(({**scenario, "when": when}, main))
    return scenarios, skipped


def mulligan_lab(tournament, *, bot_id, requirements, turns=None, max_mulligans=2, round_number=None,
                 opponent_bot_id=None, sideboard_plans=None):
    """Evaluate the registered main and independent postboard variants without running or changing a round."""
    _name(bot_id, "bot_id")
    if (round_number is None) != (opponent_bot_id is None):
        raise ValueError("supply both round_number and opponent_bot_id to look up frozen sideboard plans")
    if turns is not None and (not isinstance(turns, list) or len(turns) > 12
                              or any(type(turn) is not int or not 1 <= turn <= 12 for turn in turns)):
        raise ValueError("turns must be a list of up to twelve integers between 1 and 12")

    registered = tournament.settings()["decks"]
    if bot_id not in registered:
        raise ValueError(f"unknown bot: {bot_id}")
    archive, opponent_archetype, frozen_ruleset = None, None, None
    frozen_status = "not_requested"
    if opponent_bot_id is not None:
        _name(opponent_bot_id, "opponent_bot_id")
        if opponent_bot_id == bot_id or opponent_bot_id not in registered:
            raise ValueError("opponent_bot_id must name a different registered bot")
        archive = tournament._round(round_number)
        frozen_status = "not_frozen" if archive["status"] == "draft" else "available"
    decks = (archive.get("settings", {}).get("decks", registered) if archive is not None else registered)
    initial = _validated_deck(decks[bot_id])
    candidates = _candidate_plans(sideboard_plans, initial)

    scenarios = [_scenario("preboard", "registered_main", initial)]
    skipped, first_frozen = [], None
    if frozen_status == "available":
        selected = archive["rulesets"][bot_id]
        frozen_ruleset = {"id": selected["id"], "version": selected["version"]}
        opponent_archetype = archive["rulesets"][opponent_bot_id]["archetype"]
        frozen, skipped = _frozen_plan_scenarios(initial, selected.get("sideboard", []), opponent_archetype)
        scenarios.extend(frozen)
        if frozen:
            first_frozen = frozen[0][0]["id"]

    for plan in candidates:
        if (postboard := _apply_plan(initial, plan)) is None:
            raise ValueError(f"candidate sideboard plan {plan['id']} cannot be applied to the registered main and sideboard")
        scenarios.append(_scenario(plan["id"], "candidate_sideboard", postboard, plan))

    estimates, reports = {}, []
    for scenario, main in scenarios:
        key = tuple(sorted(main.items()))
        if key not in estimates:
            estimates[key] = _probabilities(main, requirements, turns, max_mulligans)
        reports.append({**scenario, "probabilities": estimates[key]})
    return {
        "bot_id": bot_id, "round_number": round_number, "opponent_bot_id": opponent_bot_id,
        "opponent_archetype": opponent_archetype, "frozen_status": frozen_status, "frozen_ruleset": frozen_ruleset,
        "first_applicable_frozen_plan": first_frozen, "scenarios": reports, "skipped_frozen_plans": skipped,
        "assumptions": {"sideboard_start": "registered_list", "observed_opponent_cards": [],
                        "opponent_archetype_basis": "hypothetically_identified" if opponent_archetype else None},
    }
