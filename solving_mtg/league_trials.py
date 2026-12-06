"""Run paired rehearsals for a manually selected round and record the proof and candidate."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from .engine import EnginePool
from .league_engine import select_engine
from .league_repairs import rehearse_repairs
from .league_sessions import write_private
from .tournament import Tournament, _write_json, validate_ruleset
from .training import compare_training, run_training


def trial_rivals(proposed, bot, roster):
    available = [entry for entry in roster if entry != bot]
    distinct = list(dict.fromkeys(entry for entry in proposed if isinstance(entry, str) and entry in available))
    return (distinct or available)[:2]


def recommended_arm(comparisons):
    best, best_delta = None, 0
    for name, reports in comparisons.items():
        if not reports:
            continue
        values = [report['comparison'] for report in reports]
        deltas = [value['delta_win_rate'] for value in values]
        if any(value['incomplete_blocks'] for value in values) or any(delta is None or delta < 0 for delta in deltas):
            continue
        average = sum(deltas) / len(deltas)
        if average > best_delta:
            best, best_delta = name, average
    return best


def test_arms(proposal, old_rules, old_deck):
    candidate = proposal['ruleset']
    new_deck = proposal.get('deck_candidate')
    if old_deck.get('companion') and isinstance(new_deck, dict) and 'companion' not in new_deck:
        new_deck = {**new_deck, 'companion': old_deck['companion']}
    if new_deck == old_deck:
        new_deck = None
    repair_rules = proposal.get('repair_ruleset')
    variants = {'repairs': (repair_rules, None)} if repair_rules is not None else {}
    change_rules = {k: v for k, v in candidate.items() if k != 'version'} != {
        k: v for k, v in old_rules.items() if k != 'version'}
    if change_rules and candidate != repair_rules:
        variants['rules'] = (candidate, None)
    if new_deck:
        variants['deck'] = ({**(repair_rules or old_rules), 'version': candidate['version']}, new_deck)
        if change_rules:
            variants['bundle'] = (candidate, new_deck)
    return variants


def rehearse(tournament, factory, previous, bot, proposal, *, matches, workers, seed):
    old_deck = previous['settings']['decks'][bot]
    old_rules = previous['rulesets'][bot]
    candidates = test_arms(proposal, old_rules, old_deck)
    eligible, rejected, regressions = {}, {}, {}
    repairs = proposal.get('verified_repair_inputs', [])
    if repairs and 'repairs' not in candidates:
        raise ValueError('Confirmed strategy defects require a repairs-only rehearsal')
    for arm, (candidate, deck) in candidates.items():
        try:
            validate_ruleset(candidate, deck or old_deck)
        except ValueError as error:
            rejected[arm] = str(error)
        else:
            if repairs:
                with select_engine(tournament, revision=tournament.engine_version()) as engine:
                    checks = rehearse_repairs(previous, engine, bot, candidate, repairs)
                regressions[arm] = checks
                if any(not check['passed'] for check in checks):
                    rejected[arm] = 'One or more confirmed strategy defects failed regression'
                    continue
            eligible[arm] = (candidate, deck)
    if repairs and 'repairs' not in eligible:
        eligible.clear()

    comparisons = {arm: [] for arm in eligible}
    rivals = trial_rivals(proposal.get('test_opponents') or [], bot, previous['rulesets'])
    active_revision = tournament.engine_version()
    prepared = previous['round'] + 1 if previous['settings']['engine_version'] != active_revision else None
    for rival in rivals if eligible else []:
        paired_seed = int.from_bytes(sha256(f'{seed}:{bot}:{rival}'.encode()).digest()[:8], 'big')
        params = dict(bots=[bot, rival], matches=matches, workers=workers, seed=paired_seed,
                      round_number=previous['round'], prepared_for_round=prepared)
        baseline = run_training(tournament, factory, rulesets={bot: old_rules, rival: previous['rulesets'][rival]}, **params)
        for arm, (candidate, deck) in eligible.items():
            try:
                trial = run_training(tournament, factory, rulesets={bot: candidate, rival: previous['rulesets'][rival]},
                                     decks={bot: deck} if deck else None, **params)
                result = compare_training(tournament, baseline_id=baseline['training_id'],
                                          candidate_id=trial['training_id'], bot_id=bot)
            except ValueError as error:
                rejected[arm] = str(error)
            else:
                comparisons[arm].append(result)
    recommended = recommended_arm({arm: results for arm, results in comparisons.items() if arm not in rejected})
    if recommended is None and 'repairs' in eligible and 'repairs' not in rejected:
        if comparisons['repairs'] and all(not report['comparison']['incomplete_blocks']
                                          for report in comparisons['repairs']):
            recommended = 'repairs'
    evidence = {'bot_id': bot, 'source_round': previous['round'], 'trial_bo3_per_arm': matches,
                'engine_version': active_revision, 'rivals': rivals, 'arms': comparisons,
                'rejected': rejected, 'recommended': recommended}
    if repairs:
        evidence['regressions'] = regressions
    return evidence, eligible.get(recommended)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--run', type=Path, required=True)
    parser.add_argument('--engine', type=Path)
    parser.add_argument('--round', type=int, required=True)
    parser.add_argument('--seed', required=True, type=int)
    parser.add_argument('--matches', type=int, default=12)
    parser.add_argument('--attempt', type=int, default=1)
    parser.add_argument('--workers', type=int, default=4)
    parser.add_argument('--bot', action='append')
    parser.add_argument('--require-selection', action='store_true', help='Fail when no candidate can be staged.')
    parser.add_argument('--stage', action='store_true', help='Stage supported versions. Never starts the round.')
    args = parser.parse_args()
    if args.round < 2 or args.matches < 2 or args.matches % 2:
        parser.error('Paired review needs a following round and an even number of games per arm')
    tournament = Tournament(args.run)
    previous = tournament.read_round(args.round - 1)
    failed = False
    for bot in args.bot or previous['rulesets']:
        directory = args.run / 'authors' / f'r{args.round}' / bot / f'attempt-{args.attempt:02}'
        try:
            proposal = json.loads((directory / 'proposal.json').read_text())
            evidence, selected = rehearse(tournament, lambda: EnginePool(lambda: select_engine(tournament, args.engine)), previous,
                                          bot, proposal, matches=args.matches, workers=args.workers, seed=args.seed)
            report = directory / 'trial.json'
            if report.exists():
                previous_report = report.read_text(encoding='utf-8')
                if json.loads(previous_report) != evidence:
                    digest = sha256(previous_report.encode()).hexdigest()[:12]
                    archived_report = report.with_name(f'trial-{digest}.json')
                    if not archived_report.exists():
                        write_private(archived_report, previous_report)
                    _write_json(report, evidence)
            else:
                _write_json(report, evidence)
            if selected is None and (args.require_selection or proposal.get('verified_repair_inputs')):
                raise ValueError('No candidate passed the required rehearsal. The next round is still staged.')
            if args.stage and selected:
                ruleset, deck = selected
                tournament.publish_ruleset(args.round, bot, ruleset, deck=deck)
            print(json.dumps({'bot': bot, 'recommendation': evidence['recommended'], 'report': str(report)}), flush=True)
        except (OSError, RuntimeError, ValueError) as error:
            failed = True
            print(json.dumps({'bot': bot, 'error': str(error)}), flush=True)
    return 1 if failed else 0


if __name__ == '__main__':
    raise SystemExit(main())
