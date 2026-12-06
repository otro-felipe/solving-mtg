"""Verify exact first-round decks and rulesets before assigning any official seed."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from itertools import combinations
import json
from pathlib import Path

from .engine import Engine, EnginePool
from .league_sessions import normalize_decision_values, write_private
from .tournament import Tournament, play_match, validate_ruleset


def sideboard_issues(ruleset, deck, rivals):
    plans, issues = {}, []
    for plan in ruleset.get('sideboard', []):
        opponent = plan.get('when', {}).get('opponent_is_archetype')
        label = plan['id']
        if opponent in plans:
            issues.append(f'duplicate sideboard plan for {opponent}')
        plans[opponent] = plan
        if any(amount > deck.get('sideboard', {}).get(card, 0) for card, amount in plan['in'].items()):
            issues.append(f'{label} exceeds its registered sideboard')
        if any(amount > deck['main'].get(card, 0) for card, amount in plan['out'].items()):
            issues.append(f'{label} exceeds its registered main deck')
        if sum(plan['in'].values()) != sum(plan['out'].values()):
            issues.append(f'{label} changes the deck size')
        companion = deck.get('companion')
        if companion and plan['in'].get(companion, 0) >= deck['sideboard'][companion]:
            issues.append(f'{label} consumes the declared companion')
    issues.extend(f'missing plan for {rival}' for rival in rivals if rival not in plans)
    return issues


def verify_inputs(engine, decks, strategies):
    for bot, deck in decks.items():
        ruleset = validate_ruleset(strategies[bot], deck)
        if (ruleset['id'], ruleset['archetype']) != (bot, bot):
            raise ValueError(f'{bot}: ruleset identity changed')
        issues = sideboard_issues(ruleset, deck, [rival for rival in decks if rival != bot])
        if issues:
            raise ValueError(f'{bot}: ' + '; '.join(issues))
        for command, payload in [('validate_deck', deck), ('validate_ruleset', ruleset)]:
            result = engine({command: payload})
            if result.get('valid') is not True:
                raise ValueError(f'{bot}: ' + result.get('error', command))


def verify_cross(engine, decks, rulesets, pair):
    first, second = pair
    seed = int.from_bytes(sha256(f'preflight-only:{first}:{second}'.encode()).digest()[:8], 'big', signed=True)
    result = play_match(decks=[decks[bot] for bot in pair], rulesets=[rulesets[bot] for bot in pair],
                        seed=seed, first=0, play_game=engine)
    return {'bots': pair, 'status': result['status'], 'games': [
        {field: game[field] for field in ('status', 'turns', 'winner') if field in game} for game in result['games']],
        'last_failure': {field: result['failed_attempts'][-1].get(field) for field in ('status', 'error')}
                        if result['failed_attempts'] else None}


def stage_draft(path, engine_version, roster, decks, rulesets, matches, practices):
    tournament = Tournament(path)
    if (path / 'tournament.json').exists():
        for number in tournament.round_numbers():
            if tournament._round(number)['status'] != 'draft':
                raise ValueError('An official round already started. Preserve its engine and inputs.')
        if tournament.engine_version() != engine_version:
            recovery = path / 'draft-before-engine-preflight'
            recovery.mkdir(mode=0o700)
            for name in ('tournament.json', '.seeds.json'):
                source = path / name
                if source.exists():
                    source.rename(recovery / name)
    if not (path / 'tournament.json').exists():
        tournament = Tournament.create(path, matches_per_round=matches, name='Pioneer · Ocho arquetipos',
                                      practice_rounds=practices, engine_version=engine_version, save_replays=True)
    existing = tournament.settings()['decks']
    for bot in roster:
        if bot['id'] not in existing:
            tournament.register_bot(bot_id=bot['id'], name=bot['name'], archetype=bot['id'], deck=decks[bot['id']])
        strategy = rulesets[bot['id']]
        tournament.publish_ruleset(1, bot['id'], strategy, deck=decks[bot['id']])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--run', type=Path, required=True)
    parser.add_argument('--engine', type=Path, required=True)
    parser.add_argument('--attempt', action='append', default=[])
    parser.add_argument('--workers', type=int, choices=range(1, 9), default=6)
    parser.add_argument('--matches', type=int, default=25)
    parser.add_argument('--practices', type=int, default=5)
    parser.add_argument('--stage', action='store_true')
    args = parser.parse_args()
    roster = json.loads((args.run / 'roster.json').read_text())
    overrides = dict(value.split('=', 1) for value in args.attempt)
    decks, rulesets = {}, {}
    for entry in roster:
        bot = entry['id']
        decks[bot] = json.loads((args.run / 'decks' / f'{bot}.json').read_text())
        attempt = int(overrides.get(bot, 1))
        result = args.run / 'authors' / 'r1' / bot / f'attempt-{attempt:02}' / 'ruleset.json'
        rulesets[bot] = normalize_decision_values(json.loads(result.read_text()))
    engine_version = Engine(args.engine).version()
    with EnginePool(lambda: Engine(args.engine)) as engine:
        verify_inputs(engine, decks, rulesets)
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            reports = list(pool.map(lambda pair: verify_cross(engine, decks, rulesets, pair), combinations(decks, 2)))
    stalled = [row for row in reports if row['status'] != 'complete']
    artifact = args.run / 'preflight' / (sha256(engine_version.encode()).hexdigest()[:14] + '.json')
    artifact.parent.mkdir(mode=0o700, exist_ok=True)
    if not artifact.exists():
        write_private(artifact, json.dumps({'engine': engine_version, 'pairings': reports}, ensure_ascii=False, indent=2) + '\n')
    if stalled:
        print(json.dumps({'status': 'blocked', 'stalled': stalled, 'report': str(artifact)}, ensure_ascii=False))
        return 1
    if args.stage:
        stage_draft(args.run, engine_version, roster, decks, rulesets, args.matches, args.practices)
    print(json.dumps({'status': 'ready', 'bots': len(roster), 'pairings': len(reports), 'report': str(artifact),
                      'staged': args.stage}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
