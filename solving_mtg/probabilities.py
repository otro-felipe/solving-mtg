"""Exact hand and draw probabilities under an explicit London keep criterion."""

from collections import Counter
from dataclasses import dataclass
from fractions import Fraction
from itertools import combinations
from math import comb


_OPENING_SIZE = 7
_MAX_TURN = 12
_MAX_MULLIGANS = _OPENING_SIZE - 1


@dataclass(frozen=True)
class _Requirement:
    cards: tuple[str, ...]
    minimum: int
    maximum: int | None

    def accepts(self, count):
        return self.minimum <= count and (self.maximum is None or count <= self.maximum)


def _nonempty_name(name):
    return isinstance(name, str) and bool(name.strip())


def _parse_requirements(requirements):
    if not isinstance(requirements, list) or not 1 <= len(requirements) <= 3:
        raise ValueError("requirements must contain one to three groups")
    parsed = []
    for group in requirements:
        if not isinstance(group, dict) or set(group) - {"cards", "min_copies", "max_copies"}:
            raise ValueError("each requirement needs cards and optional min_copies or max_copies")
        cards = group.get("cards")
        if not isinstance(cards, list) or not cards or not all(_nonempty_name(card) for card in cards):
            raise ValueError("requirement cards must be a nonempty list of card names")
        minimum = group.get("min_copies", 1)
        maximum = group.get("max_copies")
        if type(minimum) is not int or minimum < 0 or (minimum == 0 and maximum is None):
            raise ValueError("min_copies must be a positive integer, or zero with max_copies")
        if "max_copies" in group and (type(maximum) is not int or maximum < minimum):
            raise ValueError("max_copies must be an integer at least as large as min_copies")
        parsed.append(_Requirement(tuple(dict.fromkeys(cards)), minimum, maximum))
    return tuple(parsed)


def _membership_buckets(deck, requirements):
    memberships = [frozenset(group.cards) for group in requirements]
    buckets = Counter()
    for card, copies in deck.items():
        if copies:
            mask = sum(1 << index for index, names in enumerate(memberships) if card in names)
            buckets[mask] += copies
    return sorted(buckets.items())


def _event(favorable, total, **metadata):
    return {**metadata, "favorable": str(favorable), "total": str(total), "probability": favorable / total}


def _fraction_event(probability, **metadata):
    return _event(probability.numerator, probability.denominator, **metadata)


def _sample_weights(buckets, requirements, max_cards):
    # For minimum-only groups, all counts above the threshold are equivalent. For bounded
    # groups, retain the extra count representing overflow above the allowed maximum.
    caps = tuple(min(group.minimum if group.maximum is None else group.maximum + 1, max_cards)
                 for group in requirements)
    layer = {(0, (0,) * len(requirements)): 1}
    for mask, population in buckets:
        increments = tuple((mask >> index) & 1 for index in range(len(requirements)))
        ways = [comb(population, count) for count in range(min(max_cards, population) + 1)]
        next_layer = Counter()
        for (drawn, counts), weight in layer.items():
            for take in range(min(max_cards - drawn, population) + 1):
                updated = tuple(min(cap, count + take * increment)
                                for cap, count, increment in zip(caps, counts, increments))
                next_layer[drawn + take, updated] += weight * ways[take]
        layer = next_layer
    favorable = Counter()
    for (drawn, counts), weight in layer.items():
        if all(group.accepts(count) for group, count in zip(requirements, counts)):
            favorable[drawn] += weight
    return favorable


def _weighted_openings(buckets, deck_size):
    def visit(index, left, population_left, hand, weight):
        if left == 0:
            yield hand, weight
            return
        mask, population = buckets[index]
        population_left -= population
        for take in range(max(0, left - population_left), min(left, population) + 1):
            yield from visit(index + 1, left - take, population_left, hand + (mask,) * take,
                             weight * comb(population, take))

    return visit(0, _OPENING_SIZE, deck_size, (), 1)


def _london_openings(buckets, deck_size, requirements, max_mulligans):
    counts = [0] * (max_mulligans + 1)
    for hand, ways in _weighted_openings(buckets, deck_size):
        # A bounded requirement may be achieved by bottoming extra hits, so test the exact
        # size of each kept hand. Overlap shares the physical slot, even across groups.
        def qualifies(keep):
            return all(group.accepts(sum((mask >> index) & 1 for mask in keep))
                       for index, group in enumerate(requirements))

        for depth in range(max_mulligans + 1):
            if any(qualifies(keep) for keep in combinations(hand, _OPENING_SIZE - depth)):
                counts[depth] += ways
    return counts


def _london_events(favorable, opening_total):
    rows, reaches = [], []
    missed = 1
    worlds = 1
    for depth, successes in enumerate(favorable):
        reaches.append(Fraction(missed, worlds))
        current_worlds = worlds * opening_total
        find = missed * successes
        remaining = missed * (opening_total - successes)
        cap = depth == len(favorable) - 1
        rows.append({
            "depth": depth,
            "hand_size": _OPENING_SIZE - depth,
            "favorable_openings": _event(successes, opening_total),
            "reach_depth": _event(missed, worlds),
            "find_at_depth": _event(find, current_worlds),
            "keep_at_depth": _event(find + (remaining if cap else 0), current_worlds),
            "cumulative_find": _event(current_worlds - remaining, current_worlds),
            "forced_keep_without_requirements": _event(remaining if cap else 0, current_worlds),
        })
        worlds, missed = current_worlds, remaining
    return rows, reaches


def _turn_rows(turns, event_for_draws):
    return [{"turn": turn, "play": event_for_draws(turn - 1), "draw": event_for_draws(turn)}
            for turn in sorted(set(turns))]


def _unseen_chance(population, targets, draws, required):
    if required <= 0:
        return Fraction(1)
    low = max(required, draws - (population - targets))
    high = min(draws, targets)
    favorite = sum(comb(targets, count) * comb(population - targets, draws - count)
                   for count in range(low, high + 1))
    return Fraction(favorite, comb(population, draws))


def _post_mulligan(deck_size, requirements, available, reaches, opening, turns):
    if len(requirements) != 1:
        return {"available": False, "reason": "multiple_requirement_groups"}
    minimum = requirements[0].minimum
    if requirements[0].maximum is not None:
        return {"available": False, "reason": "upper_bound_not_supported"}
    targets = available[0]
    opening_total = comb(deck_size, _OPENING_SIZE)
    untouched = deck_size - _OPENING_SIZE
    opening_counts = range(max(0, _OPENING_SIZE - (deck_size - targets)), min(_OPENING_SIZE, targets) + 1)
    cap = len(reaches) - 1
    paths = []
    for depth, reach in enumerate(reaches):
        for hits in opening_counts:
            kept_hits = min(hits, _OPENING_SIZE - depth)
            if depth < cap and kept_hits < minimum:
                continue
            weight = comb(targets, hits) * comb(deck_size - targets, _OPENING_SIZE - hits)
            paths.append((kept_hits, hits - kept_hits, targets - hits, reach * Fraction(weight, opening_total)))

    def natural_draws(draws):
        sampled = min(draws, untouched)
        after_untouched = draws - sampled
        probability = sum((
            weight * _unseen_chance(untouched, unseen_targets, sampled,
                                     minimum - kept - min(after_untouched, bottomed_targets))
            for kept, bottomed_targets, unseen_targets, weight in paths
        ), Fraction(0))
        return _fraction_event(probability, draws_after_keep=draws)

    return {
        "available": True,
        "policy": "keep_if_eligible_else_mulligan_until_cap",
        "bottom_policy": "preserve_target_copies_and_draw_bottomed_targets_first_after_untouched_library",
        "opening": opening,
        "natural_draws": _turn_rows(turns, natural_draws),
    }


def analyze_probabilities(deck, requirements, turns, max_mulligans):
    """Count the exact outcomes for conjunctions of requirements over a registered deck.

    Each physical copy contributes once to every group that includes its card name. Natural
    draws evaluate the sample at that turn, before mulligans and without non-turn draws.
    London attempts redraw seven from the full deck. A trial keeps at the first viable depth
    or keeps the final hand unconditionally. An upper bound applies to the actual kept hand.
    """
    if not isinstance(deck, dict) or not all(_nonempty_name(card) and type(count) is int and count >= 0
                                             for card, count in deck.items()):
        raise ValueError("deck must map card names to nonnegative integer counts")
    deck_size = sum(deck.values())
    if deck_size < _OPENING_SIZE:
        raise ValueError("deck must contain at least seven cards")
    if not isinstance(turns, list) or len(turns) > _MAX_TURN or not all(
        type(turn) is int and 1 <= turn <= _MAX_TURN for turn in turns
    ):
        raise ValueError(f"turns must be a list of at most {_MAX_TURN} integers from 1 to {_MAX_TURN}")
    if type(max_mulligans) is not int or not 0 <= max_mulligans <= _MAX_MULLIGANS:
        raise ValueError(f"max_mulligans must be an integer from 0 to {_MAX_MULLIGANS}")

    groups = _parse_requirements(requirements)
    buckets = _membership_buckets(deck, groups)
    max_cards = min(deck_size, _OPENING_SIZE + max(turns, default=0))
    favorable = _sample_weights(buckets, groups, max_cards)

    def natural_draws(draws):
        cards_seen = min(deck_size, _OPENING_SIZE + draws)
        return _event(favorable[cards_seen], comb(deck_size, cards_seen), cards_seen=cards_seen)

    available = [sum(deck.get(card, 0) for card in group.cards) for group in groups]
    london_openings = _london_openings(buckets, deck_size, groups, max_mulligans)
    london, reaches = _london_events(london_openings, comb(deck_size, _OPENING_SIZE))
    return {
        "deck_size": deck_size,
        "requirements": [
            {"cards": list(group.cards), "min_copies": group.minimum, "available_copies": copies,
             "absent_cards": [card for card in group.cards if not deck.get(card)],
             **({"max_copies": group.maximum} if group.maximum is not None else {})}
            for group, copies in zip(groups, available)
        ],
        "overlap": "each_physical_copy_counts_once_in_each_matching_group",
        "opening": natural_draws(0),
        "natural_draws": _turn_rows(turns, natural_draws),
        "london": london,
        "post_mulligan": _post_mulligan(deck_size, groups, available, reaches, london[-1]["cumulative_find"], turns),
    }
