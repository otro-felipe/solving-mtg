"""Bounded review evidence from the effects of observed actions in frozen traces."""

from collections import Counter, defaultdict
from hashlib import sha256
import re

from .analytics import _page, _records
from .mana_analytics import _COLORS, _can_pay, _mana_cost
from .rule_analytics import _own_decisions, _source_fields


ACTION_SIGNAL_KINDS = (
    'lethal_mana', 'avoidable_canceled_payment', 'avoidable_life_payment',
    'manland_self_tap', 'rolled_back_lethal_mana',
)
_SIMPLE_MANA_ABILITY = re.compile(r'\{T\}: Add \{([WUBRGC])\}\.')
_PAIN_MANA_ABILITY = re.compile(r'\{T\}: Add \{([WUBRGC])\}\. \{this\} deals 1 damage to you\.')
_PAID_COLOR_ABILITY = '{T}, Pay 1 life: Add one mana of any color.'
_OUTCOMES = ('win', 'loss', 'draw', 'incomplete')


def _view(record):
    return record.get('observation') or {}


def _chosen(record):
    return record.get('chosen') or {}


def _permanent(option):
    return (option.get('battlefield') or {}).get('permanent_id')


def _own_land(option):
    card = option.get('battlefield') or {}
    return (option.get('controller') == 'self' and 'land' in card.get('types', ())
            and 'creature' not in card.get('types', ()))


def _origin(record):
    if record.get('rule_id'):
        return 'ruleset'
    if record.get('guarded'):
        return 'guard'
    return 'fallback' if record.get('fallback') else 'unknown'


def _choices(options):
    choices = []
    for option in options:
        view = {key: option[key] for key in ('id', 'type', 'card', 'action_kind', 'spendable_mana')
                if option.get(key) is not None}
        if _permanent(option) is not None:
            view['permanent_id'] = _permanent(option)
        if view not in choices:
            choices.append(view)
        if len(choices) == 5:
            break
    return choices


def _witness(row, start, anchor, checkpoints, *, card, alternatives, facts):
    return {
        'game_id': row['id'], 'match_id': row['match_id'], 'opponent_bot_id': row['opponent_bot_id'],
        'game_number': row['game_number'], 'outcome': row['outcome'], 'turn': anchor.get('turn'),
        'step': anchor.get('step'), 'decision_id': anchor['id'],
        'episode_decision_ids': list(dict.fromkeys(item['id'] for item in checkpoints)),
        'activation_decision_id': start['id'], 'origin': _origin(anchor), 'rule_id': anchor.get('rule_id'),
        'activation_origin': _origin(start), 'activation_rule_id': start.get('rule_id'),
        'card': card, 'legal_alternatives': _choices(alternatives), 'observed': facts,
    }


def _in_episode(actions):
    start = None
    choices = []
    for record in actions:
        if record.get('decision') == 'priority':
            if start is not None and choices:
                yield start, choices, record
            chosen = _chosen(record)
            start = (record if chosen.get('type') in ('card', 'ability')
                     and chosen.get('action_kind') != 'play_land' else None)
            choices = []
        elif (start is not None and start.get('turn') == record.get('turn')
              and start.get('step') == record.get('step')):
            choices.append(record)
        else:
            start = None
            choices = []
    if start is not None and choices:
        yield start, choices, None


def _can_pay_from_options(record, *, safe_only, without=None, related_choices=()):
    """Prove a simple fixed assignment using mana sources offered for this payment."""
    view = _view(record)
    if view.get('own_mana_pool') != 0:
        return False
    try:
        _, cost = _mana_cost(view.get('remaining_mana_cost'))
    except ValueError:
        return False
    if cost is None:
        return False
    by_source = defaultdict(set)
    known_modes = defaultdict(set)
    for choice in related_choices:
        if choice.get('decision') == 'ability' and _view(choice).get('source_card'):
            for option in choice.get('options', ()):
                text = option.get('ability_text')
                if type(identifier := _permanent(option)) is int and isinstance(text, str):
                    known_modes[identifier].add(text)
    for option in record.get('options', ()):
        permanent = _permanent(option)
        offered_colors = option.get('spendable_mana', ())
        if (permanent is None or permanent == without
                or (option.get('battlefield') or {}).get('tapped') is not False):
            continue
        hints = known_modes[permanent] | {option.get('ability_text') or ''}
        colors = set()
        for text in hints:
            if ability := _SIMPLE_MANA_ABILITY.fullmatch(text):
                colors.add(ability[1])
            elif not safe_only:
                if pain := _PAIN_MANA_ABILITY.fullmatch(text):
                    colors.add(pain[1])
                elif text == _PAID_COLOR_ABILITY:
                    colors.update('WUBRG')
        for color in colors.intersection(offered_colors):
            by_source[permanent].add(tuple(int(symbol == color) for symbol in _COLORS))
    supply = [{'options': [{'mana': list(mana), 'restriction': 'unrestricted'} for mana in options]}
              for options in by_source.values()]
    snapshot = {'pool': dict.fromkeys(_COLORS, 0), 'sources': supply,
                'coverage': 'exact', 'unsupported_sources': []}
    return _can_pay(snapshot, cost, 'unrestricted') is True


def _payments(row, game, start, choices, next_priority):
    card = _chosen(start).get('card')
    first_mana = next((item for item in choices if item.get('decision') == 'mana'
                       and _view(item).get('source_card') == card), None)
    if first_mana is None:
        return
    canceled = next((item for item in reversed(choices) if item.get('decision') == 'mana'
                     and _view(item).get('source_card') == card and _chosen(item).get('type') == 'decline'), None)
    all_decisions = game.get('decisions', [])
    if (canceled and type(_view(first_mana).get('own_life')) is int and _view(first_mana)['own_life'] > 1
            and _can_pay_from_options(first_mana, safe_only=False, related_choices=choices)):
        available = [option for option in first_mana.get('options', ())
                     if option.get('spendable_mana') and _permanent(option) != _permanent(_chosen(first_mana))]
        evidence = _witness(row, start, first_mana, [start, first_mana, canceled], card=card,
                            alternatives=available, facts={'effect': 'fixed_cost_payment_canceled',
                            'original_cost': _view(first_mana).get('remaining_mana_cost'),
                            'cost_at_cancel': _view(canceled).get('remaining_mana_cost'),
                            'complete_assignment_from_offered_sources': True})
        yield 'avoidable_canceled_payment', evidence, False

    # Only transitions between adjacent recorded decisions by this seat can explain a payment loss.
    for previous, following in zip(choices, choices[1:]):
        before, after = _view(previous).get('own_life'), _view(following).get('own_life')
        if type(before) is not int or type(after) is not int or not 0 < before or before <= after:
            continue
        choice = _chosen(previous)
        if not (choice.get('spendable_mana')
                or previous.get('decision') == 'ability' and 'Add {' in (choice.get('ability_text') or '')):
            continue
        source = choice.get('card')
        if not source:
            continue
        action_alternatives = [option for option in start.get('options', ()) if option != _chosen(start)]
        facts = {'effect': 'mana_life_loss', 'life_before': before, 'life_after': after,
                 'payment_source': source, 'cost_before': _view(previous).get('remaining_mana_cost'),
                 'cast_decision_id': start['id']}
        evidence = _witness(row, start, previous, [start, previous, following], card=card,
                            alternatives=(), facts=facts)
        if after <= 0:
            if (canceled and next_priority
                    and type(_view(next_priority).get('own_life')) is int and _view(next_priority)['own_life'] > 0):
                yield 'rolled_back_lethal_mana', _witness(
                    row, start, previous, [start, previous, following, canceled, next_priority],
                    card=card, alternatives=action_alternatives, facts={**facts, 'effect': 'payment_rolled_back',
                        'restored_life': _view(next_priority)['own_life']}), False
            elif (not canceled and next_priority is None and row['outcome'] == 'loss'
                    and all_decisions[-1]['id'] == choices[-1]['id']):
                yield 'lethal_mana', _witness(row, start, previous, [start, previous, following],
                                            card=card, alternatives=action_alternatives,
                                            facts={**facts, 'effect': 'terminal_mana_life_loss',
                                                   'alternatives_at': start['id']}), False
        elif not canceled:
            # Recorded survival after a painful payment is a near control, not an endorsement.
            yield 'lethal_mana', evidence, True
            if previous.get('decision') == 'mana' and _can_pay_from_options(
                    previous, safe_only=True, without=_permanent(choice)):
                alternatives = [option for option in previous.get('options', ()) if
                                _SIMPLE_MANA_ABILITY.fullmatch(option.get('ability_text') or '')]
                yield 'avoidable_life_payment', _witness(
                    row, start, previous, [start, previous, following], card=card,
                    alternatives=alternatives, facts={**facts, 'life_free_assignment_from_offered_sources': True}), False


def _animation(row, start, choices, later):
    if start.get('step') not in ('PRECOMBAT_MAIN', 'BEGIN_COMBAT') or _view(start).get('your_turn') is not True:
        return
    for action in (start, *choices):
        option = _chosen(action)
        ability = (option.get('ability_text') or '').lower()
        permanent_id = _permanent(option)
        if permanent_id is not None and _own_land(option) and 'becomes' in ability and 'creature' in ability:
            break
    else:
        return
    card = _chosen(action).get('card')
    payments = [record for record in choices if record.get('decision') == 'mana'
                and _view(record).get('source_card') == card and _chosen(record).get('spendable_mana')]
    if not payments or any(record.get('decision') == 'mana' and _chosen(record).get('type') == 'decline'
                           for record in choices):
        return
    creature_states = [(record, land) for record in later for land in _view(record).get('battlefield', ())
                       if land.get('permanent_id') == permanent_id and 'creature' in land.get('types', ())]
    if not creature_states:
        return
    observed, land = creature_states[0]
    self_tap = next((pay for pay in payments if _permanent(_chosen(pay)) == permanent_id), None)
    payment = self_tap or payments[0]
    alternative = [option for option in payment.get('options', ())
                   if _permanent(option) is not None and _permanent(option) != permanent_id and
                   option.get('spendable_mana')]
    ready_later = any(item.get('tapped') is False for _, item in creature_states)
    # A visible Annex can reward having a Demon even if the land cannot attack.
    annex = card == 'Mutavault' and any(
        str(item.get('card')).startswith('Unholy Annex') and item.get('controller') == 'self'
        for item in _view(start).get('battlefield', ()))
    if land.get('tapped') is None:
        return
    control = not self_tap or land.get('tapped') is not True or ready_later or annex
    if _chosen(action).get('battlefield', {}).get('tapped') is not False and not control:
        return
    evidence = _witness(row, start, start, [start, action, payment, observed], card=card,
                        alternatives=[option for option in start.get('options', ()) if option.get('type') == 'pass'],
                        facts={'effect': 'land_became_creature', 'tapped': land['tapped'],
                               'ready_later': ready_later, 'permanent_id': permanent_id,
                               'paid_with_same_land': self_tap is not None,
                               'payment_decision_id': payment['id'], 'payment_rule_id': payment.get('rule_id'),
                               'payment_alternatives': _choices(alternative),
                               'possible_noncombat_use': 'Demon for Unholy Annex' if annex else None})
    yield 'manland_self_tap', evidence, control


def _trace_signals(row, game, decisions):
    turns = defaultdict(list)
    for record in decisions:
        turns[record.get('turn')].append(record)
    for start, choices, next_priority in _in_episode(decisions):
        if not any(record.get('decision') == 'mana' for record in choices):
            continue
        yield from _payments(row, game, start, choices, next_priority)
        if _own_land(_chosen(start)):
            later = (record for record in turns[start.get('turn')] if record['id'] > choices[-1]['id'])
            yield from _animation(row, start, choices, later)


def _cluster(kind, witness):
    observed = witness['observed']
    variant = (bool(observed.get('payment_alternatives')) if kind == 'manland_self_tap' else
               observed.get('payment_source'))
    return kind, witness['origin'], witness['rule_id'], witness['activation_rule_id'], variant


def _same_card(witness, controls):
    return min(controls, default=None, key=lambda other: (
        other['card'] != witness['card'],
        other['observed'].get('payment_source') != witness['observed'].get('payment_source'),
        other['game_id'] == witness['game_id'],
        other['outcome'] == witness['outcome'],
        other['game_id'], other['decision_id'],
    ))


def scan_action_signals(archive, *, bot_id, opponent_bot_id=None, kind=None, outcome=None, game_id=None,
                        limit=6, cursor=None, _visit=None):
    """Scan the selected seat's frozen trace. Return a compact queue, not strategic verdicts."""
    if kind is not None and kind not in ACTION_SIGNAL_KINDS:
        raise ValueError('unknown action signal kind')
    if type(limit) is not int or not 1 <= limit <= 12:
        raise ValueError('limit must be an integer from 1 to 12')
    if opponent_bot_id is not None and (not isinstance(opponent_bot_id, str) or opponent_bot_id == bot_id
                                        or opponent_bot_id not in archive.get('rulesets', {})):
        raise ValueError('unknown opponent in the archived round')
    if outcome is not None and outcome not in _OUTCOMES:
        raise ValueError('unknown game outcome')
    if game_id is not None and (not isinstance(game_id, str) or not game_id):
        raise ValueError('game_id must identify an archived game')
    filters = {key: value for key, value in (('opponent_bot_id', opponent_bot_id),
               ('outcome', outcome), ('game_id', game_id)) if value is not None}
    coverage = dict.fromkeys(('eligible_games', 'traced_games', 'missing_trace_games', 'decisions'), 0)
    incidents = defaultdict(list)
    controls = defaultdict(list)
    for row, game, seat, sideboard in _records(archive, bot_id, 'game', filters=filters, game_id=game_id):
        if outcome is not None and row['outcome'] != outcome:
            continue
        records = _own_decisions(game, seat)
        if _visit is not None:
            _visit(row, game, seat, sideboard, records)
        coverage['eligible_games'] += 1
        coverage['traced_games' if records else 'missing_trace_games'] += 1
        coverage['decisions'] += len(records)
        for category, witness, control in _trace_signals(row, game, records):
            if kind is None or category == kind:
                if control:
                    controls[category].append(witness)
                else:
                    incidents[_cluster(category, witness)].append(witness)

    signals = []
    for cluster, witnesses in incidents.items():
        category = cluster[0]
        witness = witnesses[0]
        outcomes = Counter(item['outcome'] for item in {item['game_id']: item for item in witnesses}.values())
        signals.append({
            'signal_id': f'signal-{sha256(repr((bot_id, opponent_bot_id, cluster)).encode()).hexdigest()[:16]}',
            'kind': category, 'occurrences': len(witnesses), 'games': outcomes.total(),
            'matches': len({item['match_id'] for item in witnesses}),
            'game_outcomes': {outcome: outcomes[outcome] for outcome in _OUTCOMES},
            'witness': witness, 'control': _same_card(witness, controls[category]),
        })
    signals.sort(key=lambda signal: (
        ACTION_SIGNAL_KINDS.index(signal['kind']), -signal['games'], -signal['occurrences'],
        signal['witness']['game_id'], signal['witness']['decision_id'],
    ))
    # Preserve the strongest example of each available kind on early pages.
    seen_kinds = set()
    group_leads = []
    remaining = []
    for item in signals:
        bucket = remaining if item['kind'] in seen_kinds else group_leads
        bucket.append(item)
        seen_kinds.add(item['kind'])
    signals = group_leads + remaining
    source = _source_fields(archive)
    scope = ['action_signals', source, bot_id, filters, kind,
             [(item['kind'], item['witness']['game_id'], item['witness']['decision_id']) for item in signals]]
    page, next_cursor = _page(signals, limit, cursor, scope)
    return {**source, 'bot_id': bot_id, 'filters': filters, 'coverage': coverage, 'kind': kind,
            'signals': page, 'total_signals': len(signals), 'next_cursor': next_cursor}
