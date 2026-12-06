"""Fresh Codex CLI sessions with private prompts, evidence and native event receipts."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from .league_repairs import collect_confirmed_findings, validate_repairs
from .league_session_mcp import SessionScope


DSL = """
Ruleset: {id, archetype, version, rules:[{id,title,explanation,decision,priority,when,then}],profiles:[],sideboard:[]}
Decision: mulligan,bottom,priority,target,cards,ability,attackers,blockers,block_target,mode,yes_no,mana,amount,choice,trigger,multi_amount.
When: all/any list of conditions, not condition, step (PRECOMBAT_MAIN,POSTCOMBAT_MAIN,BEGIN_COMBAT,DECLARE_ATTACKERS,DECLARE_BLOCKERS,END_TURN), your_turn/on_play/revolt/mana_cost_generic_only/stack_empty boolean, hand_has/source_card/opponent_is_archetype string, lands_in_hand_at_least/at_most (full names), mulligans_at_least/at_most (full names), own_life_at_most, opponent_life_at_most, opponent_hand_count_at_most, stack_top:CardFilter, battlefield_count/graveyard_count:{filter:CardFilter,at_least,at_most}, opponent_has_played/opponent_has_revealed:CardFilter, has_option:Selector.
CardFilter: card,type,controller(self/opponent),kind,tapped,mana_value_at_least,mana_value_at_most,mana_value_parity(even/odd),power_at_least,power_at_most,toughness_at_least,toughness_at_most,keywords_all,produces_all. Selector: type,card,player,zone(hand/battlefield/graveyard/outside),controller,index,value,battlefield:CardFilter. Then: {type:choose|prefer|exclude|pass|keep|mulligan|done|decline|defer,card,player,zone,controller,value,index,battlefield,pick:first|last}; omit unused keys. For `yes_no`, use Boolean `value:true` or `value:false`, or `type:decline` for no. Always choose a legal option; unavailable choices defer. `exclude` removes the matching options for the base policy too; `pass` commits immediately. Use positive suggestions except when you can prove the entire allowed scope of a veto is harmful. Card selectors for land/spell at priority use a real card name with zone hand; do not invent a then.type or broad choose-first rule.
Profiles: {archetype,when:{opponent_has_played:{card:"…"}}} may combine independent public evidence via all/any. Conflict means unknown. Match archetype strings precisely to opponent IDs, not labels. Sideboard: {id,title,explanation,when:{opponent_is_archetype:"ID"},in:{"Name":n},out:{"Name":n}}. Names and counts must exist in the correct registered zone. Keep size equal. Use a single applicable plan against an opponent, applied at most once. From G2 IDs are declared. A missing optional plan leaves the baseline.
"""

TACTICAL_GUIDANCE = """Estudia tu rol en cada cruce. Evalúa G1 y post-sideboard por separado, y cuando tengas evidencia distingue salir de robar. Empieza por el cruce más débil o por la primera ventana que se pierde con frecuencia. En G1 responde a una amenaza visible aunque el perfil rival siga desconocido. Usa la inferencia del arquetipo para preferencias adicionales y para planes específicos.
Define un plan base contra aggro o control cuando varios cruces pidan la misma respuesta. Para un grupo conocido usa when.any de opponent_is_archetype con los IDs registrados que comparten el plan. Conserva reglas basadas en mesa, pila y recursos cuando el arquetipo siga desconocido. Usa una excepción con prioridad mayor y condiciones concretas si un arquetipo exige otra respuesta. Si la opción de esa excepción falta, deja que la regla general pueda actuar. Comprueba el grupo, la excepción y un rival ajeno al grupo. Conserva un plan de sideboard por rival con sus intercambios completos.
Sigue la acción desde la prioridad, los modos, X, objetivos y pagos hasta comprobar si el hechizo resolvió. Revisa primero las decisiones frecuentes que toma el respaldo. Distingue un recurso ausente de una opción ofrecida y rechazada. En un hechizo con X, un coste pagable y un objetivo válido son dos comprobaciones distintas. Compara el objetivo elegido con el más peligroso entre los legales. Usa una señal de mesa para proponer una preferencia, una excepción verificable y un caso cercano donde esperar siga siendo correcto. Prueba la misma situación en ambos turnos si la regla depende de fase o prioridad.
Cuando presionas, contrasta quitar un bloqueador con sumar daño al jugador y reconoce el letal antes de desviar ataques a un planeswalker. Si dependes de un combo, identifica la primera ventana para protegerlo o rearmarlo. Cuando alternas presión e interacción, escribe qué estado de la mesa, recursos o evidencia pública te hace cambiar de rol.
Cuando tu rol sea control, planifica los turnos 1 a 4. Define qué manos tienen fuentes enderezadas y los colores para la primera respuesta en play y draw. Antes de girar el maná para robar, desarrollar o poner una restricción, comprueba qué amenaza deja activa y qué interacción pierdes. Describe cuándo necesitas el removal puntual, cuándo puedes esperar un barrido y qué sobrevive al barrido, incluidas las tierras que se animan. Planifica el primer turno de estabilización, el maná abierto que necesitas contra la siguiente amenaza y cómo vas a cerrar el juego. En post-sideboard revisa las amenazas nuevas y prioriza las respuestas que cubran su ventana de entrada o combate.
Ensaya primero la regla, el plan de sideboard y el cambio de cartas de forma separada cuando sea posible. Para una corrección concreta pide al coordinador bifurcar la decisión original. Usa juegos nuevos contra el mismo rival congelado para medir BO3. Si tocas la lista general, comprueba también el cruce que puede perder una función importante. Conserva el hallazgo aunque la propuesta no gane el ensayo."""


def compact_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def author_prompt(bot, roster, deck, round_number, *, prior=None, feedback=None, coaching=None, cost_decisions=False,
                  cost_reductions=False, mana_affordability=False, priority_actions=False, ordered_choices=False,
                  battlefield_power=False, card_groups=False, findings=()):
    opponents = [entry for entry in roster if entry != bot]
    companion = deck.get('companion')
    companion_plan = (f'Compañero declarado: {companion}. Queda en el sideboard y se presenta como acción especial '
                      'en priority con zone outside, pagando tres como conjuro. Protege la ventana de maná según '
                      'presión y matchup. Conserva en el sideboard la copia de compañero y el mínimo de 80 cartas.'
                      if companion else '')
    handoff = ('Devuelve SOLO el JSON de ruleset.' if round_number == 1 else
               'Devuelve SOLO un objeto JSON con ruleset_changes, deck_candidate, rationale y test_opponents. '
               'ruleset_changes usa upsert_rules para reglas completas nuevas o reemplazadas por ID y remove_rules '
               'para IDs que realmente eliminas. Puedes agregar profiles o sideboard como listas completas si '
               'cambian. Omite campos sin cambios. El coordinador conserva las demás reglas, su orden e identidad. '
               'deck_candidate es null si no propones cambios, o {main,sideboard} completos con conteos. '
               'Diseña un ensayo de mazo con uno o dos intercambios concretos en main o sideboard cuando una revisión '
               'identifique una alternativa Pioneer con un rol claro. Conserva el núcleo del arquetipo. '
               'Puedes ensayar un cambio acotado en la base de maná si se apoya en una hipótesis de consistencia. '
               'Si dejas deck_candidate en null, explica qué hipótesis revisaste. El coordinador ensaya por separado reglas '
               'y cambios de lista. test_opponents es una lista de uno o dos IDs rivales donde probar primero. '
               'Propón determinantes observables para separar la ejecución defectuosa de una carta débil. '
               'Indica en rationale las decisiones y números del feedback que justifican cada hipótesis.')
    evidence_tools = (f'Usa el MCP league_evidence limitado a tu bot en la ronda {round_number - 1} cerrada. '
                      'Filtra decision_matchup_stats por rival y toma el decision_row_id de una decisión con muestra suficiente. '
                      'Con sample_decision_evidence elige uno a tres juegos o BO3 por resultado y compara una derrota con '
                      'una victoria donde exista la misma decisión. Usa unit:"game" para una hipótesis sobre el juego o '
                      'unit:"match" para una hipótesis de BO3. Revisa las anclas juntas con read_game_batch o abre una sola '
                      'con read_game. Usa compact_game_history para reconstruir la secuencia y read_frozen_ruleset con rule_id '
                      'para leer la regla exacta. Si un cruce cae después del sideboard, inspecciona las primeras ventanas '
                      'de prioridad que lo explican y sigue la secuencia hasta cantidad, objetivo, pago y estado siguiente. '
                      'Comprueba cada opción ofrecida, si actuó una regla o el respaldo, y un control cercano donde '
                      'conservar la línea original sea razonable. Pide al coordinador bifurcar la decisión con el binario '
                      'y azar originales si eso puede confirmar la causa. Para medir eficacia BO3, pide un ensayo pareado '
                      'del cambio contra el mismo rival, motor, lista y play/draw, con semillas de práctica independientes. '
                      'Distingue victorias de juegos y de BO3. Describe como preliminar una muestra pequeña o un intervalo '
                      'que admita cero. '
                      'Para evaluar la base de maná usa query_matches con el turno y coste que definen la ventana de ese cruce. '
                      'Por ejemplo, turn:3 y mana_cost:"{1}{W}{W}" si intentas cubrir Temporary Lockdown. Agrupa por '
                      'rival, play/draw o número de tierras y revisa la cobertura antes de interpretar las tasas. '
                      'Separa robar pocas tierras, entrar girado y no tener los colores a tiempo. Si hay una '
                      'alternativa, usa run_manabase_trial con el mismo seed, las mismas reglas y un intercambio '
                      'concreto. Incluye el matchup que motiva el cambio. Considera la consistencia, la función '
                      'de cada tierra y el resultado BO3 por separado. Una muestra chica sirve para priorizar.'
                      if prior is not None else 'El MCP league_evidence de apertura solo registra y consulta feedback propio.')
    feedback_example = {
        'category': 'ruleset',
        'title': 'La elección de X deja a March sin objetivo',
        'expected': 'Elegir el X pagable que permite exiliar la criatura rival.',
        'observed': 'El respaldo eligió X=0. X=2 estaba ofrecido y permitía exiliar la criatura.',
        'evidence': {'game_id': f'r{round_number - 1}-c1-m1-g1', 'decision_id': 42},
    } if prior is not None else {
        'category': 'dsl', 'title': 'Falta condición para distinguir dos líneas',
        'expected': 'La regla puede distinguir si una criatura está atacando.',
        'observed': 'Pendiente de verificar si el filtro existe para esta revisión.',
    }
    feedback_tools = (
        'Consulta list_tournament_feedback al retomar una investigación y usa su next_cursor si hay más páginas. '
        'Registra una fricción reproducible o una hipótesis pendiente con report_tournament_feedback al encontrarla, '
        'aunque no entre en tu propuesta final. Identifica motor, DSL, ruleset, MCP o replay y distingue lo observado '
        'de lo que falta confirmar. Ancla al game_id y decision_id que leíste. Para un problema de MCP, envía tool_name '
        'y call_id juntos si tienes ambos. Da el resultado y las limitaciones de un ensayo sin pegar logs privados. Conserva el feedback_id y '
        'úsalo en rationale si sustenta un cambio. El MCP actualiza FEEDBACK.md. No edites el archivo a mano. '
        'Ejemplo para report_tournament_feedback. Adapta la categoría, el hallazgo y la evidencia real. '
        + compact_json(feedback_example)
    )
    costs_dsl = """
Decisiones con costes: CardFilter también admite token:boolean, ward:boolean y ward_cost:{kind,amount?,mana?}. Selector y Then también admiten additional_cost y choice_cost con esa forma. `when.choice_context` admite `reason` (ward, spell_cost, effect), `stage` (offer, select_cards, select_alternative), `source_controller` (self, opponent), `affected_card` (hechizo o fuente que Ward contrarrestaría) y `cost`. `when.source_card` identifica la carta que originó la decisión. Costes: discard, sacrifice, pay_life, collect_evidence y mana. Consulta cartas en mesa y opciones legales para distinguir un pago que agrava la posición de uno que conviene.
Antes del removal, comprueba si solo quedan objetivos con Ward. Considera un edicto que no hace objetivo a la criatura o esperar otra ventana, con excepción explícita para la amenaza urgente. Frente al disparo de Ward, decide si pagar con riesgo inmediato, carta que se pierde si declinas y cartas realmente prescindibles en mano. Un descarte puede ser útil si habilita tu propio plan de cementerio. Si vas a pagar, escribe la regla de selección también. Ante Sheoldred's Edict o Momentum Breaker, conserva la pieza que habilita tu plan, y prioriza como sacrificio una ficha o recurso reemplazable cuando sea una opción legal. Ten en cuenta el tipo que exige el efecto, daño disponible, bloqueo, valor futuro y redundancia. No supongas que un coste ofrecido después de lanzar el hechizo aún se puede evitar pasando prioridad.
Para elegir una carta propia de la mano, Selector y Then también admiten card_type (por ejemplo Land), legendary, same_name_on_battlefield_at_least/at_most y same_name_on_battlefield_targeted_by_opponent. El conteo compara el nombre exacto de la carta ofrecida con los permanentes que controlas. La señal de objetivo mira objetos públicos actualmente apuntados; para anticipar una amenaza que todavía no está en la pila usa la mesa pública, maná, cartas vistas y contexto de matchup. Escribe una excepción que conserve el respaldo legendario cuando la primera copia esté amenazada. Una copia no legendaria puede agregar maná, y una tierra legendaria con Channel todavía puede tener valor. Evita una regla universal que descarte por nombre repetido.
Las rondas archivadas con un motor anterior pueden tener las decisiones y sus opciones sin este metadato. El motor candidato se usa para los ensayos nuevos.
""" if cost_decisions else ''
    if cost_reductions:
        costs_dsl += """
Reducciones opcionales: `when.choice_context` acepta `stage:"select_amount"`, `offered_card:"Card"` y `cost:{kind:"exile"}`. Una opción de cantidad modela su ahorro y el exceso. En `then.choice_cost` usa `{kind:"exile",reduction:{redundant_cards_at_most:0,generic_saved_at_least:1}}` para elegir una cantidad con ahorro y sin excedentes. También están disponibles `announced_x`, `generic_before_at_least`, `generic_before_at_most`, `max_useful_exiles_at_least` y `generic_saved_at_most` dentro de `reduction`. La opción 0 permite conservar cartas y pagar maná. Escribe por separado la regla que decide cuánto exiliar y la regla que elige cada carta.
"""
    if mana_affordability:
        costs_dsl += """
Al anunciar X, `when.announcing_x:true` identifica el prompt. Los selectores de opciones admiten `mana_affordable` y `mana_affordable_without_reduction`. Prueba cantidades pagables y decide cuántas cartas vale la pena gastar con la regla posterior. Cuando un cálculo es incierto, el motor omite la señal. Para el estímulo, consulta `when.has_option:{type:"yes",mana_affordable:false}` y declina si pagar es inviable.
Strategic Betrayal usa `when.source_card:"Strategic Betrayal"` y `when.choice_context:{reason:"effect",stage:"select_cards",source_controller:"opponent",cost:{kind:"exile",amount:1}}` para la criatura propia que exilias. El cementerio se exilia automáticamente. Prioriza entre las criaturas ofrecidas según su valor en mesa, incluyendo fichas que puedas reemplazar.
"""
    if priority_actions:
        costs_dsl += """
En prioridad, `when.has_option` y `then` admiten `action_kind`: `play_land`, `channel`, `cast_spell` o `activate_ability`. Si una carta utility puede jugarse como tierra o con Canalizar, añade el mismo action_kind a la condición y a lo que eliges. Usa las opciones concretas del motor en cada ventana.
"""
    if ordered_choices:
        costs_dsl += """
Para selecciones sucesivas consulta `observation.selection`. En el enderezado de Teferi, `when.selection:{kind:"untap_permanents",selected_count_at_least:1,selected_count_at_most:1}` distingue la segunda selección. Prioriza una tierra propia con el color necesario o `then:{type:"decline"}` si conviene terminar. Las opciones del motor distinguen permanentes aunque compartan nombre.
Al nombrar una carta, por ejemplo con Petrified Hamlet, usa `when.has_option:{type:"text",value:"Mutavault"}` y `then:{type:"choose",value:"Mutavault"}`. Usa una señal pública que justifique ese nombre. Durante Ward con maná genérico, una opción sí con `mana_affordable:false` acredita que el pago es inviable.
Usa `attacking:true` junto con `defender:{type:"player",player:"self"}` en un CardFilter para identificar criaturas que están atacándote. Considera el stack antes de gastar el removal. Si ya hay un hechizo apuntando al atacante, puede convenir esperar su resolución.
"""
    if battlefield_power:
        costs_dsl += """
`when.battlefield_power` suma la fuerza efectiva no negativa de los permanentes visibles que coincidan con `filter`. Usa límites `at_least`, `at_most` o `at_least_life_of:"self"` para compararla con vidas. Ejemplo: `{filter:{type:"Creature",controller:"opponent",attacking:true,defender:{type:"player",player:"self"}},at_least_life_of:"self"}`. Evalúa aparte bloqueadores, evasión y lo que ya apunta al atacante. Usa `stack_empty:true` si la regla debe actuar solo con la pila vacía.
"""
    if card_groups:
        costs_dsl += """
Agrupa cartas funcionalmente equivalentes con card_groups, un mapa nombre → lista ordenada de nombres. Usa card_group en selectores de opciones, objetivos y filtros públicos de mesa; pick:"group_order" desempata por orden dentro del grupo. En then.rank usa una lista ordenada de {when, option}: la primera condición con candidato elegible tiene precedencia. Puedes elegir una fastland que entra enderezada y habilita la jugada, una shockland cuando necesitas su color ahora y una tierra que no cuesta vidas cuando basta para pagar. Da prioridad a conservar una línea de pago completa.
En control, decide qué compromiso público estás esperando y cuál es la última ventana segura. Prueba tres controles: rival compromete ataque o animación, amenaza urgente que exige actuar y compromiso que nunca llega. Prioriza el acelerador antes del uso de su maná. Espera la resolución de una animación para apuntar a la criatura. Compara el maná abierto rival y sus objetivos con el riesgo de esperar. Conserva fuentes de interacción hasta la ventana elegida.
"""
    if findings:
        handoff += (' Incluye finding_repairs con exactamente una entrada por hallazgo confirmado: '
                    '{finding_id,decision_id,expected}. Usa un decision_id accionable del episodio y un '
                    'selector inequívoco de la alternativa que la candidata deberá elegir en ese mismo estado. '
                    'Repara cada caso obligatorio; conserva las mejoras estratégicas opcionales aparte. '
                    'Pon los cambios mínimos de corrección en repair_ruleset_changes con el mismo formato que ruleset_changes. '
                    'Usa ruleset_changes para cambios opcionales que se aplican encima de la reparación. '
                    'Si el motor o el DSL impiden una alternativa correcta, reporta el bloqueo con evidencia. '
                    'La versión queda pendiente hasta que una corrección pueda reproducirse en esa posición. '
                    'Corrige el momento inicial de la acción cuando el fallo posterior ya es inevitable.')
    if prior is not None:
        evidence_tools += (' Empieza por los hallazgos obligatorios y cubre cada familia de reglas afectada. '
                           'Agrupa activaciones por regla y respaldo con rule_stats y find_rule_activations. '
                           'Usa action_signals para buscar desperdicios en victorias y derrotas. '
                           'Abre cada read_action_episode con los decision IDs del dossier. '
                           'Verifica un caso donde la regla se debe activar, otro donde debe ceder y '
                           'uno donde la alternativa deja de estar ofrecida. Prueba los vetos contra el respaldo. '
                           'Anota qué costo, ventana o supuesto causó la decisión y conserva los buenos usos.')
    if prior is None:
        strategy_scope = ('Concreta prioridades y excepciones para mulligan y bottom en play/draw, secuencia de tierras/maná, '
                          'curva, ventanas de interacción, ataques, bloqueos, triggers y conversiones de victoria. '
                          'Responde a amenazas de cada rival y conserva el plan base ante incertidumbre. Incluye un plan '
                          'de sideboard legal por rival. Entre 30 y 60 reglas sirven de referencia si el mazo lo justifica.')
    else:
        strategy_scope = ('Ordena los hallazgos por impacto y por certeza. Cambia las reglas que sostienen las hipótesis '
                          'con mejor evidencia y que se puedan ensayar contra los rivales relevantes. Conserva '
                          'las demás reglas y sus IDs. Si una carta parece rendir poco, revisa cómo se usó en los juegos '
                          'con esa carta antes de proponer el reemplazo. Cuando el problema sea el rol de la carta, compara '
                          'una alternativa funcional contra el mismo rival congelado. Revisa qué planes de sideboard '
                          'afecta el cambio. Explica qué medirías para separar la calidad de la carta de su ejecución.')
    identity = (f'La estrategia lleva id y archetype exactamente {bot!r} y version exactamente \'r{round_number}\'. '
                if prior is None else '')
    coaching_context = (
        'Auditoría del trabajo de autor de la ronda anterior: ' + compact_json(coaching) + '\n'
        'Identifica en rationale qué recomendación seguiste y qué evidencia cambió tu criterio. '
        'Contrasta el experimento sugerido con la última ronda antes de adoptarlo.\n'
        if coaching else ''
    )
    return f"""Eres el autor aislado de la estrategia {bot} para la ronda manual {round_number} de un torneo Pioneer de bots de rulesets. El motor juega. Diseña una estrategia fuerte, coherente y reutilizable para este arquetipo.
Juegas contra estos arquetipos (sus IDs son literales del motor): {compact_json(opponents)}. G1 empieza a ciegas. El bot puede inferir por cartas públicas. G2 y siguientes conocen el arquetipo al hacer sideboard y mulligan. Mantén privado el contexto: usa solo este briefing y evidencia que se te entrega, no leas listas/archivos de rivales ni configuración. No llames herramientas externas.
Tu lista registrada: {compact_json(deck)}
{companion_plan}
Reglas aprobadas anteriores: {compact_json(prior) if prior else 'Primera propuesta'}
Feedback del juez y ensayos que puedes usar: {compact_json(feedback) if feedback else 'Sin revisión previa'}
{coaching_context}
Hallazgos confirmados que debes reparar: {compact_json(findings)}
{evidence_tools}
{feedback_tools}

{strategy_scope} Una regla situacional útil puede mencionar una carta legal que hoy no juegas. Usa IDs semánticos estables, títulos breves y explicaciones verificables en español. Revisa si la regla que juega una carta explica el resultado que observaste. Si una opción no es inequívoca, especifica pick first. No inventes campos.

{TACTICAL_GUIDANCE}

{DSL}
{costs_dsl}

{handoff} {identity}Sin prólogo. Si usas un bloque de código, contiene un solo objeto JSON. No intentes iniciar el torneo ni editar archivos compartidos. El coordinador prueba las dos versiones con el motor y semillas independientes antes de publicar.
"""


def decode_object(text):
    stripped = text.strip()
    block = re.fullmatch(r'```(?:json)?\s*([\s\S]+?)\s*```', stripped)
    value = json.loads(block[1] if block else stripped)
    if not isinstance(value, dict):
        raise ValueError('proposal needs a JSON object')
    return value


def normalize_decision_values(ruleset):
    def boolean_value(selector):
        if not isinstance(selector, dict) or not isinstance(value := selector.get('value'), str):
            return
        alias = value.casefold()
        if alias in ('yes', 'true', 'no', 'false'):
            selector['value'] = alias in ('yes', 'true')

    def normalize_condition(when):
        if not isinstance(when, dict):
            return
        boolean_value(when.get('has_option'))
        normalize_condition(when.get('not'))
        for key in ('all', 'any'):
            for condition in when.get(key) or []:
                normalize_condition(condition)

    result = deepcopy(ruleset)
    for rule in result['rules']:
        if rule.get('decision') == 'yes_no':
            boolean_value(rule.get('then'))
            normalize_condition(rule.get('when'))
    return result


def _expand_ruleset_changes(prior, changes, round_number):
    if prior is None:
        raise ValueError('ruleset changes require a frozen prior strategy')
    if not isinstance(changes, dict) or changes.keys() - {'upsert_rules', 'remove_rules', 'profiles', 'sideboard', 'card_groups'}:
        raise ValueError('unexpected fields in ruleset_changes')
    upserts, removed = changes.get('upsert_rules', []), changes.get('remove_rules', [])
    if not isinstance(upserts, list) or not all(
        isinstance(rule, dict) and isinstance(rule.get('id'), str) and rule['id'].strip() for rule in upserts
    ):
        raise ValueError('upsert_rules requires complete rules with IDs')
    if not isinstance(removed, list) or not all(isinstance(rule_id, str) and rule_id.strip() for rule_id in removed):
        raise ValueError('remove_rules requires a list of rule IDs')
    old_rules = {rule['id']: rule for rule in prior['rules']}
    new_rules = {rule['id']: rule for rule in upserts}
    if len(new_rules) != len(upserts) or len(set(removed)) != len(removed):
        raise ValueError('rule IDs must be unique within each edit list')
    for rule_id in removed:
        if rule_id in new_rules or rule_id not in old_rules:
            raise ValueError(f'cannot remove rule {rule_id!r} from the frozen strategy')
        del old_rules[rule_id]
    old_rules.update(new_rules)
    value = {**prior, 'version': f'r{round_number}', 'rules': list(old_rules.values())}
    for field in ('profiles', 'sideboard'):
        if field in changes:
            if not isinstance(changes[field], list):
                raise ValueError(f'{field} must be an array')
            value[field] = changes[field]
    if 'card_groups' in changes:
        groups = changes['card_groups']
        if not isinstance(groups, dict) or any(not isinstance(cards, list) or not cards
                or any(not isinstance(card, str) or not card.strip() for card in cards) for cards in groups.values()):
            raise ValueError('card_groups must map names to nonempty ordered card lists')
        value['card_groups'] = groups
    return value


def decode_proposal(text, bot, round_number, *, prior=None):
    value = decode_object(text)
    if 'ruleset_changes' in value:
        if 'ruleset' in value:
            raise ValueError('submit one format for a strategy revision')
        value = _expand_ruleset_changes(prior, value['ruleset_changes'], round_number)
    else:
        value = value.get('ruleset', value)
    if not isinstance(value, dict) or (value.get('id'), value.get('archetype'), value.get('version')) != (
        bot, bot, f'r{round_number}',
    ):
        raise ValueError('proposal identity does not match the assigned seat and round')
    if not isinstance(value.get('rules'), list):
        raise ValueError('proposal needs a rules array')
    return normalize_decision_values(value)


def launch_command(binary, output, model='gpt-6.2-sol', effort='high', *, scope=None):
    command = [binary, 'exec', '--strict-config', '--ignore-user-config', '--ignore-rules', '--skip-git-repo-check',
               '--sandbox', 'read-only', '--disable', 'shell_tool', '--disable', 'apps',
               '--disable', 'multi_agent', '--disable', 'multi_agent_v2', '-c', 'web_search="disabled"',
               '--model', model, '-c', f'model_reasoning_effort="{effort}"']
    if scope is not None:
        config = {'command': sys.executable, 'cwd': str(Path(__file__).resolve().parents[1]),
                  'args': ['-B', '-m', 'solving_mtg.league_session_mcp', *scope.cli_args()],
                  'enabled_tools': scope.tools, 'required': True, 'default_tools_approval_mode': 'approve'}
        for key, value in config.items():
            command.extend(['-c', f'mcp_servers.league_evidence.{key}={json.dumps(value, ensure_ascii=False)}'])
    return [*command, '--json', '-o', str(output), '-']


def write_private(path, contents):
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, 'w', encoding='utf-8') as file:
        file.write(contents)


def run_session(directory, prompt, *, binary='codex', model='gpt-6.2-sol', effort='high', timeout=720,
                attachments=None, scope=None):
    directory = directory.resolve()
    directory.mkdir(mode=0o700, parents=True)
    prompt_file = directory / 'prompt.md'
    output = directory / 'reply.txt'
    write_private(prompt_file, prompt)
    for name, contents in (attachments or {}).items():
        if Path(name).name != name:
            raise ValueError('session attachment must be a local filename')
        write_private(directory / name, contents)
    events, diagnostics = directory / 'native.jsonl', directory / 'stderr.log'
    write_private(events, '')
    write_private(diagnostics, '')
    with events.open('ab') as stdout, diagnostics.open('ab') as stderr:
        result = subprocess.run(launch_command(binary, output, model, effort, scope=scope), input=prompt.encode(),
                                cwd=directory, stdout=stdout, stderr=stderr, umask=0o077, timeout=timeout)
    if result.returncode or not output.is_file():
        raise RuntimeError(f'Codex session did not return a result (exit {result.returncode})')
    return output


def _matchup_feedback(directory, bot, number, rivals, attempt):
    evidence = []
    for rival in rivals:
        path = directory / 'matchups' / rival / f'attempt-{attempt:02}' / 'review.json'
        if not path.is_file():
            raise ValueError(f'The most recent round is missing independent review for {bot} against {rival}')
        review = json.loads(path.read_text(encoding='utf-8'))
        if (review.get('bot_id'), review.get('round'), review.get('opponent_id')) != (bot, number, rival):
            raise ValueError(f'Review identity differs from the assignment for {bot} against {rival}')
        evidence.append({key: review[key] for key in ('opponent_id', 'reviewed_matches', 'reviewed_games',
                        'sample_eligible', 'sample_shortfall', 'findings', 'observations', 'proposals',
                        'supplemental_games', 'unverified_supplemental_games') if key in review})
    return evidence


def learning_context(run, bot, round_number, judge_attempt, *, rivals=None):
    rounds = []
    for number in range(1, round_number):
        directory = run / 'judges' / f'r{number}' / bot
        if number == round_number - 1 and rivals is not None:
            current = {'round': number, 'by_matchup': _matchup_feedback(directory, bot, number, rivals, judge_attempt)}
            broad = directory / f'attempt-{judge_attempt:02}' / 'review.json'
            if broad.is_file():
                report = json.loads(broad.read_text(encoding='utf-8'))
                current['cross_matchup_observations'] = [finding for finding in report.get('findings', [])
                    if finding.get('severity') in ('blunder', 'tooling')][:4]
            rounds.append(current)
            continue
        reviews = sorted(directory.glob('attempt-*/review.json'))
        trials = sorted((run / 'authors' / f'r{number + 1}' / bot).glob('attempt-*/trial.json'))
        past = {'round': number}
        if reviews:
            latest = directory / f'attempt-{judge_attempt:02}' / 'review.json' if number == round_number - 1 else reviews[-1]
            review = json.loads(latest.read_text())
            past.update(reviewed_matches=review.get('reviewed_matches', []), proposals=review.get('proposals', [])[:5])
        elif number == round_number - 1:
            raise ValueError('The most recent round is missing its independent review')
        if number == round_number - 1:
            past['findings'] = review.get('findings', [])
        elif trials:
            trial = json.loads(trials[-1].read_text())
            past['test_results'] = {arm: [{'opponent': report['opponent_bot_id'],
                                          'delta': report['comparison']['delta_win_rate'],
                                          'sample': report['comparison']['paired_matches_per_arm']}
                                         for report in reports] for arm, reports in trial.get('arms', {}).items()}
            past['staging_recommendation'] = trial.get('recommended')
        if len(past) > 1:
            rounds.append(past)
    return rounds


def coaching_feedback(run, bot, round_number):
    directory = run / 'coaches' / f'r{round_number - 1}' / bot
    for artifact in sorted(directory.glob('attempt-*/audit.json'), reverse=True):
        report = json.loads(artifact.read_bytes())
        if (report.get('bot_id'), report.get('round')) != (bot, round_number - 1):
            raise ValueError(f'Coaching audit identity differs from the assigned author {bot}')
        return {key: report[key] for key in ('prompt_changes', 'analysis_changes', 'test_next')}
    return None


def initial_author(run, bot, roster, round_number, attempt, previous=None, judge_attempt=1,
                   cost_decisions=False, matchup_feedback=False, cost_reductions=False, mana_affordability=False,
                   priority_actions=False, ordered_choices=False, battlefield_power=False, card_groups=False):
    if previous:
        deck = previous['settings']['decks'][bot]
        prior = previous['rulesets'][bot]
        rivals = [entry for entry in roster if entry != bot] if matchup_feedback else None
        feedback = learning_context(run, bot, round_number, judge_attempt, rivals=rivals)
        coaching = run / 'authors' / f'r{round_number}' / bot / 'coordinator-feedback.json'
        if coaching.is_file():
            feedback.append({'coordinator_feedback': json.loads(coaching.read_text(encoding='utf-8'))})
    else:
        deck = json.loads((run / 'decks' / f'{bot}.json').read_text())
        prior = feedback = None
    findings = collect_confirmed_findings(run, round_number - 1, bot, judge_attempt) if previous else []
    scope = SessionScope(run, bot, round_number - 1 if previous else 1, f'author:{bot}', feedback_only=not previous)
    output = run_session(run / 'authors' / f'r{round_number}' / bot / f'attempt-{attempt:02}',
                         author_prompt(bot, roster, deck, round_number, prior=prior, feedback=feedback,
                                       coaching=coaching_feedback(run, bot, round_number) if previous else None,
                                       cost_decisions=cost_decisions, cost_reductions=cost_reductions,
                                       mana_affordability=mana_affordability, priority_actions=priority_actions,
                                       ordered_choices=ordered_choices, battlefield_power=battlefield_power,
                                       card_groups=card_groups, findings=findings),
                         scope=scope)
    reply = output.read_text()
    envelope = decode_object(reply)
    repair_rules = None
    if findings:
        envelope['verified_repair_inputs'] = validate_repairs(findings, envelope.get('finding_repairs', []))
        if 'repair_ruleset_changes' not in envelope or 'ruleset_changes' not in envelope:
            raise ValueError('Provide separate repair_ruleset_changes and ruleset_changes deltas')
        repair_rules = _expand_ruleset_changes(prior, envelope['repair_ruleset_changes'], round_number)
        envelope['repair_ruleset'] = repair_rules
    if not findings and 'finding_repairs' in envelope:
        validate_repairs((), envelope['finding_repairs'])
    value = decode_proposal(reply, bot, round_number, prior=repair_rules or prior)
    write_private(output.with_name('ruleset.json'), json.dumps(value, ensure_ascii=False, indent=2) + '\n')
    if previous:
        envelope['ruleset'] = value
        write_private(output.with_name('proposal.json'), json.dumps(envelope, ensure_ascii=False, indent=2) + '\n')
    return len(value['rules'])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--run', required=True, type=Path)
    parser.add_argument('--attempt', type=int, default=1)
    parser.add_argument('--round', type=int, default=1)
    parser.add_argument('--judge-attempt', type=int, default=1)
    parser.add_argument('--cost-decisions', action='store_true', help='Include the DSL for typed cost choices on the prepared engine')
    parser.add_argument('--matchup-feedback', action='store_true', help='Read completed independent reviews for each rival')
    parser.add_argument('--cost-reductions', action='store_true', help='Include the DSL for optional reductions from exile')
    parser.add_argument('--mana-affordability', action='store_true',
                        help='Include payable X and kicker, plus exiling under Strategic Betrayal')
    parser.add_argument('--priority-actions', action='store_true', help='Include selectors for the actual action in priority')
    parser.add_argument('--ordered-choices', action='store_true',
                        help='Include ordered selections, card names and unaffordable Ward in the strategy brief')
    parser.add_argument('--battlefield-power', action='store_true',
                        help='Include the DSL condition for total filtered battlefield power')
    parser.add_argument('--card-groups', action='store_true', help='Include card groups and conditional option ranking')
    parser.add_argument('--workers', type=int, choices=range(1, 9), default=4)
    parser.add_argument('--bot', action='append')
    args = parser.parse_args()
    roster = [item['id'] for item in json.loads((args.run / 'roster.json').read_text())]
    bots = args.bot or roster
    if len(set(bots)) != len(bots) or set(bots) - set(roster):
        parser.error('Select distinct registered bot IDs')
    if args.round < 1:
        parser.error('Select a positive round number')
    if args.round > 1:
        from .tournament import Tournament
        previous = Tournament(args.run).read_round(args.round - 1)
    else:
        previous = None
    failed = False
    with ThreadPoolExecutor(max_workers=args.workers) as executor:
        jobs = {executor.submit(initial_author, args.run, bot, roster, args.round, args.attempt,
                                previous=previous, judge_attempt=args.judge_attempt, cost_decisions=args.cost_decisions,
                                matchup_feedback=args.matchup_feedback, cost_reductions=args.cost_reductions,
                                mana_affordability=args.mana_affordability,
                                priority_actions=args.priority_actions, ordered_choices=args.ordered_choices,
                                battlefield_power=args.battlefield_power, card_groups=args.card_groups): bot for bot in bots}
        for job in as_completed(jobs):
            try:
                print(compact_json({'bot': jobs[job], 'rules': job.result()}), flush=True)
            except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
                failed = True
                print(compact_json({'bot': jobs[job], 'error': type(error).__name__}), flush=True)
    return 1 if failed else 0


if __name__ == '__main__':
    raise SystemExit(main())
