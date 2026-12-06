"""Prepare bounded judge dossiers and launch independent, clean reviewer sessions."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import fcntl
from hashlib import sha256
import json
from pathlib import Path
import re
from subprocess import TimeoutExpired

from .analytics import _at_seat, _decision, _hand_evidence
from .league_evidence import DEFAULT_JUDGE_PER_OUTCOME, sample_judge_matches
from .league_session_mcp import SessionScope
from .league_sessions import compact_json, run_session, write_private
from .league_signals import scan_action_signals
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
        item = {key: value for key in ('id', 'turn', 'step', 'decision', 'rule_id', 'guarded', 'preference')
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
    per_outcome = DEFAULT_JUDGE_PER_OUTCOME
    if packet is not None:
        sample = packet['sample']
        per_outcome = sample.get('per_outcome', DEFAULT_JUDGE_PER_OUTCOME)
        games = []
        for game in packet['games']:
            evidence = game['decisions']
            selected = evidence[:8] + evidence[max(8, len(evidence) - 6):]
            games.append({**{key: game[key] for key in ('game', 'hand', 'sideboard')},
                          'selected_decisions': [{key: value for key, value in entry.items() if key != 'state_changes'}
                                                 for entry in selected]})
        context = compact_json({'matches': sample['matches'], 'shortfall': sample['shortfall'], 'games': games,
                                'action_signals': packet.get('action_signals', {}),
                                'registered_deck': packet['registered_deck'], 'ruleset': packet['ruleset']})
    return f"""Eres juez intermedio de {bot} en round {round_number}. La muestra aleatoria tiene hasta {per_outcome} BO3 por resultado (victoria y derrota). Reporta shortfall. Las señales vienen de toda la ronda, incluidas victorias y derrotas. Detecta acciones claramente malas que gastaron recursos o dañaron al jugador, y acciones sin provecho. Reserva el handoff para defectos concretos, con otra opción legal en la información disponible en ese momento.

Usa read_game_batch para cubrir los juegos asignados con su game_id y una decisión de selected_decisions cuando esté disponible. Envía hasta seis referencias por lote y sigue next_cursor con los mismos argumentos hasta obtener todos los recibos. Para cada signal_id abre su testigo y prioriza las decisiones del episodio. Usa compact_game_history solo si falta cronología. Sigue el lanzamiento o la activación hasta el objetivo, pago, resolución y consecuencia. Distingue un pago letal de una transacción cancelada que restaura vida, y una animación inútil de una que agrega un tipo útil. Identifica la regla, el respaldo o el motor y usa read_frozen_ruleset para leer su intención. Cita una alternativa ofrecida y un control. Usa compare_lines solo cuando una alternativa ofrecida pueda confirmar una consecuencia material que la traza no resolvió. Omite jugadas defendibles e hipótesis sin evidencia.

Muestra, señales, lista propia y reglas vigentes
{context}

Devuelve JSON con schema_version:2, bot_id, round, reviewed_matches, reviewed_games y supplemental_games con los juegos adicionales que cites. En signal_reviews entrega signal_id, verdict (finding, valid_action o insufficient_evidence) y reason. En findings incluye match_id, game_id, decision_id, episode_decision_ids con los IDs consultados, severity (blunder o mistake), layer (ruleset, fallback, deck, dsl o engine), observed, alternative y reason. En proposals incluye opponent_id, change, test y priority. Termina con tool_feedback, listas de needed, blocked_question y workaround opcional. Explica qué herramienta, filtro o ensayo faltó para contestar una pregunta concreta. Devuelve [] si no hay carencias.
"""


def _pivotal_decisions(records, signaled_ids=()):
    def weight(record):
        observation = record.get('observation') or {}
        kind = record.get('decision')
        options = record.get('options') or []
        turn = record.get('turn')
        choices = {name for option in options if isinstance(name := label(option), (str, int, bool))}
        if record['id'] in signaled_ids:
            return 10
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
    games_wanted = [entry['id'] for match in sample['matches'] for entry in match['games']]
    selected = set(games_wanted)
    games = {}

    def retain_sample(row, game, seat, sideboard, records):
        if row['id'] in selected:
            picture = {'game': row, 'hand': _hand_evidence(_at_seat(game.get('hands'), seat)),
                       'sideboard': sideboard}
            games[row['id']] = picture, records

    signals = scan_action_signals(archive, bot_id=bot,
                                  opponent_bot_id=sample.get('filters', {}).get('opponent_bot_id'),
                                  limit=6, _visit=retain_sample)
    anchors_by_game = {}
    for signal in signals['signals']:
        witness = signal['witness']
        anchors_by_game.setdefault(witness['game_id'], set()).add(witness['decision_id'])
    dossiers = []
    for game_id in games_wanted:
        picture, records = games[game_id]
        if brief:
            candidates = list(_pivotal_decisions(records, anchors_by_game.get(game_id, ())))
            read = {'game_id': game_id, 'limit': 1}
            if candidates:
                read['decision_id'] = candidates[0]['id']
            picture.update(candidates=candidates, read_game=read)
        else:
            picture['decisions'] = decision_evidence(_decision(item) for item in records)
        dossiers.append(picture)
    return {'sample': sample, 'action_signals': signals, 'games': dossiers,
            'registered_deck': archive['settings']['decks'][bot], 'ruleset': archive['rulesets'][bot]}


def packets(archive, roster, seed, *, per_outcome=DEFAULT_JUDGE_PER_OUTCOME):
    for bot in roster:
        sample = sample_judge_matches(archive, bot_id=bot, seed=seed, per_outcome=per_outcome)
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


def matchup_packet(archive, bot, opponent, seed, *, per_outcome=DEFAULT_JUDGE_PER_OUTCOME):
    sample = sample_judge_matches(archive, bot_id=bot, seed=seed, filters={'opponent_bot_id': opponent},
                                  per_outcome=per_outcome)
    return _sample_packet(archive, bot, sample, brief=True)


def _matchup_prompt(bot, number, opponent, packet):
    sample = packet['sample']
    per_outcome = sample.get('per_outcome', DEFAULT_JUDGE_PER_OUTCOME)
    source = packet['ruleset']
    active = {item['rule_id'] for game in packet['games'] for item in game['candidates'] if item.get('rule_id')}
    rules = source.get('rules', [])
    policy = {'id': source.get('id'), 'version': source.get('version'), 'total_rules': len(rules),
              'rules_for_dossier_candidates': [rule for rule in rules if rule.get('id') in active]}
    context = compact_json({'matches': sample['matches'], 'eligible': sample['eligible'], 'shortfall': sample['shortfall'],
                            'games': packet['games'], 'action_signals': packet.get('action_signals', {}),
                            'registered_deck': packet['registered_deck'], 'ruleset': policy})
    return f"""Eres juez intermedio de {bot} contra {opponent} en la ronda {number}, desde el asiento de {bot}. Identifica acciones claramente malas que no aportaron un beneficio útil, consumieron un recurso sin necesidad o perjudicaron al propio jugador. El handoff es obligatorio para reparar esos defectos. Excluye jugadas estratégicas defendibles aunque prefieras otra línea. Una victoria no justifica desperdiciar recursos. Una derrota no prueba que una jugada previa fuera mala.

Tienes una muestra aleatoria de hasta {per_outcome} BO3 por resultado (victoria y derrota) y señales de todo el cruce. Reporta los faltantes. Para obtener los recibos de la muestra, toma el game_id y el decision_id disponible de cada read_game del dossier. Envíalos a read_game_batch en games, sin copiar limit dentro de cada referencia. Usa hasta seis referencias por lote, con limit:6, decision_limit:1 y option_limit:4. Si vuelve next_cursor, repite el lote con los mismos argumentos y ese cursor hasta cubrirlo. Abre el testigo de cada señal y prioriza sus anclas de acción y efecto. Contrasta el control cuando exista. Recurre a compact_game_history para una ventana concreta si falta cronología. Usa action_signals, decision_matchup_stats, find_rule_activations o sample_decision_evidence para encontrar casos adicionales cuando los necesites. Dale a cada signal_id un verdict finding, valid_action o insufficient_evidence y explica por qué.

Sigue la cadena desde el lanzamiento o la activación hasta el modo, objetivo, coste, resolución y efecto relevante. Distingue gastar maná para animar una tierra que se queda girada de elegir mal la fuente si había otra disponible. Una tierra girada puede aportar un tipo, disparo o efecto ajeno al combate. Distingue una muerte al pagar de un intento cancelado que restaura las vidas. Contrasta el coste completo y conserva las fuentes de colores que falten. Si la acción fue una anulación, un sacrificio, pasar prioridad o un objetivo vacío, confirma que el recurso se perdió y que había una alternativa legal en ese prompt. Diagnostica regla, respaldo o motor. Usa read_frozen_ruleset con rule_id para leer la regla. Usa compare_lines solo si ya tienes evidencia de desperdicio o perjuicio claro y probar una alternativa ofrecida puede confirmar una consecuencia material que la traza deja abierta. Omite las hipótesis y elecciones discutibles.

Dossier del enfrentamiento
{context}

Devuelve solo JSON con schema_version:2, bot_id, round, opponent_id exactamente {opponent!r}, reviewed_matches con todos los BO3 asignados y reviewed_games con todos los juegos asignados. En supplemental_games declara todo juego adicional que cites. En signal_reviews entrega signal_id, verdict y reason para cada señal del dossier. En findings incluye match_id, game_id, decision_id, episode_decision_ids con las decisiones relevantes que leíste, severity (blunder o mistake), layer (ruleset, fallback, deck, dsl o engine), observed, alternative y reason. Cita el origen de la jugada, el efecto observado y la alternativa ofrecida con la información que tenía el bot. Puedes incluir alternative_choice con el selector DSL y alternative_decision_id con el prompt donde se ofreció si es distinto del ancla. En proposals incluye opponent_id igual a {opponent!r}, change, test y priority. La prueba debe incluir qué resultado cambiaría y un control donde conviene conservar la acción. Después del handoff agrega tool_feedback como lista con needed, blocked_question y workaround opcional. Describe qué herramienta, consulta, filtro o experimento te habría permitido resolver una duda específica. Devuelve [] si no encontraste ninguna carencia.
"""


def parse_review(text, bot, number, sample, *, opponent=None, signals=None, require_lifecycle=False):
    output = text.strip()
    block = re.fullmatch(r'```(?:json)?\s*([\s\S]+?)\s*```', output)
    review = json.loads(block[1] if block else output)
    matches = {entry['match_id'] for entry in sample['matches']}
    if (not isinstance(review, dict) or (review.get('bot_id'), review.get('round')) != (bot, number)
            or not _covers(review.get('reviewed_matches'), matches)):
        raise ValueError('Judge did not account for the assigned bot and complete sample')
    modern = review.get('schema_version') == 2
    if require_lifecycle and not modern:
        raise ValueError('Judge must supply the action lifecycle handoff schema')
    if opponent is None and not modern:
        return review
    games = {game['id']: match['match_id'] for match in sample['matches'] for game in match['games']}
    read, extra = review.get('reviewed_games'), review.get('supplemental_games', [])
    if ((opponent is not None and review.get('opponent_id') != opponent)
            or not _unique_ids(read) or not _unique_ids(extra)
            or not games.keys() <= set(read) or games.keys() & set(extra)):
        raise ValueError('Judge did not account for the assigned opponent and complete sample')
    review['reviewed_games'] = [game_id for game_id in read if game_id in games]
    supplemental = list(dict.fromkeys([*(game_id for game_id in read if game_id not in games), *extra]))
    if supplemental:
        review['supplemental_games'] = supplemental
    findings, proposals = review.get('findings'), review.get('proposals', [])
    if (not isinstance(findings, list) or any(not _review_scope(item, games, supplemental, modern) for item in findings)
            or not isinstance(proposals, list) or any(not isinstance(item, dict) or (
                opponent is not None and item.get('opponent_id') != opponent) for item in proposals)):
        raise ValueError('Judge cited a finding or proposal outside the assigned matchup')
    if modern:
        review['proposals'] = proposals
        _validate_action_review(review, signals)
    return review


def _review_scope(item, games, supplemental, modern):
    if not isinstance(item, dict) or not isinstance(game := item.get('game_id'), str):
        return False
    if game in games:
        return item.get('match_id') == games[game]
    return modern and game in supplemental


def _has_text(value):
    return isinstance(value, str) and bool(value.strip())


def _validate_action_review(review, signals):
    anchors = set()
    for finding in review['findings']:
        anchor = finding.get('game_id'), finding.get('decision_id')
        decisions = finding.get('episode_decision_ids')
        if (finding.get('severity') not in ('blunder', 'mistake')
                or finding.get('layer') not in ('ruleset', 'fallback', 'deck', 'dsl', 'engine')
                or not all(_has_text(finding.get(field)) for field in ('match_id', 'observed', 'alternative', 'reason'))
                or type(anchor[1]) is not int or not isinstance(decisions, list) or not decisions
                or any(type(identifier) is not int or identifier < 1 for identifier in decisions)
                or len(decisions) != len(set(decisions)) or anchor[1] not in decisions):
            raise ValueError('Judge findings must identify confirmed harmful actions and their episode')
        if 'alternative_choice' in finding and (
                not isinstance(finding['alternative_choice'], dict)
                or not _has_text(finding['alternative_choice'].get('type'))
                or finding.get('alternative_decision_id', anchor[1]) not in decisions):
            raise ValueError('Judge alternatives must point to a decision in the episode')
        if anchor in anchors:
            raise ValueError('Judge must group findings at the same decision')
        anchors.add(anchor)
        identity = [review['round'], review['bot_id'], review.get('opponent_id'), *anchor]
        digest = sha256(compact_json(identity).encode()).hexdigest()[:20]
        finding['finding_id'] = f'finding-{digest}'

    feedback = review.get('tool_feedback')
    if not isinstance(feedback, list) or any(
            not isinstance(entry, dict) or not all(_has_text(entry.get(field)) for field in ('needed', 'blocked_question'))
            or ('workaround' in entry and not _has_text(entry['workaround'])) for entry in feedback):
        raise ValueError('Judge must return structured feedback about missing tools')

    if any(not all(_has_text(entry.get(field)) for field in ('change', 'test'))
           or type(entry.get('priority')) not in (str, int) for entry in review['proposals']):
        raise ValueError('Judge proposals must specify a change and a test')

    signal_reviews = review.get('signal_reviews')
    if not isinstance(signal_reviews, list) or any(not isinstance(entry, dict)
            or not _has_text(entry.get('signal_id')) or not _has_text(entry.get('reason'))
            or entry.get('verdict') not in ('finding', 'valid_action', 'insufficient_evidence')
            for entry in signal_reviews):
        raise ValueError('Judge must account for assigned signals')
    reviewed_signals = {entry['signal_id']: entry['verdict'] for entry in signal_reviews}
    if len(reviewed_signals) != len(signal_reviews):
        raise ValueError('Judge must report one verdict per assigned signal')
    if signals is None:
        return
    witnesses = {signal['signal_id']: signal['witness'] for signal in signals}
    if set(reviewed_signals) != set(witnesses):
        raise ValueError('Judge must account for assigned signals')
    for signal_id, verdict in reviewed_signals.items():
        witness = witnesses[signal_id]
        if verdict == 'finding' and not any(
                finding['game_id'] == witness['game_id']
                and set(witness['episode_decision_ids']) <= set(finding['episode_decision_ids'])
                for finding in review['findings']):
            raise ValueError('Judge confirmed a signal without a finding in that episode')
    review['signal_witnesses'] = [
        {key: witness[key] for key in ('game_id', 'match_id', 'decision_id')} for witness in witnesses.values()]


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
    review = parse_review(result.read_text(), bot, number, packet['sample'], require_lifecycle=True,
                          signals=packet['action_signals']['signals'])
    _verify_review_reads(result.parent, review)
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


def _read_receipt_index(session):
    observed = {}
    receipts = session / 'native.jsonl'
    if not receipts.is_file():
        return observed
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
                     [data] if tool in {'read_game', 'compact_game_history', 'read_action_episode'} else [])
            for view in views if isinstance(views, list) else []:
                game = view.get('game') if isinstance(view, dict) else None
                if not isinstance(game, dict) or not isinstance(game.get('id'), str):
                    continue
                match_id = game.get('match_id')
                decisions = view.get('decisions')
                anchors = observed.setdefault(game['id'], set())
                anchors.add((match_id, None))
                if isinstance(decisions, list):
                    anchors.update((match_id, record['id']) for record in decisions
                                   if isinstance(record, dict) and type(record.get('id')) is int)
    return observed


def _missing_read_receipts(session, games):
    return set(games) - _read_receipt_index(session).keys()


def _require_read_receipts(session, games):
    missing = _missing_read_receipts(session, games)
    if missing:
        raise ValueError(f'Judge has an unverified read for {len(missing)} assigned game(s)')


def _verify_review_reads(session, review):
    assigned = review['reviewed_games']
    supplemental = review.get('supplemental_games', [])
    observed = _read_receipt_index(session)
    missing = set([*assigned, *supplemental]) - observed.keys()
    if unverified := set(assigned) & missing:
        raise ValueError(f'Judge has an unverified read for {len(unverified)} assigned game(s)')
    review.pop('unverified_supplemental_games', None)
    if missing:
        review['supplemental_games'] = [game for game in supplemental if game not in missing]
        review['unverified_supplemental_games'] = [game for game in supplemental if game in missing]

    if review.get('schema_version') == 2:
        for finding in review['findings']:
            anchors = observed.get(finding['game_id'], set())
            if any((finding['match_id'], identifier) not in anchors for identifier in finding['episode_decision_ids']):
                raise ValueError('Judge has an unverified episode in its findings')
        for witness in review.get('signal_witnesses', []):
            if (witness['match_id'], witness['decision_id']) not in observed.get(witness['game_id'], set()):
                raise ValueError('Judge has an unverified episode for an assigned signal')


def _recover_reply(sessions, bot, number, sample, opponent, signals):
    for _, session in sorted(sessions.items(), reverse=True):
        reply = session / 'reply.txt'
        if reply.is_file():
            try:
                review = parse_review(reply.read_text(), bot, number, sample, opponent=opponent, signals=signals,
                                      require_lifecycle=True)
                _verify_review_reads(session, review)
                return review
            except ValueError:
                continue
    return None


def judge_matchup(run, archive, bot, opponent, number, attempt, seed, *, per_outcome=DEFAULT_JUDGE_PER_OUTCOME):
    directory = _matchup_directory(run, bot, opponent, number, attempt)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = directory / '.review.lock'
    lock.touch(mode=0o600, exist_ok=True)
    with lock.open('rb') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        sample = sample_judge_matches(archive, bot_id=bot, seed=seed, filters={'opponent_bot_id': opponent},
                                      per_outcome=per_outcome)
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

        packet = _sample_packet(archive, bot, sample, brief=True)
        signals = packet['action_signals']['signals']
        if sample['matches'] or signals:
            sessions = {int(entry.name.removeprefix('session-')): entry for entry in directory.glob('session-*')
                        if entry.is_dir() and entry.name.removeprefix('session-').isdigit()}
            review = _recover_reply(sessions, bot, number, sample, opponent, signals)
            if review is None:
                next_session = directory / f'session-{max(sessions, default=0) + 1:02}'
                result = run_session(next_session, review_prompt(bot, number, packet, opponent=opponent),
                                     attachments={'evidence.json': compact_json(packet)},
                                     scope=SessionScope(run, bot, number, f'judge:{bot}:{opponent}', opponent_bot_id=opponent))
                review = parse_review(result.read_text(), bot, number, sample, opponent=opponent, signals=signals,
                                      require_lifecycle=True)
                _verify_review_reads(result.parent, review)
                status = 'complete'
            else:
                status = 'recovered'
        else:
            review = {'schema_version': 2, 'bot_id': bot, 'round': number, 'opponent_id': opponent,
                      'reviewed_matches': [], 'reviewed_games': [], 'findings': [], 'proposals': [],
                      'signal_reviews': [], 'signal_witnesses': [], 'tool_feedback': []}
            status = 'no_sample'
        review.update(status=status, sample_shortfall=sample['shortfall'], sample_eligible=sample['eligible'],
                      verified_game_reads=len(review['reviewed_games']))
        _write_json(review_path, review)
        return _matchup_summary(review, status)


def collect_tool_feedback(run, round_number=None):
    """Collect judge tooling needs from completed reports after the handoff."""
    root = run / 'judges'
    rounds = [root / f'r{round_number}'] if round_number is not None else [
        path for path in root.glob('r*') if path.name.removeprefix('r').isdigit()]
    grouped = {}
    report_count = 0
    for directory in sorted(rounds, key=lambda path: int(path.name.removeprefix('r'))):
        number = int(directory.name.removeprefix('r'))
        reports = {}
        paths = [*directory.glob('*/matchups/*/attempt-*/review.json'),
                 *directory.glob('*/attempt-*/review.json')]
        for path in paths:
            attempt = path.parent.name.removeprefix('attempt-')
            if not attempt.isdigit():
                continue
            report = json.loads(path.read_text())
            if (report.get('schema_version'), report.get('status', 'complete')) not in ((2, 'complete'), (2, 'recovered')):
                continue
            bot, opponent = report['bot_id'], report.get('opponent_id')
            scope = bot, opponent or ''
            if scope not in reports or int(attempt) > reports[scope][0]:
                reports[scope] = int(attempt), report
        for (bot, opponent), (_, report) in sorted(reports.items()):
            report_count += 1
            for entry in report['tool_feedback']:
                key = entry['needed'].casefold().strip(), entry['blocked_question'].casefold().strip()
                item = grouped.setdefault(key, {**entry, 'reports': []})
                source = {'round': number, 'bot_id': bot, 'opponent_bot_id': opponent or None}
                if source not in item['reports']:
                    item['reports'].append(source)
    items = sorted(grouped.values(), key=lambda item: (-len(item['reports']), item['needed'], item['blocked_question']))
    return {'round': round_number, 'reports_with_tool_feedback_field': report_count, 'tool_feedback': items}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--run', type=Path, required=True)
    parser.add_argument('--round', type=int)
    parser.add_argument('--seed', type=int)
    parser.add_argument('--per-outcome', type=int, default=DEFAULT_JUDGE_PER_OUTCOME,
                        help='Maximum number of completed winning and losing BO3 sampled per outcome.')
    parser.add_argument('--collect-tools', action='store_true')
    parser.add_argument('--workers', type=int, choices=range(1, 17), default=8)
    parser.add_argument('--attempt', type=int, default=1)
    parser.add_argument('--bot', action='append')
    parser.add_argument('--by-matchup', action='store_true')
    parser.add_argument('--opponent', action='append')
    args = parser.parse_args()
    if args.collect_tools:
        print(compact_json(collect_tool_feedback(args.run, args.round)))
        return 0
    if args.round is None or args.seed is None:
        parser.error('review requires --round and --seed')
    if args.per_outcome < 1:
        parser.error('--per-outcome must be a positive integer')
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
            jobs = {executor.submit(judge_matchup, args.run, archive, bot, opponent, args.round, args.attempt, args.seed,
                                    per_outcome=args.per_outcome):
                    {'bot': bot, 'opponent': opponent} for bot, opponent in assigned}
        else:
            jobs = {executor.submit(judge, args.run, bot, args.round, args.attempt, packet): {'bot': bot}
                    for bot, packet in packets(archive, roster, args.seed, per_outcome=args.per_outcome)}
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
