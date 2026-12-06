"""Run paired BO3 experiments off the official tournament ledger."""

from collections import Counter
from random import Random

from .tournament import play_match, validate_ruleset


_MAX_MATCHES_PER_ARM = 1000
_BOOTSTRAP_REPLICATES = 2000


def _report(arm, seat, version):
    statuses = Counter(match["status"] for match in arm)
    complete = [match for match in arm if match["status"] == "complete"]
    wins = sum(match["winner"] == seat for match in complete)
    draws = sum(match["winner"] is None for match in complete)
    return {
        "ruleset_version": version,
        "attempted": len(arm),
        "matches": len(complete),
        "wins": wins,
        "draws": draws,
        "losses": len(complete) - wins - draws,
        "win_rate": wins / len(complete) if complete else None,
        "incomplete": len(arm) - len(complete),
        "incomplete_by_status": {status: count for status, count in sorted(statuses.items()) if status != "complete"},
    }


def _paired_comparison(arms, seat, seed):
    baseline, candidate = arms
    blocks = zip(baseline[::2], baseline[1::2], candidate[::2], candidate[1::2])
    complete = [block for block in blocks if all(match["status"] == "complete" for match in block)]
    differences = [
        (sum(match["winner"] == seat for match in (new_play, new_draw))
         - sum(match["winner"] == seat for match in (old_play, old_draw))) / 2
        for old_play, old_draw, new_play, new_draw in complete
    ]
    count = len(differences)
    attempted = len(baseline) // 2
    ci = None
    reason = "insufficient_complete_blocks" if count < 2 else None
    if count >= 2 and len(set(differences)) == 1:
        reason = "no_observed_block_variation"
    if reason is None:
        sampler = Random(f"paired-block-bootstrap:{seed}")
        samples = sorted(sum(sampler.choices(differences, k=count)) / count for _ in range(_BOOTSTRAP_REPLICATES))
        ci = [samples[(_BOOTSTRAP_REPLICATES - 1) // 40], samples[(_BOOTSTRAP_REPLICATES - 1) * 39 // 40]]
    return {
        "paired_blocks": attempted,
        "complete_blocks": count,
        "incomplete_blocks": attempted - count,
        "paired_matches_per_arm": 2 * count,
        "changed_results": sum(old["winner"] != new["winner"]
                               for old_play, old_draw, new_play, new_draw in complete
                               for old, new in ((old_play, new_play), (old_draw, new_draw))),
        "delta_win_rate": sum(differences) / count if count else None,
        "ci95_win_rate": ci,
        "interval_reason": reason,
        "interval_method": "paired_block_bootstrap_percentile",
    }


def run_trial(tournament, engine_factory, *, round_number, bot_id, candidate, matches_per_arm, seed,
              archived_engine_factory=None):
    """Compare one revision with the frozen baseline in one closed two-bot round."""
    if type(matches_per_arm) is not int or not 2 <= matches_per_arm <= _MAX_MATCHES_PER_ARM or matches_per_arm % 2:
        raise ValueError(f"matches_per_arm must be an even integer from 2 to {_MAX_MATCHES_PER_ARM}")
    if type(seed) is not int:
        raise ValueError("seed must be an integer")
    if not isinstance(bot_id, str):
        raise ValueError("bot_id must identify a frozen round participant")
    round_data = tournament.read_round(round_number)
    confrontations = round_data["confrontations"]
    if len(confrontations) != 1 or bot_id not in confrontations[0]["bots"]:
        raise ValueError("a trial requires a bot in a closed two-bot round")
    bots = confrontations[0]["bots"]
    seat = bots.index(bot_id)
    opponent = bots[1 - seat]
    frozen = round_data["rulesets"]
    settings = round_data["settings"]
    decks = [settings["decks"][bot] for bot in bots]
    baseline = [frozen[bot] for bot in bots]
    candidate = validate_ruleset(candidate, decks[seat])
    original = frozen[bot_id]
    if any(candidate[field] != original[field] for field in ("id", "archetype")):
        raise ValueError("candidate must keep the frozen ruleset id and archetype")
    variant = list(baseline)
    variant[seat] = candidate

    generator = Random(seed)
    arms = [[], []]
    engine = (engine_factory() if archived_engine_factory is None
              else archived_engine_factory(revision=settings["engine_version"]))
    with engine as play_game:
        adapter = play_game
        if hasattr(play_game, "version"):
            if settings["engine_version"] != play_game.version():
                raise ValueError("El ensayo requiere el binario con el que se jugó la ronda")
            validation = play_game({"validate_ruleset": candidate})
            if validation.get("valid") is not True:
                raise ValueError(validation.get("error", "Ruleset inválido"))

            def adapter(request):
                return play_game({**request, "trace": False})

        for block in range(matches_per_arm // 2):
            match_seed = generator.randrange(-(1 << 63), 1 << 63)
            for first in (0, 1):
                for arm, rulesets in zip(arms, (baseline, variant)):
                    match = play_match(
                        decks=decks, rulesets=rulesets, seed=match_seed, first=first, play_game=adapter,
                        open_archetypes=settings["open_archetypes"], turn_cap=settings["turn_cap"],
                        game_cap=settings["game_cap"], index=2 * block + first,
                    )
                    arm.append({"status": match["status"], "winner": match["winner"]})

    return {
        "round": round_number,
        "bot_id": bot_id,
        "opponent_bot_id": opponent,
        "opponent_ruleset_version": frozen[opponent]["version"],
        "matches_per_arm": matches_per_arm,
        "trial_seed": seed,
        "postboard_archetypes": True,
        "baseline": _report(arms[0], seat, original["version"]),
        "candidate": _report(arms[1], seat, candidate["version"]),
        "comparison": _paired_comparison(arms, seat, seed),
    }
