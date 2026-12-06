"""Prepare bounded judge dossiers and launch independent, clean reviewer sessions."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import fcntl
import json
from pathlib import Path
import re
from subprocess import TimeoutExpired

from .analytics import _at_seat, _decision, _hand_evidence, _records
from .league_evidence import sample_judge_matches
from .league_session_mcp import SessionScope
from .league_sessions import compact_json, run_session, write_private
from .rule_analytics import _own_decisions
from .tournament import Tournament, _write_json


def label(option):
    if not isinstance(option, dict):
        return option
    value = option.get('value')
    return option.get('card') or option.get('player') or (value if value is not None else option.get('type'))


def board(cards):
    if not isinstance(cards, list):
        return []
    return [[card.get(k) for k in ('controller', 'card', 'power', 'toughness', 'tapped')]
            for card in cards if isinstance(card, dict) and card.get('card')]


def decision_evidence(records):
    evidence = []
    last_state = {}
    for record in records:
        chosen = label(record.get('chosen'))
        options = list(dict.fromkeys(x for option in record.get('options', [])
                                     if isinstance(x := label(option), (str, int, bool))))
        if chosen in ('pass', 'done', 'decline') and len(options) <= 1 and not record.get('guarded'):
            continue
        item = {key: value for key in ('id', 'turn', 'step', 'decision', 'rule_id', 'guarded')
                if (value := record.get(key)) is not None}
        observation = record.get('observation') or {}
        state = {
            'hand': observation.get('own_hand'), 'board': board(observation.get('battlefield')),
            'stack': board(observation.get('stack')), 'source': observation.get('source_card'),
            'life': [observation.get('own_life'), observation.get('opponent_life')],
            'mana_due': observation.get('remaining_mana_cost'), 'revolt': observation.get('revolt'),
            'choice_context': observation.get('choice_context'),
            'selection': observation.get('selection'),
        }
        changes = {key: value for key, value in state.items() if key not in last_state or last_state[key] != value}
        last_state = state
        evidence.append({**item, 'actual': chosen, 'alternatives': [option for option in options if option != chosen][:5],
                         'state_changes': changes})
    return evidence


def review_prompt(bot, round_number, packet=None, *, opponent=None):
    if opponent is not None:
        return _matchup_prompt(bot, round_number, opponent, packet)
    context = ''
    if packet is not None:
        sample = packet['sample']
        games = []
        for game in packet['games']:
            evidence = game['decisions']
            selected = evidence[:8] + evidence[max(8, len(evidence) - 6):]
            games.append({**{key: game[key] for key in ('game', 'hand', 'sideboard')},
                          'selected_decisions': [{key: value for key, value in entry.items() if key != 'state_changes'}
                                                 for entry in selected]})
        context = compact_json({'matches': sample['matches'], 'shortfall': sample['shortfall'], 'games': games,
                                'registered_deck': packet['registered_deck'], 'ruleset': packet['ruleset']})
    return f"""Eres juez independiente de {bot} en round {round_number}. Recibes una muestra aleatoria de dos BO3 ganados y dos perdidos, o menos si hubo shortfall. Revisa cada BO3 y sus juegos. Para cada partida inspecciona decisiones concretas con el MCP league_evidence de tu asiento. Usa compact_game_history con game_id y next_cursor para reconstruir líneas, read_game con decision_id para ampliar las alternativas, y report_tournament_feedback si encuentras fricción del motor, reglas, DSL, MCP o replay. Contrasta manos, rival, fase y prioridad, cartas, maná, objetivos y las alternativas ofrecidas. Compara la intención y el efecto de las reglas con lo que se ejecutó. Una mala elección puede revelar un gatillo, un respaldo, el motor o falta de evidencia. No califiques como error una alternativa razonable ni atribuyas la tasa de victorias de una carta sin leer la línea concreta.

Cuando aparezca Ward, revisa el coste antes de apuntar al objetivo, si valía la pena pagarlo y qué alternativas tenía para descartarse o pagarlo de otra forma. Si el rival fuerza un sacrificio, verifica qué opciones eran elegibles y cuál conserva mejor el plan, el bloqueo o las fuentes de daño. Cita las decisiones vinculadas y distingue las decisiones sin alternativa real. Si falta el contexto que permitiría distinguir el coste de otro efecto, regístralo como problema de evidencia.

Muestra, decisiones de inicio y cierre, lista propia y reglas vigentes:
{context}

Devuelve un objeto JSON con `bot_id`, `round`, `reviewed_matches` (ids), `findings` y `proposals`. Por hallazgo: `match_id`, `game_id`, `decision_id` si existe, `severity` (blunder, mistake, missed_opportunity, reasonable, tooling), `observed`, `alternative`, `reason`, `layer` (ruleset,deck,dsl,engine,mcp,replay). Explica cuándo era legal, qué conserva o mejora y si fue comprobado o es hipótesis. Incluye aciertos útiles de las victorias. Por propuesta: `opponent_id`, `change`, `test` y `priority`. Distingue cambios de reglas, main y sideboard. Sugiere intercambios concretos que mantengan el plan del arquetipo. Respeta cartas y condiciones que el bot puede saber al hacer la jugada. Cita los juegos y decisiones exactos. Solo JSON.
"""


def _pivotal_decisions(records):
    def weight(record):
        observation = record.get('observation') or {}
        kind = record.get('decision')
        options = record.get('options') or []
        turn = record.get('turn')
        choices = {name for option in options if isinstance(name := label(option), (str, int, bool))}
        if observation.get('choice_context'):
            return 9
        if record.get('guarded'):
            return 8
        if len(choices) > 1 and kind in {'target', 'mana', 'attackers', 'blockers', 'block_target', 'mode'}:
            return 7
        if kind in {'mulligan', 'bottom'}:
            return 4
        if len(choices) > 1:
            life = observation.get('own_life')
            return 6 if (type(life) is int and life <= 5) or (type(turn) is int and turn <= 3) else 5
        return 0

    ranked = sorted(records, key=weight, reverse=True)
    for record in ranked[:2]:
        projected = _decision(record)
        evidence = decision_evidence([projected])
        if not evidence:
            yield {'id': projected['id'], 'actual': label(projected.get('chosen')),
                   'decision': projected.get('decision'), 'turn': projected.get('turn')}
            continue
        entry = evidence[0]
        state = entry['state_changes']
        state['board'], state['stack'] = state['board'][:8], state['stack'][:4]
        if state.get('hand'):
            state['hand'] = state['hand'][:10]
        yield entry


def _sample_packet(archive, bot, sample, *, brief=False):
    matches_wanted = {entry['match_id'] for entry in sample['matches']}
    games_wanted = [entry['id'] for match in sample['matches'] for entry in match['games']]
    games = {}
    for row, game, seat, sideboard in _records(archive, bot, 'game', match_ids=matches_wanted, filters=sample.get('filters')):
        raw = _own_decisions(game, seat)
        picture = {'game': row, 'hand': _hand_evidence(_at_seat(game.get('hands'), seat)), 'sideboard': sideboard}
        if brief:
            candidates = list(_pivotal_decisions(raw))
            read = {'game_id': row['id'], 'limit': 1}
            if candidates:
                read['decision_id'] = candidates[0]['id']
            picture.update(candidates=candidates, read_game=read)
        else:
            picture['decisions'] = decision_evidence(_decision(item) for item in raw)
        games[row['id']] = picture
    return {'sample': sample, 'games': [games[game] for game in games_wanted],
            'registered_deck': archive['settings']['decks'][bot], 'ruleset': archive['rulesets'][bot]}


def packets(archive, roster, seed):
    for bot in roster:
        sample = sample_judge_matches(archive, bot_id=bot, seed=seed)
        yield bot, _sample_packet(archive, bot, sample)


def matchup_jobs(archive, roster, opponents=None):
    available = archive['rulesets']
    roster = tuple(dict.fromkeys(roster))
    rivals = set(available if opponents is None else opponents)
    if (set(roster) | rivals) - available.keys():
        raise ValueError('Expected bot and opponent IDs registered in this round')
    pairings = {frozenset(row['bots']) for row in archive['confrontations']}
    for bot in roster:
        for opponent in available:
            if opponent in rivals and opponent != bot and frozenset((bot, opponent)) in pairings:
                yield bot, opponent


def matchup_packet(archive, bot, opponent, seed):
    sample = sample_judge_matches(archive, bot_id=bot, seed=seed, filters={'opponent_bot_id': opponent})
    return _sample_packet(archive, bot, sample, brief=True)


def _matchup_prompt(bot, number, opponent, packet):
    sample = packet['sample']
    source = packet['ruleset']
    active = {item['rule_id'] for game in packet['games'] for item in game['candidates'] if item.get('rule_id')}
    rules = source.get('rules', [])
    policy = {'id': source.get('id'), 'version': source.get('version'), 'total_rules': len(rules),
              'rules_for_dossier_candidates': [rule for rule in rules if rule.get('id') in active]}
    context = compact_json({'matches': sample['matches'], 'eligible': sample['eligible'], 'shortfall': sample['shortfall'],
                            'games': packet['games'], 'registered_deck': packet['registered_deck'], 'ruleset': policy})
    return f"""Eres juez independiente de {bot} contra {opponent} en la ronda {number}. Revisa solo ese enfrentamiento, desde el asiento de {bot}. La muestra se sorteó sin reemplazo, con hasta dos BO3 ganados y dos perdidos. Reporta los faltantes que indica shortfall.

Para cubrir todos los juegos, ejecuta exactamente una llamada read_game por cada objeto `read_game` de abajo, con esos argumentos. Cada juego ya trae mano, sideboard y hasta dos candidatos; son puntos de partida, no errores confirmados. Si hace falta comprobar una secuencia decisiva, haz una segunda llamada puntual con decision_id y limit 1. Usa compact_game_history como respaldo de una sola ventana. Por ejemplo, {{"game_id":"ID del dossier","mode":"focused","turn_min":5,"turn_max":5,"limit":5}}. Si devuelve next_cursor, sigue con los mismos filtros cuando necesites las decisiones restantes de esa ventana. Evita recorrer el historial completo página por página. Usa `opponent_bot_id` = {opponent!r} en los filtros de estadísticas. Para contrastar un hallazgo con otra jugada que sí funcionó, toma el decision_row_id de decision_matchup_stats y pide un juego con sample_decision_evidence. Lee esa decisión con read_game o un conjunto adicional de anclas con read_game_batch. El dossier solo incluye reglas de sus candidatos. Para leer cualquier regla exacta del ruleset congelado, llama read_frozen_ruleset con rule_id. Si una jugada no se puede verificar, marca la evidencia insuficiente. Registra con report_tournament_feedback las limitaciones de motor, DSL, MCP o replay que puedas reproducir.

Revisa mana y prioridad, el momento del removal, el coste y objetivo de Ward, y qué recurso conserva el plan frente a sacrificios. Incluye aciertos y distingue una mala regla, una carta que no rinde y una alternativa razonable. Cada cambio debe sostenerse en una decisión legal y una prueba contra el rival congelado. Omite hallazgos sin contenido verificable. Conserva el núcleo del arquetipo al proponer cambios de main o sideboard.

Dossier del enfrentamiento:
{context}

Devuelve solo JSON con `bot_id`, `round`, `opponent_id` exactamente {opponent!r}, `reviewed_matches` con todos los ids de partidas asignadas y `reviewed_games` con todos los ids de juegos del dossier. Si leíste juegos adicionales para contrastar, enuméralos en `supplemental_games`. Agrega `findings` y `proposals` como listas. Cada hallazgo incluye match_id y game_id copiados de la muestra, decision_id si existe, severity (blunder, mistake, missed_opportunity, reasonable, tooling), observed, alternative, reason y layer (ruleset, deck, dsl, engine, mcp, replay). Usa `observations` para comentarios generales del cruce y evidencia complementaria. Cada propuesta incluye opponent_id igual a {opponent!r}, change, test y priority.
"""


def parse_review(text, bot, number, sample, *, opponent=None):
    output = text.strip()
    block = re.fullmatch(r'```(?:json)?\s*([\s\S]+?)\s*```', output)
    review = json.loads(block[1] if block else output)
    matches = {entry['match_id'] for entry in sample['matches']}
    if (not isinstance(review, dict) or (review.get('bot_id'), review.get('round')) != (bot, number)
            or not _covers(review.get('reviewed_matches'), matches)):
        raise ValueError('Judge did not account for the assigned bot and complete sample')
    if opponent is not None:
        games = {game['id']: match['match_id'] for match in sample['matches'] for game in match['games']}
        read, extra = review.get('reviewed_games'), review.get('supplemental_games', [])
        if (review.get('opponent_id') != opponent or not _unique_ids(read) or not _unique_ids(extra)
                or not games.keys() <= set(read) or games.keys() & set(extra)):
            raise ValueError('Judge did not account for the assigned opponent and complete sample')
        review['reviewed_games'] = [game_id for game_id in read if game_id in games]
        supplemental = list(dict.fromkeys([*(game_id for game_id in read if game_id not in games), *extra]))
        if supplemental:
            review['supplemental_games'] = supplemental
        findings, proposals = review.get('findings'), review.get('proposals')
        if (not isinstance(findings, list) or any(not isinstance(item, dict) or not isinstance(item.get('game_id'), str)
                or item['game_id'] not in games or item.get('match_id') != games[item['game_id']] for item in findings)
                or not isinstance(proposals, list) or any(not isinstance(item, dict) or item.get('opponent_id') != opponent
                                                          for item in proposals)):
            raise ValueError('Judge cited a finding or proposal outside the assigned matchup')
    return review


def _covers(values, expected):
    return _unique_ids(values) and set(values) == set(expected)


def _unique_ids(values):
    return (isinstance(values, list) and all(isinstance(value, str) and value for value in values)
            and len(values) == len(set(values)))


def judge(run, bot, number, attempt, packet):
    # Keep the staged dossier near the session and copy it before launching the isolated reviewer.
    directory = run / 'judges' / f'r{number}' / bot / f'attempt-{attempt:02}'
    directory = directory.resolve()
    result = run_session(directory, review_prompt(bot, number, packet),
                         attachments={'evidence.json': compact_json(packet)},
                         scope=SessionScope(run, bot, number, f'judge:{bot}'))
    review = parse_review(result.read_text(), bot, number, packet['sample'])
    write_private(directory / 'review.json', json.dumps(review, indent=2, ensure_ascii=False) + '\n')
    return len(review.get('findings', []))


def _matchup_directory(run, bot, opponent, number, attempt):
    if any(Path(identity).name != identity or identity in {'.', '..'} for identity in (bot, opponent)):
        raise ValueError('Bot and opponent IDs must be individual directory names')
    return (run / 'judges' / f'r{number}' / bot / 'matchups' / opponent / f'attempt-{attempt:02}').resolve()


def _matchup_summary(review, status):
    return {'bot': review['bot_id'], 'opponent': review['opponent_id'], 'status': status,
            'sample_shortfall': review['sample_shortfall'], 'sample_eligible': review['sample_eligible'],
            'reviewed_matches': len(review['reviewed_matches']), 'reviewed_games': len(review['reviewed_games']),
            'findings': len(review['findings'])}


def _missing_read_receipts(session, games):
    missing = set(games)
    receipts = session / 'native.jsonl'
    if missing and receipts.is_file():
        with receipts.open(encoding='utf-8') as stream:
            for line in stream:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue
                item = event.get('item') or {}
                if (event.get('type'), item.get('type'), item.get('server'), item.get('status')) != (
                        'item.completed', 'mcp_tool_call', 'league_evidence', 'completed'):
                    continue
                result = item.get('result')
                if not isinstance(result, dict) or item.get('error') or result.get('is_error') or result.get('isError'):
                    continue
                data = result.get('structured_content', result.get('structuredContent'))
                if not isinstance(data, dict):
                    continue
                tool = item.get('tool')
                views = (data.get('games') if tool == 'read_game_batch' else
                         [data] if tool in {'read_game', 'compact_game_history'} else [])
                for view in views if isinstance(views, list) else []:
                    game = view.get('game') if isinstance(view, dict) else None
                    if isinstance(game, dict) and isinstance(game.get('id'), str):
                        missing.discard(game['id'])
                if not missing:
                    break
    return missing


def _require_read_receipts(session, games):
    missing = _missing_read_receipts(session, games)
    if missing:
        raise ValueError(f'Judge has an unverified read for {len(missing)} assigned game(s)')


def _verify_review_reads(session, review):
    assigned = review['reviewed_games']
    supplemental = review.get('supplemental_games', [])
    missing = _missing_read_receipts(session, [*assigned, *supplemental])
    if unverified := set(assigned) & missing:
        raise ValueError(f'Judge has an unverified read for {len(unverified)} assigned game(s)')
    review.pop('unverified_supplemental_games', None)
    if missing:
        review['supplemental_games'] = [game for game in supplemental if game not in missing]
        review['unverified_supplemental_games'] = [game for game in supplemental if game in missing]


def _recover_reply(sessions, bot, number, sample, opponent):
    for _, session in sorted(sessions.items(), reverse=True):
        reply = session / 'reply.txt'
        if reply.is_file():
            try:
                review = parse_review(reply.read_text(), bot, number, sample, opponent=opponent)
                _verify_review_reads(session, review)
                return review
            except ValueError:
                continue
    return None


def judge_matchup(run, archive, bot, opponent, number, attempt, seed):
    directory = _matchup_directory(run, bot, opponent, number, attempt)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = directory / '.review.lock'
    lock.touch(mode=0o600, exist_ok=True)
    with lock.open('rb') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        sample = sample_judge_matches(archive, bot_id=bot, seed=seed, filters={'opponent_bot_id': opponent})
        assigned = directory / 'assignment.json'
        if assigned.is_file():
            if json.loads(assigned.read_text()) != sample:
                raise ValueError('The assignment is frozen. Use a new attempt to change the sample.')
        else:
            _write_json(assigned, sample)
        review_path = directory / 'review.json'
        if review_path.is_file():
            review = parse_review(review_path.read_text(), bot, number, sample, opponent=opponent)
            return _matchup_summary(review, 'reused')

        if sample['matches']:
            sessions = {int(entry.name.removeprefix('session-')): entry for entry in directory.glob('session-*')
                        if entry.is_dir() and entry.name.removeprefix('session-').isdigit()}
            review = _recover_reply(sessions, bot, number, sample, opponent)
            if review is None:
                packet = _sample_packet(archive, bot, sample, brief=True)
                next_session = directory / f'session-{max(sessions, default=0) + 1:02}'
                result = run_session(next_session, review_prompt(bot, number, packet, opponent=opponent),
                                     attachments={'evidence.json': compact_json(packet)},
                                     scope=SessionScope(run, bot, number, f'judge:{bot}:{opponent}', opponent_bot_id=opponent))
                review = parse_review(result.read_text(), bot, number, sample, opponent=opponent)
                _verify_review_reads(result.parent, review)
                status = 'complete'
            else:
                status = 'recovered'
        else:
            review = {'bot_id': bot, 'round': number, 'opponent_id': opponent, 'reviewed_matches': [], 'reviewed_games': [],
                      'findings': [], 'proposals': []}
            status = 'no_sample'
        review.update(status=status, sample_shortfall=sample['shortfall'], sample_eligible=sample['eligible'],
                      verified_game_reads=len(review['reviewed_games']))
        _write_json(review_path, review)
        return _matchup_summary(review, status)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--run', type=Path, required=True)
    parser.add_argument('--round', type=int, required=True)
    parser.add_argument('--seed', type=int, required=True)
    parser.add_argument('--workers', type=int, choices=range(1, 17), default=8)
    parser.add_argument('--attempt', type=int, default=1)
    parser.add_argument('--bot', action='append')
    parser.add_argument('--by-matchup', action='store_true')
    parser.add_argument('--opponent', action='append')
    args = parser.parse_args()
    if args.opponent and not args.by_matchup:
        parser.error('--opponent requires --by-matchup')
    archive = Tournament(args.run).read_round(args.round)
    roster = args.bot or list(archive['rulesets'])
    failures = False
    with ThreadPoolExecutor(max_workers=args.workers) as executor:
        if args.by_matchup:
            assigned = list(matchup_jobs(archive, roster, args.opponent))
            if not assigned:
                parser.error('No matchup matches the selected bots and opponents')
            jobs = {executor.submit(judge_matchup, args.run, archive, bot, opponent, args.round, args.attempt, args.seed):
                    {'bot': bot, 'opponent': opponent} for bot, opponent in assigned}
        else:
            jobs = {executor.submit(judge, args.run, bot, args.round, args.attempt, packet): {'bot': bot}
                    for bot, packet in packets(archive, roster, args.seed)}
        for job in as_completed(jobs):
            try:
                result = job.result()
                print(compact_json(result if args.by_matchup else {**jobs[job], 'findings': result}), flush=True)
            except (OSError, ValueError, RuntimeError, TimeoutExpired) as error:
                failures = True
                print(compact_json({**jobs[job], 'error': type(error).__name__}), flush=True)
    return 1 if failures else 0


if __name__ == '__main__':
    raise SystemExit(main())
