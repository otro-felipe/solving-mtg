"""Coordinate one local league revision, with the lead author as the first publication gate."""
import argparse
from pathlib import Path
import subprocess
import sys

from .league_review import collect_tool_feedback
from .tournament import Tournament, _write_json


def _execute(*args):
    subprocess.run([sys.executable, '-m', *args], check=True)


def iterate(run, number, roster, *, lead, seed, review_attempt=1, author_attempt=1,
            review_workers=6, author_workers=4, matches=12, start=False, skip_review=False,
            execute=_execute):
    if number < 2 or lead not in roster or len(set(roster)) != len(roster):
        raise ValueError('Choose one registered lead and an iterative round after the baseline')
    common = ('--run', str(run))
    previous = number - 1
    def review(bots):
        if not skip_review:
            bot_args = tuple(item for bot in bots for item in ('--bot', bot))
            execute('solving_mtg.league_review', *common, '--round', str(previous), '--seed', str(seed),
                    '--by-matchup', '--per-outcome', '1', '--attempt', str(review_attempt),
                    '--workers', str(review_workers), *bot_args)
        feedback_dir = run / 'judges' / f'r{previous}'
        if feedback_dir.is_dir():
            _write_json(feedback_dir / f'tool-feedback-{review_attempt:02}.json', collect_tool_feedback(run, previous))

    def author_and_rehearse(bots, *, is_lead):
        authors = run / 'authors' / f'r{number}'
        pending = [bot for bot in bots if not (authors / bot / f'attempt-{author_attempt:02}' / 'proposal.json').is_file()]
        bot_args = tuple(item for bot in bots for item in ('--bot', bot))
        if pending:
            pending_args = tuple(item for bot in pending for item in ('--bot', bot))
            execute('solving_mtg.league_sessions', *common, '--round', str(number),
                    '--matchup-feedback', '--judge-attempt', str(review_attempt),
                    '--attempt', str(author_attempt), '--workers', str(author_workers),
                    '--cost-decisions', '--cost-reductions', '--mana-affordability', '--priority-actions',
                    '--ordered-choices', '--battlefield-power', '--card-groups', *pending_args)
        gate = ('--require-selection',) if is_lead else ()
        execute('solving_mtg.league_trials', *common, '--round', str(number), '--seed', str(seed),
                '--attempt', str(author_attempt), '--matches', str(matches), '--workers', str(author_workers),
                '--stage', *gate, *bot_args)

    review([lead])
    author_and_rehearse([lead], is_lead=True)
    remaining = [bot for bot in roster if bot != lead]
    if remaining:
        review(remaining)
        author_and_rehearse(remaining, is_lead=False)
    execute('solving_mtg.league_coaching', *common, '--round', str(number),
            '--attempt', str(author_attempt), '--author-attempt', str(author_attempt), '--workers', str(author_workers))
    if start:
        execute('solving_mtg', *common, 'run-round', str(number), '--workers', str(author_workers))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', required=True, type=Path)
    parser.add_argument('--lead', required=True)
    parser.add_argument('--seed', required=True, type=int)
    parser.add_argument('--review-attempt', type=int, default=1)
    parser.add_argument('--author-attempt', type=int, default=1)
    parser.add_argument('--review-workers', type=int, choices=range(1, 17), default=6)
    parser.add_argument('--author-workers', type=int, choices=range(1, 9), default=4)
    parser.add_argument('--matches', type=int, default=12)
    parser.add_argument('--skip-review', action='store_true', help='Reuse completed reviews for the source round.')
    parser.add_argument('--start', action='store_true', help='Play this round once after all required checks.')
    args = parser.parse_args()
    run = args.run.resolve()
    tournament = Tournament(run)
    try:
        number = tournament.next_round_number()
        if (not tournament.settings().get('open_ended') or number is None or number < 2
                or tournament._round(number)['status'] != 'draft'):
            raise ValueError('Expected the next draft of an open-ended league with a closed baseline')
        roster = list(tournament.read_round(number - 1)['rulesets'])
        iterate(run, number, roster, lead=args.lead, seed=args.seed, review_attempt=args.review_attempt,
                author_attempt=args.author_attempt, review_workers=args.review_workers, author_workers=args.author_workers,
                matches=args.matches, start=args.start, skip_review=args.skip_review)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
