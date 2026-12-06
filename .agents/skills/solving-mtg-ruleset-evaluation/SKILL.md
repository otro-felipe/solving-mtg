---
name: solving-mtg-ruleset-evaluation
description: Audita rulesets de Solving MTG cuando un bot omite una jugada ofrecida, una regla bloquea demasiadas opciones o hay que comprobar el efecto de un cambio táctico en trazas y ensayos pareados.
---

# Evaluar un ruleset de Solving MTG

Usa la versión congelada que jugó la ronda o el lote. Para crear el primer ruleset, usa la [guía de diseño inicial](../solving-mtg-initial-ruleset/SKILL.md). Para ejecutar partidas, consultar archivos o abrir el replay, usa la [guía del torneo](../solving-mtg-tournament/SKILL.md).

## Encontrar y reproducir una decisión

- Si ya conoces una regla, busca `find_rule_activations` con `rule_id` y `kind: "chosen"` o `kind: "excluded"`. Si buscas un patrón, usa `decision_stats` para encontrar ejemplos por tipo de decisión, fase, fuente o carta rival en mesa. Cuando compares `choices`, usa selectores distintos y exactos. El informe solo considera prompts donde se ofrecieron todas y toma el primer prompt elegible de cada juego para los resultados observados. [Filtros y recuentos de `decision_stats`](../../../solving_mtg/decision_analytics.py)
- Abre los ejemplos con `read_game` usando el mismo `bot_id` y el mismo `round_number` o `training_id`. Anota `game_id`, `decision_id`, `turn`, `step`, `observation.your_turn`, la pila y el objetivo o amenaza visible. Revisa `options`, `chosen`, `rule_id`, `excluded_by`, `fallback` y `guarded`. Inspecciona el ruleset archivado en orden de prioridad. `exclude` retira candidatos del mismo prompt de prioridad incluso para el respaldo. Un `pass` elegido termina esa decisión. `defer` deja evaluar las reglas siguientes.
- Sigue las decisiones posteriores del asiento hasta confirmar pago, objetivos, respuesta rival y resolución. Una carta ofrecida en `priority` puede requerir otra selección o pago. Un objetivo ofrecido puede ser legal y aun así recibir un efecto insuficiente. Una carta ausente de `options` apunta a una condición de reglas de Magic, un coste o una limitación de candidatos. Asigna la causa a la capa que muestra la traza y registra la incertidumbre si falta información.
- Para un coste en varias decisiones, abre todos los prompts de la misma acción. Comprueba si ya se reunió el coste, si se ofreció terminar y qué permanentes cambiaron al confirmarlo. En Tripular, la habilidad se anuncia en pila y se paga dentro de la misma activación. Distingue el cuadro intermedio de la primera oportunidad en que el rival recibe prioridad. Si el respaldo gasta un recurso adicional tras una regla anterior, registra el prompt del respaldo y el de la regla como evidencia.
- Si el mismo lanzamiento falla varias veces en la misma posición, registra los intentos, los juegos y los BO3 afectados. Clasifica esos fallos antes de atribuir el win rate a la regla que eligió lanzar. Comprueba si una fuente gastó el único color que todavía faltaba y sigue el hechizo hasta resolución. Para partidas oficiales, el analizador de Playmat devuelve `spellManaPayments` y enlaces a las decisiones asociadas cuando están disponibles. Usa el estado `canceled` para contar pagos fallidos. Si el replay pertenece a una revisión sin esos eventos, describe la evidencia observable y deja el recuento de pagos como desconocido.
- Trabaja con la mano propia y evidencia pública disponible en ese punto. Al compartir ejemplos con agentes, pasa la proyección de su asiento y los IDs. Para examinar el juego en la interfaz, usa el [replay archivado de Playmat](../solving-mtg-tournament/SKILL.md#replay-nativo-de-playmat-con-reglas-en-cada-jugada).

Ejemplos de búsqueda y lectura desde la raíz del repo. Usa el `game_id` y el `decision_id` devueltos para leer cualquier nuevo hallazgo.

```sh
python3 -m solving_mtg --run runs/waste-not-pioneer tool decision_stats '{"round_number":1,"bot_id":"waste-not","filters":{"opponent_bot_id":"mono-red"},"decision":"priority","step":"PRECOMBAT_MAIN","opponent_card":"Monastery Swiftspear","choices":[{"label":"Push","option":{"type":"card","card":"Fatal Push","zone":"hand"}},{"label":"Waste Not","option":{"type":"card","card":"Waste Not","zone":"hand"}}],"limit":3}'
python3 -m solving_mtg --run runs/waste-not-pioneer tool read_game '{"round_number":1,"bot_id":"waste-not","game_id":"r1-c1-m1-g1","decision_id":55}'
```

## Revisar el alcance de la regla

### Decisiones paraguas y jugadas de bajo rendimiento

- Ordena por decisiones con alternativas y por juegos distintos. Abre ejemplos de cada grupo frecuente. Si el respaldo o una regla amplia resuelve situaciones con amenazas o recursos distintos de la misma forma, elige un caso y escribe una condición más específica. Usa `rule_stats` para buscar exclusiones recurrentes aunque el respaldo termine eligiendo otra acción. Varias consultas de prioridad del mismo turno pueden repetir el mismo veto.
- Para investigar una jugada de bajo rendimiento, compara opciones concretas que estaban disponibles juntas. Acota por fase, turno propio o rival (`your_turn`), carta fuente y amenaza pública, y por juego 1 o post-sideboard. Lee victorias, derrotas, empates, incompletos y juegos de muestra junto al win rate. Revisa si la desventaja ya estaba en la mesa antes de la jugada. Prueba la alternativa con el mismo estado antes de tratar el porcentaje como evidencia para cambiar la regla.
- Si una regla falla en G1, contrasta la misma amenaza con el arquetipo desconocido y declarado. Si falla en combate, prueba dónde aparece la primera ventana útil y contrasta un caso donde esperar conserva recursos. Repite esto para un umbral de poder, vidas, turno o fase antes de usarlo como condición. Una regla con demasiados requisitos puede dejar los casos más comunes en el respaldo.
- Para un hechizo con X, separa lanzamiento, cantidad, objetivo, alternativas de pago y resolución. Cuenta intentos cancelados y juegos distintos. Una opción marcada pagable indica factibilidad de maná. Comprueba aparte si X cubre un objetivo legal y si gastar una carta para reducir el coste protege un recurso que realmente importa. Prueba el mismo X con una amenaza y con un permanente secundario ofrecidos a la vez.
- Separa el efecto de corregir el motor, ajustar el ruleset y cambiar la lista. Usa una bifurcación con la semilla original para confirmar la jugada y semillas nuevas para medir BO3. Si un cambio de lista ayuda a un rival y perjudica otro, conserva ambos resultados y evalúa si un plan de sideboard acotado puede recuperar el beneficio.
- Para una regla compartida por una familia, compara la versión anterior y la candidata contra varios miembros con amenazas distintas. Registra qué condición provoca la misma respuesta y qué arquetipo requiere una excepción. Verifica que la excepción deja evaluar el plan compartido cuando su acción no está ofrecida. Reporta los resultados por rival antes de sacar una conclusión sobre la familia.

### Jugar una tierra o activar Canalizar

En `priority`, usa `action_kind` para distinguir `play_land`, `channel`, `cast_spell` y `activate_ability` donde el motor las identifica. Una opción genérica de una carta con varias formas de usarla conserva su `id` y abre el selector posterior. Tras añadir la condición táctica, elige la acción concreta también en `then`.

```json
{
  "decision": "priority",
  "when": {"has_option": {"card": "Boseiju, Who Endures", "action_kind": "channel"}},
  "then": {"type": "choose", "card": "Boseiju, Who Endures", "action_kind": "channel"}
}
```

Para reservar la habilidad y asegurar el land drop con esa copia cuando ya decidiste jugarla, usa `action_kind: "play_land"` en ambos selectores. Abre la traza para comprobar el destino de la carta, el coste y el objetivo. En `decision_stats`, los mismos campos en `choices[].option` comparan posiciones donde se ofrecieron las dos acciones concretas.

### Repartir daño de combate

En motores que registran `combat_damage`, abre `read_game` y revisa la fuente y el orden de `combat_damage.recipients` de cada opción. Una regla con `decision: "multi_amount"` puede escoger una asignación ofrecida por sus cantidades en ese mismo orden.

```json
{
  "decision": "multi_amount",
  "when": {"has_option": {"type": "text", "value": [0, 3]}},
  "then": {"type": "choose", "value": [0, 3]}
}
```

Acota la regla a la posición y comprueba qué criatura recibe cada cantidad. Para consultar el mismo reparto en `decision_stats`, usa `decision: "multi_amount"` y `choices[].option: {"type":"text","value":"0 3"}`. En esa consulta, `value` es texto tal como aparece en la traza.

### Ward, costes adicionales y sacrificios

- Audita la secuencia completa. En prioridad decide qué recurso puedes gastar y qué línea quieres conservar. Al elegir un objetivo, compara las opciones legales y su coste esperado. Cuando la protección Ward se dispara, conserva el ID del prompt de pago, la elección del recurso y lo que termina resolviendo. Cuando el rival obliga a sacrificar, guarda la fuente, el modo que se jugó y las opciones propias que ofrece el motor.
- Contra [[Graveyard Trespasser]] o [[Graveyard Glutton]], evalúa si vale la pena gastar removal y una segunda carta. Incluye vida, ritmo de daño, alternativas en mano, cementerios y qué carta descartas. [[Sheoldred's Edict]] puede ser mejor cuando el modo adecuado deja una sola baja valiosa. Con otra criatura elegible, el rival decide cuál pierde. [[Momentum Breaker]] también deja esa elección al rival y permite sacrificar un Vehicle. [[Nowhere to Run]] impide disparar Ward del rival mientras está en mesa y permite elegir objetivos como si carecieran de hexproof. [Reglas de Nowhere to Run](https://magic.wizards.com/en/news/feature/duskmourn-house-of-horror-release-notes)

En un motor que ofrece `choice_context`, separa el origen (`when.source_card`), la razón (`ward`, `spell_cost` o `effect`), y la etapa (`offer`, `select_cards` o `select_alternative`). En un disparo Ward, `choice_context.affected_card` identifica qué hechizo o fuente de habilidad quedaría expuesto al contrarresto. Revisa `costs` y `options`, que indican recursos y elecciones legales. Usa `when.choice_context.cost`, `has_option.additional_cost` en prioridad, `has_option.choice_cost` al comparar dos pagos, o `then.battlefield.ward` al elegir un objetivo. Una decisión archivada con un motor anterior puede mostrar las opciones sin esos campos.

Para un coste opcional de exilio como [[March of Otherworldly Light]], distingue `amount` al anunciar X y `amount` con `choice_context.stage: "select_amount"` al decidir cuántas cartas exiliar. `choice_cost.reduction` registra X, el genérico pendiente, el descuento por carta, las cartas útiles y las redundantes en cada opción. La opción 0 permite conservar recursos. Una regla puede pedir `then.choice_cost: {"kind":"exile","reduction":{"redundant_cards_at_most":0}}` y usar los recursos disponibles para elegir la cantidad. Audita los costes y el hechizo por separado. Con X=2, March vale 3 en la pila y una sola carta blanca descuenta los dos manás genéricos. [Reglas de March](https://magic.wizards.com/en/news/feature/kamigawa-neon-dynasty-release-notes-2022-02-09)

Los motores que registran `announcing_x` permiten filtrar cantidades por `mana_affordable` y `mana_affordable_without_reduction`. Un campo ausente deja la factibilidad pendiente de verificar. Revisa los recursos de ambas ventanas y sigue el pago hasta que el hechizo quede lanzado. Para [[Burst Lightning]], `when.has_option: {"type":"yes","mana_affordable":false}` permite declinar el estímulo cuando el motor confirma que no alcanza el maná.

En revisiones que registren selección ordenada, usa `observation.selection.selected` para recuperar el orden de las elecciones. `when.selection: {"kind":"untap_permanents","selected_count_at_least":1,"selected_count_at_most":1}` permite escribir una regla para el segundo enderezado de [[Teferi, Hero of Dominaria]]. Usa `then: {"type":"decline"}` cuando convenga terminar. Frente a un Ward genérico, una opción sí con `mana_affordable:false` señala que la protección se disparó y el pago es inviable.

Al nombrar una carta con [[Petrified Hamlet]], una versión que expone alternativas admite `when.has_option: {"type":"text","value":"Mutavault"}` y `then: {"type":"choose","value":"Mutavault"}`. Valida que el nombre legal responde a una amenaza que el bot pueda observar. En el motor con nombres de reversos modales también puedes elegir `Emeria, Shattered Skyclave` como tierra si la opción está disponible.

Para Escalar en [[Collective Brutality]], usa `decision: "mode"` con `when.has_option: {"type":"done"}` y `then: {"type":"done"}` si quieres conservar las cartas en mano tras un modo suficiente. Comprueba que en ese mismo estado una regla con mayor prioridad todavía puede escoger un modo adicional cuando conviene descartar.

[[Strategic Betrayal]] identifica la selección de una criatura propia para exiliar con `when.source_card: "Strategic Betrayal"` y `when.choice_context: {"reason":"effect","stage":"select_cards","source_controller":"opponent","cost":{"kind":"exile","amount":1}}`. El cementerio se exilia automáticamente después de esa elección. [Reglas de Strategic Betrayal](https://magic.wizards.com/en/news/feature/tarkir-dragonstorm-release-notes)

Para descartar de la mano, el selector `card_type` usa el tipo de la carta ofrecida. `legendary` lee su supertipo y `same_name_on_battlefield_at_least/at_most` cuenta permanentes del asiento con el mismo nombre en mesa. `same_name_on_battlefield_targeted_by_opponent` distingue una copia ya apuntada por un objeto rival en la pila. Para anticipar un [[Field of Ruin]] todavía sin activar, agrega una condición de mesa con la tierra rival enderezada y las fuentes necesarias, o una regla de matchup basada en evidencia. Considera Channel, land drops futuros, el valor de la segunda copia y lo que hace el deck. Esos campos pueden apoyar preferencias o excepciones que escribe el autor.

```json
{
  "id": "ward-descartar-tierra-legendaria-redundante",
  "title": "Descartar una tierra legendaria redundante",
  "explanation": "Conservar los siguientes recursos si ya controlo una copia y el rival no está apuntando a ella.",
  "decision": "cards",
  "priority": 50,
  "when": {"choice_context": {"reason": "ward", "stage": "select_cards", "cost": {"kind": "discard"}}},
  "then": {"type": "choose", "zone": "hand", "card_type": "Land", "legendary": true,
    "same_name_on_battlefield_at_least": 1, "same_name_on_battlefield_targeted_by_opponent": false, "pick": "first"}
}
```

Este ejemplo deja de elegir la copia si la primera falta, si está apuntada o si la carta en mano no es legendaria. Escribe una regla de mayor prioridad para conservar una tierra que habilita Channel o que puede perderse pronto. Prueba el resultado del descarte y el siguiente land drop con ambos criterios.

Para encontrar casos revisables, pasa `choice_reason`, `cost_kind` y el tipo de decisión a `decision_stats` o `decision_matchup_stats`. Abre los IDs de ejemplo con `read_game` para comprobar la carta afectada, las alternativas y la posición.

```json
{"round_number":2,"bot_id":"mono-black-control","filters":{"opponent_bot_id":"the-rock"},"decision":"cards","choice_reason":"ward","cost_kind":"discard","limit":10}
```
- Si un efecto rival ofrece varias criaturas o permanentes, empieza por su función. Conserva la pieza que habilita un daño letal, un bloqueo necesario, un beneficio al atacar o el combo de la mano. Prefiere fichas fungibles cuando estén ofrecidas, criaturas que se pueden recuperar o recursos que ya cumplieron su función. Verifica que Edict esté pidiendo fichas, criaturas que no son fichas o planeswalkers. Mantén una rama para un conjunto legal sin opción fungible.
- Para una habilidad o hechizo con coste adicional propio, prueba primero la decisión de activación o lanzamiento con y sin recursos prescindibles. Para descartes, distingue tierras redundantes de fuentes de color, tierras que se animan y cartas que dan alcance. Para sacrificios, evalúa lo que se pierde antes de que el rival pueda responder. Un modo opcional como kicker conserva la línea base cuando el beneficio adicional es menor que el coste.

Comprueba por separado un pago aceptado, uno rechazado, la alternativa sin objetivo y el sacrificio con dos candidatos reales. Un cambio legal en una sola semilla comprueba la decisión en esa posición. Usa semillas nuevas para medir si mejora BO3.
- Distingue la tierra que se baja en `priority` de la fuente que se gira en `mana`. En `mana`, revisa `observation.remaining_mana_cost` junto con `source_card`. `when.mana_cost_generic_only: true` solo coincide cuando queda un importe genérico positivo en ese prompt. Para conservar el segundo color de un removal, reproduce un pago donde la fuente alternativa estaba ofrecida y un control donde aún se debía maná de color.
- Una tierra puede girarse para pagar su propia animación si el coste lo permite. [[Mutavault]] queda girada al pagarse a sí misma, aunque puede servir para un efecto que solo cuenta criaturas o su tipo. Para usarla en combate, comprueba el pago con otra fuente. Para [[Ramunap Ruins]], conserva su giro para el coste de la habilidad de daño y verifica que la activación solo se ofrece con los otros recursos requeridos.
- Cuando la misma amenaza importe sin conocer el arquetipo, prueba una regla basada en la mesa. Los filtros admiten `power_at_least`, `power_at_most`, `toughness_at_least`, `toughness_at_most` y `keywords_all` para criaturas en el campo. La primera versión expone `flying`, `haste`, `menace`, `trample` y `double strike`. Una respuesta `target` puede usar `then: {"type":"choose","battlefield":{"controller":"opponent","power_at_least":4},"pick":"first"}` para elegir solo entre los objetivos ofrecidos. Comprueba un caso sin perfil conocido y otro con una criatura pequeña o bloqueadores disponibles. Mide por separado el efecto de la regla y el de reconocer antes al rival.
- El motor del release `2283a9de6d5` expone `prowess` efectivo en `keywords_all`. En combate, un filtro `{"attacking":true,"defender":{"type":"player","player":"self"}}` distingue a quienes te atacan de criaturas giradas fuera del ataque. `blocking` y `blocked_by` aceptan filtros sobre `permanent_id`, `card` o `controller`. Para un modo como Fira, verifica `mode.additional_mana_cost` y `mode.mana_affordable`. Si el motor deja el segundo campo vacío, la disponibilidad es indeterminada. Declara qué revisión tiene el replay antes de usar esos campos.
- Para una sinergia que depende de una habilidad en pila, revisa `stack_top` con `kind`, `card` y `controller`. Cuenta por separado los turnos donde la condición ya se cumplía, los que ofrecían la activación y los que llegaron sin recursos. Si el maná se gastó antes, abre esa decisión anterior. `opponent_hand_count_at_most` permite distinguir mano rival vacía y el cementerio público permite comprobar si un hechizo de descarte conserva otro efecto útil.

Redacta primero el efecto buscado y las condiciones exactas al tomar la decisión. Para un predicado temporal, incluye quién controlaba el objeto cuando ocurrió, qué evento ocurrió, en qué turno y si fue antes del prompt. Comprueba qué parte se puede expresar en [`Condition` y `Selector`](../../../engine/src/ruleset.rs) con los datos de [`Observation`](../../../engine/src/observation.rs). Distingue una ausencia comprobada en el turno de una señal que la interfaz no expone.

Haz una tabla de verdad breve. Cambia un dato material por fila y conserva el resto, incluidas las opciones relevantes. Incluye un positivo con la acción ofrecida y un control negativo cercano que conserve la reserva o el respaldo elegido. Cuando importe el límite temporal, añade el mismo evento en el turno anterior y en el turno actual antes del prompt. Incluye un caso con la opción ausente cuando la discusión sea sobre disponibilidad. En cada fila registra qué regla debería actuar, qué opción debería elegir y qué efecto debería ocurrir. Usa una posición reproducible o marca la fila como escenario pendiente.

**Ejemplo de interacción para construir la tabla.** [[Fatal Push]] destruye una criatura de valor de maná 2 o menos. Con revuelta, destruye una de valor de maná 4 o menos si un permanente que controlabas salió del campo de batalla este turno. [[Cut Down]] usa la suma de fuerza y resistencia de la criatura, que debe ser de 5 o menos. La tabla muestra el efecto previsto de Push si el objetivo sigue siendo legal y la condición de revuelta permanece igual hasta resolver. Una salida después del prompt y antes de resolver también puede habilitar revuelta.

| Valor de maná | Última salida de un permanente que controlabas | ¿Push destruye? |
| --- | --- | --- |
| 2 | Ninguna este turno | Sí |
| 3 | Ninguna este turno | No |
| 3 | Antes del prompt, este turno | Sí |
| 3 | Turno anterior | No |
| 4 | Antes del prompt, este turno | Sí |
| 5 | Antes del prompt, este turno | No |

Un filtro de valor de maná que excluya Push cuando solo quedan criaturas caras también bloquearía el caso positivo de revuelta. Usa una preferencia positiva, `defer` o una exclusión de alcance acotado a la señal que puedes probar. Si el DSL carece de la historia necesaria, documenta el mínimo dato observable que permitiría distinguir los casos y conserva el respaldo donde la condición es indeterminada. Al auditar Cut Down, revisa fuerza y resistencia efectivas al seleccionar y resolver, incluidos cambios por prowess.

Para rulesets que usan el motor con revuelta, `when.revolt` lee el mismo estado que Fatal Push. Usa `decision_stats` con `revolt: true` o `revolt: false` y revisa `observation.revolt` en `read_game`. Una traza anterior sin ese dato se omite al aplicar el filtro.

`produces_all: ["C"]` filtra por producción nominal de maná incoloro. En el prompt `mana`, `spendable_mana_all: ["B"]` filtra los tipos de maná permitidos para el propósito actual. Comprueba además `observation.remaining_mana_cost` para saber si ese tipo cubre un símbolo pendiente. Cada copia pública de un permanente conserva su `battlefield.permanent_id` entre opciones mientras siga en mesa, aunque cambie el ID de la opción.

### Paridad para Extinction Event

Usa `mana_value_parity` con `even` o `odd` dentro de un filtro de cartas. Usa el valor de maná de la criatura en mesa y cuenta cero como par. `battlefield_count` permite comparar las bajas propias y rivales. El motor con paridad por nombre ofrece un prompt `choice` para Extinction Event y Mutinous Massacre. En trazas anteriores verás `yes_no`, con `false` para par y `true` para impar. Las reglas binarias siguen siendo válidas y compiten con las reglas nombradas según su prioridad.

```json
{
  "decision": "choice",
  "when": {
    "source_card": "Extinction Event",
    "all": [
      {"has_option": {"value": "even"}},
      {"battlefield_count": {"filter": {"controller": "opponent", "type": "Creature", "mana_value_parity": "even"}, "at_least": 2}},
      {"battlefield_count": {"filter": {"controller": "self", "type": "Creature", "mana_value_parity": "even"}, "at_most": 0}}
    ]
  },
  "then": {"type": "choose", "value": "even"}
}
```

El fragmento elige par si hay al menos dos criaturas pares rivales y ninguna propia. Comprueba la rama con una criatura par propia y el caso donde la amenaza decisiva rival es impar. Agrega los campos de identidad, explicación y prioridad al publicar la regla.

### Fuerza de los atacantes declarados

`battlefield_power` suma la fuerza efectiva de los permanentes visibles que coinciden con `filter`. Cada fuerza negativa aporta cero y el conjunto vacío suma cero. Puedes usar `at_least` o `at_most` para acotar la suma, y `at_least_life_of: "self" | "opponent"` para compararla con las vidas actuales del asiento indicado. Elige al menos uno de esos límites. El resultado mide fuerza en mesa. Los bloqueos, prevención y daño de combate se resuelven después según la posición.

Este gatillo comprueba la amenaza del caso `r4-c26-m17-g3` y deja pasar en D343, cuando Anoint with Affliction ya está en la pila apuntando a Etching of Kumano.

```json
{
  "id": "anoint-amenaza-de-combate",
  "title": "Anoint ante fuerza suficiente para acabar el juego",
  "explanation": "Busca una respuesta ante los atacantes declarados al jugador cuando la pila está vacía.",
  "priority": 3400,
  "decision": "priority",
  "when": {
    "your_turn": false,
    "step": "DECLARE_ATTACKERS",
    "stack_empty": true,
    "battlefield_power": {
      "filter": {"type": "creature", "controller": "opponent", "attacking": true,
                 "defender": {"type": "player", "player": "self"}},
      "at_least_life_of": "self"
    },
    "has_option": {"card": "Anoint with Affliction", "action_kind": "cast_spell"}
  },
  "then": {"type": "choose", "card": "Anoint with Affliction", "action_kind": "cast_spell"}
}
```

## Contrastar y medir

En una ronda cerrada o lote de práctica, `compare_lines` prueba una alternativa ofrecida con el motor y azar originales. Pasa `round_number` o `training_id`, igual que en `read_game`. Comprueba `applied` y el resultado técnico. Para validar una corrección de la regla completa, comprueba su activación y la línea posterior en la traza, además del control negativo cercano. La comparación retrospectiva de un solo juego y los resultados descriptivos de `decision_stats` sirven para elegir hipótesis.

```sh
python3 -m solving_mtg --run runs/waste-not-pioneer --engine .build/combat-priority/solving-engine tool compare_lines '{"round_number":1,"bot_id":"waste-not","game_id":"r1-c1-m1-g1","decision_id":55,"alternatives":[{"type":"choose","card":"Fatal Push","zone":"hand"}]}'
```

Si necesitas medir efecto en BO3, empieza cuando ya tengas un caso reproducible. Valida el JSON con `validate_ruleset`. Congela o registra una versión base y una candidata con un solo cambio relevante, el mismo rival, pool, binario, play/draw y semillas de ensayo independientes de la evaluación oficial. Usa `run_trial` en una ronda cerrada de dos bots. Para un cruce de un torneo mayor usa `run_training` dos veces con exactamente el mismo orden de `bots`, `matches` y `seed`, el mismo ruleset rival y solo la candidata distinta. Compara ambos `training_id` con `compare_training`.

```json
{"baseline_id":"t-<lote-base>","candidate_id":"t-<lote-candidato>","bot_id":"waste-not"}
```

Entrega la definición revisada, los IDs del positivo y el control comprobados, cómo cambió la jugada y su efecto visible. Si hubo ensayo, da victorias por partida BO3, bloques completos, fallos técnicos, delta pareado e intervalo si está estimado. Mantén los recuentos de prompts y juegos como evidencia descriptiva con sus denominadores.

Llama a `report_tournament_feedback` al encontrar una fricción que merezca reproducirse. Identifica la capa que sugiere la evidencia, la decisión o llamada, el comportamiento esperado y el observado. Registra el resultado de la reproducción cuando esté disponible. Si falta una señal, describe qué decisión o consulta habilitaría. En el cierre consulta los hallazgos pendientes y enlaza cada corrección con la prueba que la verifica. Usa la [guía del torneo](../solving-mtg-tournament/SKILL.md) para los argumentos de estas herramientas.
