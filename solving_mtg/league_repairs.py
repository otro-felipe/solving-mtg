"""Collect confirmed findings and exercise the candidate at each archived decision."""
import json
from pathlib import Path

from .tournament import indexed_matches

REPAIR_LAYERS = {'ruleset', 'fallback', 'deck', 'engine', 'dsl'}
EXPECTED_FIELDS = {'type', 'card', 'action_kind', 'zone', 'controller', 'index', 'value', 'player'}


def collect_confirmed_findings(run, round_number, bot, attempt=1):
    root = Path(run) / 'judges' / f'r{round_number}' / bot
    reports = sorted(root.glob(f'matchups/*/attempt-{attempt:02}/review.json'))
    if not reports:
        reports = [root / f'attempt-{attempt:02}' / 'review.json']
    return [
        finding
        for report in reports if report.is_file()
        for finding in json.loads(report.read_text())['findings']
        if finding.get('finding_id') and finding.get('severity') in {'blunder', 'mistake'}
        and finding.get('layer') in REPAIR_LAYERS
    ]


def validate_repairs(findings, repairs):
    expected = {finding['finding_id']: finding for finding in findings}
    if not isinstance(repairs, list):
        raise ValueError('finding_repairs must be a list')
    validated = []
    seen = set()
    for repair in repairs:
        if not isinstance(repair, dict) or set(repair) != {'finding_id', 'decision_id', 'expected'}:
            raise ValueError('Each finding repair requires finding_id, decision_id and expected')
        identifier = repair['finding_id']
        if not isinstance(identifier, str) or identifier not in expected or identifier in seen:
            raise ValueError('Use each assigned finding ID exactly once')
        finding = expected[identifier]
        anchors = {*finding.get('episode_decision_ids', ()), finding['decision_id']}
        if type(repair['decision_id']) is not int or repair['decision_id'] not in anchors:
            raise ValueError(f'{identifier}: choose a decision from this finding episode')
        choice = repair['expected']
        if not isinstance(choice, dict) or not choice.keys() <= EXPECTED_FIELDS or not isinstance(choice.get('type'), str):
            raise ValueError(f'{identifier}: provide an exact expected action selector')
        if choice['type'] not in {'pass', 'done', 'decline', 'keep', 'mulligan'} and len(choice) < 2:
            raise ValueError(f'{identifier}: distinguish the expected action from other offered options')
        seen.add(identifier)
        validated.append({**repair, 'game_id': finding['game_id']})
    if missing := expected.keys() - seen:
        raise ValueError('Missing repairs for confirmed findings: ' + ', '.join(sorted(missing)))
    return validated


def _matches_action(action, expected):
    if not isinstance(action, dict):
        return False
    selector = {key: value for key, value in expected.items() if key != 'type'}
    return (expected['type'] == 'choose' or action.get('type') == expected['type']) and all(
        key in action and action[key] == value for key, value in selector.items()
    )


def check_action(decisions, seat, repair):
    record = next((row for row in decisions if row.get('id') == repair['decision_id'] and row.get('seat') == seat), None)
    if record is None or record.get('guarded'):
        return False
    expected = repair['expected']
    return _matches_action(record.get('chosen'), expected) and sum(
        _matches_action(option, expected) for option in record.get('options', ())
    ) == 1


def _decision(decisions, seat, identifier):
    return next((row for row in decisions if row.get('id') == identifier and row.get('seat') == seat), None)


def _same_anchor(reference, replayed):
    if replayed is None:
        return False
    fields = ('id', 'seat', 'turn', 'step', 'decision')
    if any(reference.get(key) != replayed.get(key) for key in fields):
        return False
    fields = ('source_card', 'your_turn', 'remaining_mana_cost', 'own_life', 'opponent_life')
    before = reference.get('observation', {})
    after = replayed.get('observation', {})
    return all(before.get(key) == after.get(key) for key in fields)


def rehearse_repairs(archive, engine, bot, candidate, repairs):
    results = []
    games = {}
    for repair in repairs:
        game_id = repair['game_id']
        decision_id = repair['decision_id']
        if game_id not in games:
            games[game_id] = next(((cross['bots'].index(bot), game)
                                  for cross in archive['confrontations'] if bot in cross['bots']
                                  for match in indexed_matches(cross['matches'], game_id=game_id)
                                  for game in match['games'] if game['id'] == game_id), None)
        located = games[game_id]
        if located is None or archive.get('status') != 'closed':
            raise ValueError('A finding must belong to the author in the assigned closed round')
        seat, game = located
        reference = _decision(game['decisions'], seat, decision_id)
        if reference is None:
            raise ValueError('The finding action is outside the author’s seat')
        original_alternative = any(_matches_action(option, repair['expected']) for option in reference['options'])
        if not original_alternative or _matches_action(reference['chosen'], repair['expected']):
            results.append({**repair, 'passed': False, 'reason': 'expected_action_is_not_an_archived_alternative'})
            continue
        request = game['request']
        result = engine({**request, 'trace': True, 'strategy_override': {
            'decision_id': decision_id, 'seat': seat, 'ruleset': candidate,
        }})
        evaluated = _decision(result.get('decisions', ()), seat, decision_id)
        if result.get('strategy_override_applied') is not True or not _same_anchor(reference, evaluated):
            reason = 'archived_position_not_reproduced'
        elif result.get('status') != 'complete':
            reason = 'incomplete_replay'
        elif not check_action(result.get('decisions', []), seat, repair):
            reason = 'expected_action_not_selected'
        else:
            reason = None
        results.append({**repair, 'passed': reason is None, 'reason': reason})
    return results
