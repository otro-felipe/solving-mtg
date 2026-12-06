"""Prepare a compatible engine for the next manual round and preserve previous binaries."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from hashlib import sha256
from itertools import combinations
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from .engine import Engine, EnginePool
from .tournament import _seed, _write_json, play_match, validate_ruleset


def _archived_binary(tournament, revision):
    key = sha256(revision.encode()).hexdigest()
    return tournament.path / 'engines' / key / 'solving-engine'


def archived_engine(tournament, revision, *, timeout=30):
    archived = _archived_binary(tournament, revision)
    if not archived.is_file():
        return None
    engine = Engine(archived, timeout=timeout)
    if engine.version() != revision:
        raise ValueError('The archived engine does not match its frozen revision')
    return engine


def select_engine(tournament, binary=None, *, revision=None, timeout=30, fallback=None):
    """Use an explicit binary for live calls, or the preserved engine for a known revision."""
    if revision is None and binary is None:
        try:
            revision = tournament.engine_version()
        except FileNotFoundError:
            pass  # Legacy standalone archives can still use the normal fallback.
    if revision is not None and (engine := archived_engine(tournament, revision, timeout=timeout)):
        return engine
    if fallback is not None:
        return fallback()
    return Engine(timeout=timeout) if binary is None else Engine(binary, timeout=timeout)


def _pin(source, revision, directory):
    directory.mkdir(mode=0o700)
    target = directory / 'solving-engine'
    shutil.copyfile(source.binary, target)
    target.chmod(0o500)
    sidecar = source.binary.with_suffix('.revision')
    if sidecar.is_file():
        shutil.copyfile(sidecar, target.with_suffix('.revision'))
        target.with_suffix('.revision').chmod(0o400)
    engine = Engine(target)
    if engine.version() != revision:
        raise ValueError('The source engine changed while it was being preserved')
    return engine


def _validate(engine, decks, rulesets):
    if len(decks) < 2 or decks.keys() != rulesets.keys():
        raise ValueError('engine preflight requires the complete registered roster')
    for bot, deck in decks.items():
        ruleset = validate_ruleset(rulesets[bot], deck)
        for label, payload in (('deck', deck), ('ruleset', ruleset)):
            result = engine({f'validate_{label}': deepcopy(payload)})
            if result.get('valid') is not True:
                raise ValueError(f'{bot}: invalid {label}: {result.get("error") or "engine rejected input"}')


_OPTION_IDENTITY = ('id', 'type', 'card', 'player', 'zone', 'controller', 'index', 'value', 'mode')


def _decision_signature(decision):
    def choice(option):
        return {key: option[key] for key in _OPTION_IDENTITY if key in option}

    return {**{key: value for key, value in decision.items() if key not in {'chosen', 'options', 'observation'}},
            'options': [choice(option) for option in decision.get('options', [])],
            'chosen': choice(decision.get('chosen') or {})}


def _assert_invariant(old, new, pair, first):
    context = f'{pair[0]} / {pair[1]}, starts: {pair[first]}'
    if old['status'] != 'complete' or new['status'] != 'complete':
        raise ValueError(f'engine invariance failed for {context}: BO3 incomplete ({old["status"]}/{new["status"]})')
    if old['winner'] != new['winner'] or len(old['games']) != len(new['games']):
        raise ValueError(f'engine invariance failed for {context}: BO3 result changed')
    for number, (baseline, candidate) in enumerate(zip(old['games'], new['games'], strict=True), 1):
        context_game = f'{context}, game {number}'
        for field in ('status', 'winner', 'turns', 'seen', 'hands', 'profiles', 'inferred_archetypes', 'sideboard_plans'):
            if baseline.get(field) != candidate.get(field):
                raise ValueError(f'engine invariance failed for {context_game}: {field} changed')
        if len(baseline['decisions']) != len(candidate['decisions']):
            raise ValueError(f'engine invariance failed for {context_game}: number of decisions changed')
        for before, after in zip(baseline['decisions'], candidate['decisions'], strict=True):
            if _decision_signature(before) != _decision_signature(after):
                raise ValueError(f'engine invariance failed for {context_game}: decision {before.get("id")} changed')


def _check_pair(old, new, number, pair, settings, rulesets, *, correction=False):
    trial_seed = _seed(177205, 'engine-invariance-v1', number, *pair)
    params = {key: settings[key] for key in ('turn_cap', 'game_cap', 'open_archetypes')}
    params['postboard_archetypes'] = settings.get('postboard_archetypes', False)
    decks = [settings['decks'][bot] for bot in pair]
    unchanged = [rulesets[bot] for bot in pair]
    games = new_games = 0
    differences = []
    for first in (0, 1):
        inputs = dict(decks=decks, rulesets=unchanged, seed=trial_seed, first=first, **params)
        baseline = play_match(play_game=old, **inputs)
        candidate = play_match(play_game=new, **inputs)
        try:
            _assert_invariant(baseline, candidate, pair, first)
        except ValueError as difference:
            if not correction or baseline['status'] != 'complete' or candidate['status'] != 'complete':
                raise
            differences.append({'bots': list(pair), 'first': pair[first], 'difference': str(difference)})
        games += len(baseline['games'])
        new_games += len(candidate['games'])
    return games, new_games, differences


def prepare_engine(tournament, round_number, candidate_binary, *, previous_binary=None, workers=4, correction=None):
    """Compare both engines with the previous policy before pinning a future round."""
    if type(round_number) is not int or round_number < 2:
        raise ValueError('prepare-engine requires a following round')
    if type(workers) is not int or not 1 <= workers <= 8:
        raise ValueError('workers must be an integer between 1 and 8')
    if correction is not None and (not isinstance(correction, str) or not 1 <= len(correction.strip()) <= 400):
        raise ValueError('Provide a brief description of the rules correction')
    with tournament._lock():
        staged = tournament._round(round_number)
        if staged['status'] != 'draft':
            raise ValueError('engine preparation requires a draft round')
        tournament._require_previous_round(round_number)
        checkpoints = tournament.path / f'round-{round_number}-checkpoints'
        replays = tournament.path / 'replays'
        if (checkpoints.exists() and (not checkpoints.is_dir() or any(checkpoints.iterdir()))
                or any(replays.glob(f'r{round_number}-*.playmat-replay.zip'))):
            raise ValueError('engine preparation requires an untouched round without checkpoints or replays')
        previous = tournament._round(round_number - 1)
        config = tournament.settings()
        previous_revision = previous['settings']['engine_version']
        baseline = select_engine(tournament, previous_binary, revision=previous_revision)
        if baseline.version() != previous_revision:
            raise ValueError('Provide the previous round’s exact binary with --previous-engine')
        candidate = Engine(candidate_binary)
        revision = candidate.version()
        transitions = config.get('engine_transitions', [])
        if config['engine_version'] == revision:
            if transitions and transitions[-1]['round_number'] == round_number:
                return transitions[-1]
            raise ValueError('The candidate is already the active engine')
        decks = tournament._effective_decks(staged, config['decks'])
        baseline_decks = previous['settings']['decks']
        if decks.keys() != baseline_decks.keys() or decks.keys() != config['decks'].keys():
            raise ValueError('the previous and draft rounds must have the same registered roster')
        candidate_rules = {**previous['rulesets'], **staged['rulesets']}

        engines = tournament.path / 'engines'
        engines.mkdir(mode=0o700, exist_ok=True)
        with TemporaryDirectory(prefix='.preflight-', dir=engines) as directory:
            old = _pin(baseline, previous_revision, Path(directory) / 'previous')
            new = _pin(candidate, revision, Path(directory) / 'candidate')
            pairings = list(combinations(baseline_decks, 2))
            with (EnginePool(lambda: Engine(old.binary)) as baseline_pool,
                  EnginePool(lambda: Engine(new.binary)) as candidate_pool):
                _validate(baseline_pool, baseline_decks, previous['rulesets'])
                _validate(candidate_pool, decks, candidate_rules)
                if decks != baseline_decks or candidate_rules != previous['rulesets']:
                    _validate(candidate_pool, baseline_decks, previous['rulesets'])
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    checks = list(pool.map(lambda pair: _check_pair(baseline_pool, candidate_pool, round_number, pair,
                        previous['settings'], previous['rulesets'], correction=correction is not None), pairings))
            for engine, version in ((old, previous_revision), (new, revision)):
                archived = _archived_binary(tournament, version)
                if archived.exists():
                    if Engine(archived).version() != version:
                        raise ValueError('The preserved engine does not match its expected revision')
                else:
                    engine.binary.parent.rename(archived.parent)
        transition = {'round_number': round_number, 'previous_engine_version': previous_revision, 'engine_version': revision}
        paired = {'pairings': len(pairings), 'paired_bo3': 2 * len(pairings), 'paired_games': sum(old for old, _, _ in checks)}
        if correction is None:
            transition['invariance'] = paired
        else:
            differences = [difference for _, _, changes in checks for difference in changes]
            transition.update(rules_correction=correction.strip(), paired_validation={**paired,
                'candidate_games': sum(new for _, new, _ in checks), 'changed_bo3': len(differences), 'differences': differences})
        config.update(engine_version=revision, engine_transitions=[*transitions, transition])
        _write_json(tournament.path / 'tournament.json', config)
        return transition
