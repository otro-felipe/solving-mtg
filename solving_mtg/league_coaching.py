"""Independent coaching of one author's process using private, seat-scoped evidence."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from math import isfinite
from pathlib import Path
import re
import subprocess

from .analytics import _outcome
from .league_session_mcp import AUTHOR_TOOLS, SessionScope
from .league_sessions import compact_json, decode_object, run_session, write_private
from .tournament import MAX_ROUNDS, Tournament


_DECK_LABEL = 'Tu lista registrada: '
_PAYLOAD_LABELS = (_DECK_LABEL, 'Reglas aprobadas anteriores:', 'Feedback del juez y ensayos que puedes usar:')
_ARMS = ('rules', 'deck', 'bundle')
_GAME_READS = {'read_game', 'compact_game_history'}


def _object(path):
    value = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(value, dict):
        raise ValueError(f'Expected an object in {path.name}')
    return value


def _card_counts(value):
    return isinstance(value, dict) and all(
        isinstance(card, str) and 0 < len(card.strip()) <= 160 and type(count) is int and count > 0
        for card, count in value.items())


def _deck_delta(before, after):
    if after is None:
        return {}
    if not isinstance(before, dict) or not isinstance(after, dict) or not all(
        _card_counts(deck.get(zone)) for deck in (before, after) for zone in ('main', 'sideboard')
    ):
        return None
    result = {}
    for zone in ('main', 'sideboard'):
        previous, candidate = Counter(before[zone]), Counter(after[zone])
        if previous != candidate:
            result[zone] = {'in': dict(candidate - previous), 'out': dict(previous - candidate)}
    return result


def _rationale(value):
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    excerpts = [item[:1200] for item in value if isinstance(item, str) and item.strip()]
    return excerpts if len(excerpts) <= 8 else excerpts[:4] + excerpts[-4:]


def _numeric_fields(value, fields):
    return {field: value[field] for field in fields if isinstance(value, dict) and
            type(value.get(field)) in (int, float) and isfinite(value[field])}


def _trial_summary(path, bot, previous, opponents):
    if not path.is_file():
        return None
    trial = _object(path)
    if (trial.get('bot_id'), trial.get('source_round')) != (bot, previous):
        raise ValueError('Trial identity does not match the audited author')
    arms = {}
    source_arms = trial.get('arms')
    if not isinstance(source_arms, dict):
        raise ValueError('Trial arms must be an object')
    for arm, reports in source_arms.items():
        if arm not in _ARMS or not isinstance(reports, list):
            continue
        summaries = []
        for row in reports:
            if not isinstance(row, dict) or row.get('bot_id') != bot or row.get('opponent_bot_id') not in opponents:
                continue
            comparison = row.get('comparison', {})
            if not isinstance(comparison, dict):
                continue
            paired = _numeric_fields(comparison, ('paired_matches_per_arm', 'delta_win_rate', 'incomplete_blocks',
                                                   'changed_results'))
            interval = comparison.get('ci95_win_rate')
            if isinstance(interval, list) and len(interval) == 2 and all(
                type(value) in (int, float) and isfinite(value) for value in interval
            ):
                paired['ci95_win_rate'] = interval
            groups = {key: _numeric_fields(row.get(key), ('matches', 'wins', 'losses', 'draws', 'win_rate'))
                      for key in ('baseline', 'candidate')}
            summaries.append({'opponent_bot_id': row['opponent_bot_id'], 'comparison': paired, **groups})
        arms[arm] = summaries
    recommendation = trial.get('recommended')
    recommended = recommendation if isinstance(recommendation, str) and recommendation in arms else None
    return {'source_round': previous, 'arms': arms, 'recommended': recommended,
            **_numeric_fields(trial, ('trial_bo3_per_arm',))}


def _receipt_games(tool, data):
    if tool in _GAME_READS:
        return [data]
    if tool == 'read_game_batch' and isinstance(data.get('games'), list):
        return data['games']
    return []


def _tool_use(path, bot, previous, opponents):
    calls, examples, games = {}, {}, set()
    games_by_opponent = {opponent: set() for opponent in opponents}
    games_by_stage = {opponent: {'g1': Counter(), 'postboard': Counter()} for opponent in opponents}
    feedback_receipts, started, seen = [], {}, set()
    turn_completed = False
    game_pattern = re.compile(rf'r{previous}-c[0-9]+-m[0-9]+-g[0-9]+')
    with path.open(encoding='utf-8') as stream:
        for line in stream:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict):
                continue
            event_type = event.get('type')
            if event_type == 'turn.completed':
                turn_completed = True
            if event_type not in {'item.started', 'item.completed'}:
                continue
            item = event.get('item')
            if not isinstance(item, dict) or (item.get('type'), item.get('server')) != ('mcp_tool_call', 'league_evidence'):
                continue
            tool, call_id = item.get('tool'), item.get('id')
            if tool not in AUTHOR_TOOLS or not isinstance(call_id, str) or not re.fullmatch(r'item_[0-9]+', call_id):
                continue
            if event_type == 'item.started':
                started[call_id] = tool
                continue
            if call_id in seen:
                continue
            seen.add(call_id)
            result = item.get('result')
            result = result if isinstance(result, dict) else {}
            data = result.get('structured_content', result.get('structuredContent'))
            if isinstance(data, dict) and (data.get('bot_id', bot), data.get('round', previous)) != (bot, previous):
                continue
            success = (item.get('status') == 'completed' and not item.get('error')
                       and not (result.get('is_error') or result.get('isError')) and isinstance(data, dict))
            stats = calls.setdefault(tool, {'completed': 0, 'failed': 0})
            status = 'completed' if success else 'failed'
            stats[status] += 1
            representatives = examples.setdefault((tool, status), [])
            example = {'tool': tool, 'call_id': call_id}
            if not success:
                if len(representatives) < 2:
                    representatives.append({**example, 'status': 'failed'})
                continue
            if tool == 'report_tournament_feedback':
                feedback_id = data.get('feedback_id')
                if isinstance(feedback_id, str) and re.fullmatch(r'feedback-[0-9a-f]{32}', feedback_id):
                    feedback_receipts.append({'call_id': call_id, 'feedback_id': feedback_id})
            args = item.get('arguments')
            args = args if isinstance(args, dict) else {}
            filters = args.get('filters')
            rival = filters.get('opponent_bot_id') if isinstance(filters, dict) else None
            if rival in opponents:
                example['opponent_bot_id'] = rival
            example.update(_numeric_fields(data, ('total_rows', 'total_decisions', 'total_eligible', 'total_references')))
            for view in _receipt_games(tool, data):
                game = view.get('game') if isinstance(view, dict) else None
                if not isinstance(game, dict) or game.get('opponent_bot_id') not in opponents:
                    continue
                game_id = game.get('id')
                if not isinstance(game_id, str) or not game_pattern.fullmatch(game_id):
                    continue
                opponent = game['opponent_bot_id']
                if game_id not in games:
                    games.add(game_id)
                    games_by_opponent[opponent].add(game_id)
                    number, outcome = game.get('game_number'), game.get('outcome')
                    if type(number) is int and number > 0 and outcome in ('win', 'loss', 'draw', 'incomplete'):
                        games_by_stage[opponent]['g1' if number == 1 else 'postboard'][outcome] += 1
                if 'game_id' not in example:
                    decisions = view.get('decisions')
                    if (isinstance(decisions, list) and decisions and isinstance(decisions[0], dict) and
                            type(decisions[0].get('id')) is int):
                        example['decision_id'] = decisions[0]['id']
                    example.update(game_id=game_id, opponent_bot_id=game['opponent_bot_id'])
            if len(representatives) < 2:
                representatives.append(example)
    pending = [{'call_id': call_id, 'tool': tool} for call_id, tool in started.items() if call_id not in seen]
    return {'counts': calls, 'games_read': sorted(games)[:24], 'distinct_games_read': len(games),
            'games_read_by_opponent': {opponent: len(read) for opponent, read in games_by_opponent.items()},
            'games_read_by_stage': {opponent: {stage: dict(outcomes) for stage, outcomes in stages.items() if outcomes}
                                    for opponent, stages in games_by_stage.items() if any(stages.values())},
            'turn_completed': turn_completed, 'pending_calls': pending[:8], 'feedback_receipts': feedback_receipts[:24],
            'examples': [example for group in examples.values() for example in group]}


def _author_prompt_parts(directory):
    lines = (directory / 'prompt.md').read_text(encoding='utf-8').splitlines()
    deck_line = next((line[len(_DECK_LABEL):] for line in lines if line.startswith(_DECK_LABEL)), None)
    deck = json.loads(deck_line) if deck_line else None
    instructions = '\n'.join(line for line in lines if not line.startswith(_PAYLOAD_LABELS))
    return deck, instructions


def _proposed_rules(proposal, strategy, prior):
    patch = proposal.get('ruleset_changes')
    if isinstance(patch, dict):
        upserts = patch.get('upsert_rules', [])
        removed = patch.get('remove_rules', [])
    elif prior:
        old = {rule['id']: rule for rule in prior.get('rules', [])}
        new = {rule['id']: rule for rule in strategy.get('rules', []) if isinstance(rule, dict) and 'id' in rule}
        upserts = [rule for key, rule in new.items() if rule != old.get(key)]
        removed = sorted(old.keys() - new.keys())
    else:
        return {}
    summaries = []
    for rule in upserts[:12]:
        summary = {key: rule[key] for key in ('id', 'decision', 'priority', 'when', 'then') if key in rule}
        if len(compact_json(summary)) > 1600:
            summary = {'id': rule['id'], 'decision': rule['decision'], 'conditions_omitted': True}
        summaries.append(summary)
    return {'upsert_rules': summaries, 'remove_rules': removed[:12],
            'total_upserts': len(upserts), 'total_removals': len(removed)}


def _matchup_results(archive, bot, opponents):
    results = {}
    for cross in archive.get('confrontations', []):
        if bot not in cross['bots']:
            continue
        seat = cross['bots'].index(bot)
        opponent = cross['bots'][1 - seat]
        if opponent not in opponents:
            continue
        counts = {'bo3': Counter(), 'g1': Counter(), 'postboard': Counter()}
        for match in cross['matches']:
            counts['bo3'][_outcome(match, seat)] += 1
            for game in match['games']:
                counts['g1' if game['game_number'] == 1 else 'postboard'][_outcome(game, seat)] += 1
        results[opponent] = {stage: dict(outcomes) for stage, outcomes in counts.items()}
    return results


def author_audit_input(directory, bot, round_number, opponents, *, prior=None):
    deck, instructions = _author_prompt_parts(directory)
    proposal = (_object(directory / 'proposal.json') if round_number > 1
                else {'ruleset': _object(directory / 'ruleset.json')})
    strategy = proposal.get('ruleset')
    if not isinstance(strategy, dict) or (strategy.get('id'), strategy.get('version')) != (bot, f'r{round_number}'):
        raise ValueError('Artifact identity does not match the audited author')
    proposed_opponents = proposal.get('test_opponents')
    return {
        'author_instructions': instructions,
        'registered_deck': deck,
        'rationale': _rationale(proposal.get('rationale')),
        'deck_delta': _deck_delta(deck, proposal.get('deck_candidate')),
        'proposed_rules': _proposed_rules(proposal, strategy, prior),
        'test_opponents': (list(dict.fromkeys(rival for rival in proposed_opponents if rival in opponents))
                           if isinstance(proposed_opponents, list) else []),
        'evidence_tool_use': _tool_use(directory / 'native.jsonl', bot, round_number - 1, opponents),
        'trial': _trial_summary(directory / 'trial.json', bot, round_number - 1, opponents),
    }


def _text(value):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 1600


def parse_audit(text, bot, round_number, opponents):
    audit = decode_object(text)
    if type(audit.get('round')) is not int or (audit.get('bot_id'), audit['round']) != (bot, round_number):
        raise ValueError('Audit identity does not match the assigned author')
    if set(audit) != {'bot_id', 'round', 'prompt_changes', 'analysis_changes', 'test_next'}:
        raise ValueError('Unexpected coach audit fields')
    for field in ('prompt_changes', 'analysis_changes'):
        changes = audit[field]
        if not isinstance(changes, list) or len(changes) > 8 or not all(map(_text, changes)):
            raise ValueError(f'{field} must contain up to eight concise changes')
    test = audit['test_next']
    expected = {'kind', 'opponent_bot_id', 'hypothesis', 'evidence', 'test'}
    if not isinstance(test, dict) or test.get('kind') not in ('tech_card', 'retain'):
        raise ValueError('test_next must recommend a concrete tech card or a justified retention')
    if test['kind'] == 'tech_card':
        expected.add('swap')
        swap = test.get('swap')
        if not isinstance(swap, dict) or set(swap) != {'zone', 'in', 'out'} or swap['zone'] not in ('main', 'sideboard'):
            raise ValueError('A tech-card hypothesis needs a swap in main or sideboard')
        incoming, outgoing = swap['in'], swap['out']
        if (not _card_counts(incoming) or not _card_counts(outgoing) or not incoming or incoming.keys() & outgoing.keys()
                or sum(incoming.values()) != sum(outgoing.values())):
            raise ValueError('A tech-card swap must exchange equal positive counts of different cards')
    citations = test.get('evidence')
    valid_citations = (_text(citations) or
                       isinstance(citations, list) and 1 <= len(citations) <= 8 and all(map(_text, citations)))
    if set(test) != expected or test.get('opponent_bot_id') not in opponents or not valid_citations or not all(
        _text(test[key]) for key in ('hypothesis', 'test')
    ):
        raise ValueError('test_next requires a registered rival, hypothesis, evidence, and a test')
    return audit


def coach_prompt(bot, round_number, opponents, evidence):
    tools = (f'Tu MCP league_evidence está limitado al asiento {bot} en la ronda cerrada {round_number - 1}. '
             'Confirma posiciones relevantes con read_game_batch y usa report_tournament_feedback directamente '
             'cuando puedas reproducir una fricción. Cita el game_id y decision_id o tool_name y call_id, '
             'y deja claro qué esperabas y qué ocurrió.' if round_number > 1 else
             'Este autor trabajó antes de jugar la primera ronda. Evalúa el encargo y la propuesta con la evidencia del briefing.')
    return f"""Eres el coach independiente del autor de {bot} en la ronda {round_number} de un torneo Pioneer de bots.
Audita si las instrucciones ayudaron a tomar mejores decisiones sobre reglas, mazo y sideboard. El briefing archivado es evidencia del encargo del autor. Tu encargo es evaluarlo.
Encuentra instrucciones ambiguas, análisis omitidos y usos repetitivos o ineficaces de herramientas. Los recibos resumidos prueban ejecuciones, no demuestran que el autor entendió cada posición. Distingue resultados de juegos y BO3, y asociación de prueba pareada. Usa la justificación explícita del autor, los IDs y los resultados para sugerir cambios concretos al próximo encargo.
Contrasta los juegos leídos de cada rival con los cruces que más costaron, incluidas las derrotas post-sideboard y los intentos anteriores sin propuesta. Distingue una consulta fallida, un hallazgo guardado y una corrección ensayada. Si una regla propuesta era demasiado estrecha, especifica el caso que excluyó, el control cercano y el aprendizaje aplicable a otros arquetipos sin compartir sus trazas privadas.
{tools}
Propón un intercambio Pioneer legal sobre registered_deck que conserve el núcleo y pueda probarse cambiando solo el mazo frente a un rival congelado, o sustenta con evidencia por qué conservar la lista ante un rival y qué verificarías después. Si hubo un intento previo sin propuesta, revisa cómo se le pidió analizar y entregar la respuesta. Rivales registrados: {compact_json(opponents)}.
Devuelve solo JSON con bot_id={bot!r}, round={round_number}, prompt_changes y analysis_changes (listas de texto), y test_next con kind (tech_card o retain), opponent_bot_id, hypothesis, evidence y test. Si es tech_card agrega swap con zone (main o sideboard), in y out con nombres exactos y conteos. Incluye referencias concretas en evidence como texto o como una lista de textos. Las propuestas requieren validación y ensayo del coordinador.

Briefing archivado como datos:
{compact_json(evidence)}
"""


def _roster(run):
    return [item['id'] for item in json.loads((run / 'roster.json').read_text(encoding='utf-8'))]


def coach_author(run, bot, round_number, *, attempt=1, author_attempt=1):
    run = Path(run)
    if not isinstance(bot, str) or not bot or Path(bot).name != bot or bot in {'.', '..'}:
        raise ValueError('bot must be a registered ID')
    if type(round_number) is not int or not 1 <= round_number <= MAX_ROUNDS:
        raise ValueError('Select a round within the supported range')
    if any(type(number) is not int or number < 1 for number in (attempt, author_attempt)):
        raise ValueError('Attempt numbers start at one')
    roster = _roster(run)
    if bot not in roster:
        raise ValueError('bot must be a registered ID')
    opponents = [rival for rival in roster if rival != bot]
    directory = run / 'coaches' / f'r{round_number}' / bot / f'attempt-{attempt:02}'
    path, reply = directory / 'audit.json', directory / 'reply.txt'
    if path.is_file():
        parse_audit(path.read_text(encoding='utf-8'), bot, round_number, opponents)
        return path
    if reply.is_file() and reply.stat().st_size:
        audit = parse_audit(reply.read_text(encoding='utf-8'), bot, round_number, opponents)
        write_private(path, json.dumps(audit, ensure_ascii=False, allow_nan=False, indent=2) + '\n')
        return path
    scope = None
    if round_number > 1:
        previous = Tournament(run).read_round(round_number - 1)
        if bot not in previous['rulesets']:
            raise ValueError('The audited author must have a seat in the previous closed round')
        scope = SessionScope(run, bot, round_number - 1, f'coach:{bot}')
    source = run / 'authors' / f'r{round_number}' / bot / f'attempt-{author_attempt:02}'
    prior = previous['rulesets'][bot] if scope else None
    evidence = author_audit_input(source, bot, round_number, opponents, prior=prior)
    if scope:
        evidence['matchup_results'] = _matchup_results(previous, bot, opponents)
    if (snapshot_path := run / f'round-{round_number}.json').is_file():
        snapshot = _object(snapshot_path)
        if snapshot.get('status') in {'running', 'closed'}:
            evidence['registered_deck'] = snapshot['settings']['decks'][bot]
            evidence['registered_ruleset_version'] = snapshot['rulesets'][bot]['version']
    earlier_attempts = []
    for number in range(1, author_attempt):
        earlier = source.parent / f'attempt-{number:02}'
        if (earlier / 'prompt.md').is_file():
            _, instructions = _author_prompt_parts(earlier)
            summary = {'attempt': number, 'instructions': instructions,
                       'proposal_available': (earlier / 'proposal.json').is_file()}
            if (trace := earlier / 'native.jsonl').is_file():
                summary['evidence_tool_use'] = _tool_use(trace, bot, round_number - 1, opponents)
            earlier_attempts.append(summary)
    if earlier_attempts:
        evidence['earlier_attempts'] = earlier_attempts
    output = run_session(directory, coach_prompt(bot, round_number, opponents, evidence), scope=scope)
    audit = parse_audit(output.read_text(encoding='utf-8'), bot, round_number, opponents)
    write_private(path, json.dumps(audit, ensure_ascii=False, allow_nan=False, indent=2) + '\n')
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', required=True, type=Path)
    parser.add_argument('--round', required=True, type=int, choices=range(1, MAX_ROUNDS + 1))
    parser.add_argument('--attempt', type=int, default=1)
    parser.add_argument('--author-attempt', type=int, default=1)
    parser.add_argument('--workers', type=int, choices=range(1, 9), default=4)
    parser.add_argument('--bot', action='append')
    args = parser.parse_args()
    roster = _roster(args.run)
    bots = args.bot or roster
    if len(set(bots)) != len(bots) or set(bots) - set(roster):
        parser.error('Select distinct registered bot IDs')
    failed = False
    with ThreadPoolExecutor(max_workers=args.workers) as executor:
        jobs = {executor.submit(coach_author, args.run, bot, args.round, attempt=args.attempt,
                                author_attempt=args.author_attempt): bot for bot in bots}
        for job in as_completed(jobs):
            try:
                print(compact_json({'bot': jobs[job], 'audit': str(job.result())}), flush=True)
            except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
                failed = True
                print(compact_json({'bot': jobs[job], 'error': type(error).__name__}), flush=True)
    return 1 if failed else 0


if __name__ == '__main__':
    raise SystemExit(main())
