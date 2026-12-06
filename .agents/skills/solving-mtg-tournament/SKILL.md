---
name: solving-mtg-tournament
description: Ejecutar, preparar y analizar torneos de bots de rulesets en Solving MTG y Playmat. Usar para publicar versiones, consultar manos y decisiones, descargar replays o comparar contra un rival fijo.
---

# Solving MTG

Trabaja desde la raíz de `solving-mtg`. Lee `AGENTS.md` para el estado verificado y `GLOSARIO.md` para las unidades y el criterio de clasificación. Actúa como autor de rulesets. El ejecutor responde a todas las decisiones durante un juego.

## Ejecutar un torneo

```sh
scripts/build-engine.sh ~/Desktop/mtg-trainer/playmat
python3 -m solving_mtg --run runs/demo init --matches 8
python3 -m solving_mtg --run runs/demo publish 1 burn fixtures/burn-v1.json
python3 -m solving_mtg --run runs/demo publish 1 uw fixtures/uw-v1.json
python3 -m solving_mtg --run runs/demo run-round 1 --workers 2
python3 -m solving_mtg --run runs/demo status
```

El primer argumento del script señala el checkout limpio y fijado de Playmat. La CLI usa Python 3.11 o posterior y conserva el fingerprint del binario por torneo. Elige otra ruta `--run` para un torneo nuevo. Publica las dos versiones antes de ejecutar cada ronda en orden. Después de la ronda 2, el siguiente cierre produce la clasificación final. Si una ronda queda abierta por un fallo técnico, inspecciona sus estados y repite `run-round` después de resolver el fallo. Los checkpoints conservan los juegos completados.

La corrida `runs/waste-not-pioneer` usa `.build/combat-priority/solving-engine`, compilado con `--combat-priority` para conservar el binario de las corridas anteriores. Pasa `--engine .build/combat-priority/solving-engine` antes del subcomando para simular o abrir replays de esta corrida. La consulta por ronda y la lectura de lotes usan sus archivos archivados.

Para actualizar el motor de una liga en curso, espera el cierre de la ronda anterior. Prepara la siguiente mientras sigue en borrador y antes de que exista un checkpoint o replay de esa ronda.

```sh
python3 -m solving_mtg --run runs/demo --engine .build/nuevo/solving-engine \
  prepare-engine 2 --previous-engine .build/anterior/solving-engine --workers 4
python3 -m solving_mtg --run runs/demo run-round 2 --workers 4
```

`prepare-engine` valida las listas y rulesets que entrarían a la ronda. Compara los rulesets anteriores con los dos binarios y semillas reservadas para esta prueba, en ambos inicios por cruce. Exige los mismos resultados, manos, planes de sideboard y elecciones legales para activar el binario. Admite campos nuevos de observación. El informe entrega el número de BO3 y juegos iguales. La liga archiva ambos ejecutables por revisión y registra la transición. Después puedes omitir `--engine` en `league_trials` y en `run-round`. Los ensayos de `league_trials` usan el motor preparado en ambos brazos y toman los decks y rulesets base de la ronda anterior. `run_training` con una ronda cerrada y los replays reconstruidos eligen la revisión original. Mantén `engines/` junto al respaldo de la liga.

Una corrección verificada de las reglas de Magic puede cambiar elecciones legales o resultados. Usa `--rules-correction '<carta, regla corregida y prueba>'` para registrar las diferencias de las partidas pareadas y fijar esa revisión para la ronda en borrador. Ambos motores deben completar todos los BO3 de control. Ejecuta de nuevo en el motor preparado los dos brazos de cualquier ensayo que respalde un cambio para esa ronda.

Las rondas con índice liviano comprimen con gzip sus checkpoints privados desde R2. Los nuevos lotes de entrenamiento usan el mismo formato con Python 3.11 o posterior. La CLI y el MCP detectan el formato por el contenido y también leen los archivos JSON históricos. El índice de cada ronda sigue siendo JSON. Para inspeccionar un checkpoint comprimido directamente usa `gzip -dc < ruta/al/checkpoint.json`; para análisis por asiento usa el MCP. La carga pública V2 con estrategias usa Zstandard cuando está disponible en Python 3.14 y gzip en los demás casos.

Para un torneo nuevo con bots propios, crea el torneo con `init --empty --name "Pioneer local" --matches 25` y registra los decks con `register-bot` o `register_bot` del MCP local. El torneo con nombre graba replays por defecto. Entre rondas publica una versión distinta para cada cambio. Las versiones de los demás bots siguen vigentes. Cuando cierren las tres rondas, comprueba la publicación con `upload_tournament` y `dry_run: true`. La carga real requiere que el organizador quiera publicar los artefactos. Usa la [guía de torneos locales](../../../docs/local-tournaments.md) para los comandos y la autorización.

## Usar las herramientas

El MCP local se ejecuta con transporte `stdio` mediante `python3 -m solving_mtg --run runs/demo mcp`. Inicializa con JSON-RPC 2.0 y `protocolVersion` `2025-11-25`, envía `notifications/initialized` y luego invoca `tools/list` o `tools/call`. La CLI `tool NOMBRE JSON` llama al mismo servicio. `submit_ruleset` recibe el ruleset como objeto y `publish` puede leerlo desde un archivo.

```sh
python3 -m solving_mtg --run runs/demo tool query_round '{"round_number":1,"bot_id":"burn","unit":"game","filters":{"game_number":1},"group_by":[{"hand_stage":"initial_7","contains":"Lightning Strike","min_copies":1}]}'
python3 -m solving_mtg --run runs/demo tool find_games '{"round_number":1,"bot_id":"burn","filters":{"outcome":"loss"},"limit":5}'
python3 -m solving_mtg --run runs/demo tool read_game '{"round_number":1,"bot_id":"burn","game_id":"r1-c1-m1-g1","limit":10}'
```

Usa `unit: "match"` para estadísticas de partidas BO3. `win_rate` es una fracción de 0 a 1. Las etapas de mano incluyen `initial_7`, `kept_pre_bottom` y `kept_post_bottom`. Si delegas análisis, envía los IDs, la perspectiva autorizada y la hipótesis. Pide denominadores y referencias a decisiones.

Para `compare_lines`, toma el `decision_id` entero y las opciones de `read_game`. Pasa el mismo `round_number` o `training_id`, el asiento y `alternatives` con hasta cuatro respuestas del DSL, por ejemplo `{"type":"pass"}` en una decisión de prioridad. Se vuelve a jugar con el azar y el binario originales y se reporta si la alternativa se aplicó. Usa el resultado como evidencia retrospectiva de un caso.

Para medir una candidata, llama `run_trial` con `round_number`, `bot_id`, `candidate`, `matches_per_arm` par y `seed` independiente de las rondas oficiales. Revisa los bloques incompletos y el intervalo antes de afirmar mejora. La selección de la candidata se termina antes de abrir una corrida reservada.


## Torneo en MTG Eigen

Usa el MCP remoto de la cuenta. Lee `get_guide({"guideId":"bot-tournaments"})` para copiar los campos de `create_ruleset_bot`, `publish_ruleset_bot_version` y `enroll_ruleset_bot`. Cada versión reúne main, sideboard y ruleset. Conserva el arquetipo entre rondas y consulta `get_bot_tournament` para leer el cierre de la ventana.

Para dejar un torneo preparado, inscribe sus bots mientras el estado siga en `draft`. Verifica el número de ronda `0`. Ejecuta `open_bot_tournament` solo cuando se autorice el arranque. Un borrador lleno arranca R1 en esa llamada.

`get_bot_tournament_round` devuelve los decks y rulesets congelados para entrenar localmente. `list_bot_tournament_games` pagina los juegos y `get_bot_tournament_game` da el manifiesto de replay de un juego. En el checkout de Playmat, `node ops/playtesting/mcp/scripts/download-bot-replays.mjs --tournament ID --round 1 --decisions-only` descarga y desempaqueta una ronda. Usa `--game ID` para un solo juego. El comando verifica el SHA-256 comprimido y reusa los bloques ya descargados.

Cuando el checkout de Playmat incluye `analyze-bot-rules.ts`, puedes medir las decisiones paraguas sobre la descarga verificada con Node 22.18 o posterior. Indica el alcance de la descarga al reportar resultados. Usa `--rule ID` y `--kind chosen|excluded|fallback` para acotar, y `--profiles` para recuperar la primera inferencia pública en G1 de ambos asientos.

```sh
node ops/playtesting/mcp/scripts/analyze-bot-rules.ts --input ./bot-replays \
  --tournament ID --round 1 --bot BOT_ID --alternative-examples
```

## Entrenar y evaluar reglas

`run_training` acepta `bots` en orden de asiento, un mapa `rulesets` con un JSON completo por bot, `matches`, `seed` y, opcionalmente, `workers`. Los bots deben estar registrados en la corrida. Puedes empezar antes de publicar la ronda 1. Cada lote conserva las trazas por separado y devuelve un `training_id`. Para un A/B, repite el mismo orden, número de partidas y semilla cambiando la regla de un solo bot. Usa un número par para balancear play y draw en cada bloque. `compare_training` recibe `baseline_id`, `candidate_id` y `bot_id` y verifica que el rival y las condiciones coincidan.

### Evaluar la base de maná

Usa `query_matches` en una ronda cerrada o con un `training_id`. El turno es el propio del asiento, contado desde uno. Compara las tierras de la mano final de mulligan, las robadas, las jugadas y las que entraron enderezadas hasta las ventanas registradas de la primera fase principal de ese turno. `mana_cost` comprueba si una ventana registró fuentes y maná suficiente para cubrir el coste fijo. Cada fuente contribuye una sola opción de maná. Con `mana_purpose: "creature_spell"` o `"land_ability"` cuenta también el maná reservado para ese propósito. Una fuente dependiente de una condición que el motor no registró puede dejar el resultado indeterminado.

```json
{
  "bot_id": "mono-black-control",
  "round_number": 2,
  "turn": 3,
  "mana_cost": "{2}{B}",
  "filters": {"opponent_bot_id": "mono-red-aggro"},
  "group_by": ["play_draw", "can_pay"]
}
```

Usa `mana_filters: {"lands_seen_at_most": 2}` para estudiar el riesgo de ver menos de tres tierras, o `mana_filters: {"lands_entered_untapped_at_least": 3}` para estudiar la entrada enderezada. `lands_drawn_at_most` cuenta robos posteriores a la mano inicial. `view: "games"` devuelve ejemplos paginados e IDs para abrir con `read_game`. Lee primero la cobertura, que distingue partidas que terminaron antes, ventanas ausentes y costes indeterminados. Los BO3 se cuentan una vez por cohorte aunque dos juegos coincidan.

Para ensayar un intercambio en la lista, pasa a `run_manabase_trial` un `candidate_deck` completo, `seed`, `round_number` y `query: {"turn": 3, "mana_cost": "{2}{B}"}`. Usa `opponents: [{"bot_id": "mono-red-aggro", "matches": 10}]` para diez BO3 por brazo contra Mono Red, o `matches_per_opponent: 4` sin `opponents` para cada rival. El ensayo deja congelados ambos rulesets y el deck rival, conserva los lotes resultantes y nunca publica la lista. Desde una sesión de autor omite `bot_id` y `round_number`. Pasa `baseline_id` o `candidate_id` como `training_id` en `query_matches`, `read_game`, `compact_game_history` o `read_game_batch` para revisar la evidencia del propio asiento. El lote debe venir de la ronda asignada. Contrasta la consistencia, el impacto en cartas como Unholy Annex y el win rate BO3 antes de escoger una lista.

```sh
python3 -m solving_mtg --run runs/waste-not-pioneer tool rule_stats '{"round_number":1,"bot_id":"mono-red","filters":{"opponent_bot_id":"greasefang"}}'
python3 -m solving_mtg --run runs/waste-not-pioneer tool find_rule_activations '{"round_number":1,"bot_id":"mono-red","rule_id":"red-mana-first","kind":"chosen","limit":5}'
```

Para usar un lote de práctica, pasa `training_id` en vez de `round_number` en esas consultas y en `read_game`. Copia el `game_id` y el `decision_id` del evento para revisar qué eligió el bot y las opciones del motor. `chosen` cuenta decisiones que una regla eligió, `excluded` cuenta decisiones donde quitó una o más opciones y `sideboard` cuenta planes aplicados entre juegos. Revisa los juegos y partidas con evidencia y las reglas de activación cero. Las tasas de victoria entre juegos donde se activó una regla son descriptivas. Para atribuir un cambio, compara dos lotes pareados que difieran en esa regla.

Antes de ajustar el próximo ruleset, usa la [skill de evaluación](../solving-mtg-ruleset-evaluation/SKILL.md) para revisar vetos, reglas paraguas y decisiones específicas. `decision_stats` muestra frecuencia y juegos distintos, y permite contrastar jugadas cuando ambas aparecieron entre las opciones. Abre los ejemplos y verifica las excepciones en el motor antes del ensayo pareado.

Usa `decision_matchup_stats` para comparar una decisión frente a cada rival. Revisa la cantidad de juegos completos y el win rate de referencia del enfrentamiento. Pide pocas filas y pasa `next_cursor` como `cursor` con los mismos filtros. Envía `example_limit: 0` si solo necesitas priorizar qué revisar.

Copia `decision_row_id` de la fila que quieras investigar y llama `sample_decision_evidence`. Usa `rule_id` si quieres muestrear todas las decisiones que tomó una regla. En el MCP de sesión, el bot y la ronda vienen asignados. Este ejemplo toma tres BO3 perdidos de Waste Not contra Mono Red en R2.

```json
{"unit":"match","outcome":"loss","seed":5542,"count":3,"filters":{"opponent_bot_id":"mono-red-aggro"},"decision_row_id":"e427e97e9a931a1f33144159bd0a705e21c4c30c3f1e8f6378cde9bf3a7ed36e"}
```

Cada BO3 incluye todos sus juegos. `anchor.decision_id` identifica la primera activación propia que coincide en cada juego. Con `unit: "game"` el resultado corresponde al juego individual. Si la fila original tenía `filters`, `choice_reason` o `cost_kind`, vuelve a pasarlos para conservar ese filtro. Copia los IDs y las anclas a una sola llamada de `read_game_batch`.

```json
{"games":[{"game_id":"r2-c26-m19-g2","decision_id":232},{"game_id":"r2-c26-m6-g1","decision_id":33},{"game_id":"r2-c26-m22-g1","decision_id":193}],"limit":3,"decision_limit":2,"option_limit":4}
```

Para leer el contexto de un juego en vez de una posición exacta, omite `decision_id` y acota con `turn_min` y `turn_max`. Si vienen más juegos en el lote, sigue su `next_cursor`. Para continuar el historial de un juego usa el cursor de ese juego en `compact_game_history`.

Para revisar una línea, usa `compact_game_history` con `mode: "focused"` y acota al turno o al tipo de decisión. Ejemplo para una sesión de liga con bot y ronda asignados:

```json
{"game_id":"r2-c3-m7-g1","mode":"focused","turn_min":1,"turn_max":3,"decision":"priority","limit":8}
```

Los extremos de turno son inclusivos. El modo enfocado omite los pasos pasivos con una sola respuesta y sin intervención de una regla. Conserva las jugadas con alternativas, las acciones forzadas que cambian el estado y los IDs originales. El MCP de sesión puede reducir una página para respetar el límite de respuesta. Usa `next_cursor` con los mismos filtros. Para ampliar una jugada, entrega el mismo `game_id` y su `decision_id` a `read_game`. Los jueces asignados a un enfrentamiento ven los juegos y agregados de ese cruce. Los autores pueden consultar todos los cruces de su bot. En ambos casos, `read_frozen_ruleset` con `{"rule_id":"ID de la regla"}` devuelve la definición exacta congelada.

Encargo para el agente entre rondas

> Audita el ruleset congelado de tu bot en la ronda o lote y enfrentamiento indicados. Empieza por las decisiones paraguas con alternativas y las exclusiones frecuentes. Encuentra posiciones donde una decisión distinta tenga sentido. Compara alternativas concretas que el motor ofreció juntas, reporta victorias y juegos por opción, y revisa la mesa antes de atribuirles el resultado. Para cada propuesta incluye `game_id`, `decision_id`, regla o respaldo, la alternativa y cuándo debe estar disponible. Reproduce el caso y un control cercano. Si encuentras una fricción en engine, DSL, ruleset, MCP o replay, regístrala al momento con `report_tournament_feedback` y continúa la auditoría. Entrega los cambios de cobertura comprobados y el resultado BO3 contra el mismo rival.

## Registrar hallazgos y revisar el cierre

Registra lo esperado y lo observado con la evidencia mínima disponible. Para un juego usa `evidence.game_id`, `decision_id`, `frame` o `rule_id`. Para el MCP usa `tool_name` y `call_id`. Usa `round_number` o `training_id` cuando corresponda. Mantén las manos ocultas, credenciales y registros crudos fuera del reporte.

```sh
python3 -m solving_mtg --run runs/waste-not-pioneer tool report_tournament_feedback '{"reporter":"greasefang-analysis","category":"engine","bot_id":"greasefang","round_number":1,"title":"El pago de Tripular agrega otra criatura","expected":"Confirmar el pago al llegar a fuerza 4.","observed":"Se agrega Formidable Speaker luego de elegir a Greasefang.","evidence":{"game_id":"r1-c2-m2-g1","decision_id":145,"frame":176}}'
python3 -m solving_mtg --run runs/waste-not-pioneer tool list_tournament_feedback '{"status":"open","category":"engine","limit":5}'
```

Desde una sesión de autor, `league_evidence.list_tournament_feedback` recupera tus reportes y el estado de revisión. Llama a `report_tournament_feedback` al identificar un hallazgo que merezca reproducirse, aunque mantengas la versión actual. El archivo privado `feedback/<bot_id>/FEEDBACK.md` se actualiza con cada reporte y revisión.

Al cerrar el torneo pide los reportes `open` y `confirmed`, continúa con `next_cursor` y revisa su evidencia. Con `review_tournament_feedback` registra `feedback_id`, `reviewer`, `status`, `resolution` y `follow_up`. Usa `confirmed` al reproducir, `resolved` cuando la prueba valida el cambio y `dismissed` cuando la reproducción descarta la hipótesis. Enlaza la prueba o el trabajo pendiente desde `follow_up`. Usa `export_tournament_feedback` después de las revisiones de la final y abre `feedback/FEEDBACK.md` para leer los documentos individuales, incluso los de autores que no enviaron reportes. Las correcciones van a una versión nueva después de preservar el binario y las estrategias congelados. La [guía de torneos locales](../../../docs/local-tournaments.md) contiene el ejemplo de revisión.

## Laboratorio de mulligan y sideboard

Usa `mulligan_lab` para calcular exactamente la probabilidad de encontrar cartas o grupos. Pasa `round_number` junto con `opponent_bot_id` para comparar el main con los planes publicados aplicables con el arquetipo rival conocido. Un plan que exige ver cartas específicas queda pendiente de esa evidencia. También puedes probar planes explícitos antes de la primera ronda. Cada candidato se aplica de forma independiente al main y sideboard registrados.

```sh
python3 -m solving_mtg --run runs/verified tool mulligan_lab '{"bot_id":"uw","round_number":3,"opponent_bot_id":"burn","requirements":[{"cards":["Knockout Blow","Change the Equation"]}],"turns":[1,2,3],"max_mulligans":2}'
python3 -m solving_mtg --run runs/verified tool mulligan_lab '{"bot_id":"uw","requirements":[{"cards":["Knockout Blow","High Noon"]},{"cards":["Island","Plains","Hallowed Fountain"],"min_copies":2,"max_copies":4}],"turns":[2,3],"max_mulligans":1,"sideboard_plans":[{"id":"anti-burn","in":{"Knockout Blow":2,"High Noon":2},"out":{"Dovin\u0027s Veto":2,"Three Steps Ahead":1,"The Wandering Emperor":1}}]}'
```

Cada grupo cuenta copias de cualquiera de sus cartas y todos los grupos se deben cumplir. `min_copies` comienza en uno y puedes fijar `max_copies` para probar una ventana, por ejemplo de dos a cuatro tierras. Una carta incluida en dos grupos puede satisfacer ambos. Usa grupos disjuntos si necesitas dos cartas diferentes. Cada evento devuelve una fracción exacta (`favorable`, `total`) y su probabilidad decimal.

- `opening` mide una mano de siete. `natural_draws` parte de esas siete cartas y suma los robos normales hasta el turno propio indicado. En play se salta el primer robo. El cálculo omite robos por hechizos o habilidades.
- `london` mide cuán a menudo se encuentra una mano que puede conservar los requisitos, después de poner al fondo las cartas correspondientes. Cada intento mezcla todo el mazo y mira siete nuevas cartas. Al llegar al límite se conserva la mano aunque el objetivo siga sin aparecer.
- `post_mulligan` calcula la curva después de aplicar la política de búsqueda London para un solo grupo sin máximo. Compara el beneficio de encontrar la carta con el costo de bajar a seis o cinco y verifica después el plan completo en juegos simulados.

## Ver partidas

Ejecuta `python3 -m solving_mtg --run runs/verified viewer` y abre `http://127.0.0.1:8766`. Elige ronda, juego y perspectiva para recorrer la mesa, la mano visible y las opciones de cada decisión registrada. La URL conserva la selección. Estas posiciones provienen de las trazas locales de Solving MTG. El archivo de replay nativo de Playmat tiene otro formato.

### Replay nativo de Playmat con reglas en cada jugada

Para una corrida nueva que necesite replays listos al terminar, agrega `--save-replays` a `init`. La simulación original guarda los cuadros del motor y la evidencia de decisiones. Cada juego completo produce `replays/<game_id>.playmat-replay.zip` en la corrida. El mismo `run-round` funciona desde CLI o MCP. Para revisión de reglas, consulta el JSON de cada asiento con `read_game` y conserva el ZIP con ambas manos para el evaluador.

```sh
scripts/build-engine.sh ~/Desktop/mtg-trainer/playmat --output-dir replay-capture
python3 -m solving_mtg --run runs/demo-capture --engine .build/replay-capture/solving-engine init --matches 2 --save-replays
python3 -m solving_mtg --run runs/demo-capture publish 1 burn fixtures/burn-v1.json
python3 -m solving_mtg --run runs/demo-capture publish 1 uw fixtures/uw-v1.json
python3 -m solving_mtg --run runs/demo-capture --engine .build/replay-capture/solving-engine run-round 1 --workers 2
python3 -m solving_mtg --run runs/demo-capture tool read_game '{"round_number":1,"bot_id":"burn","game_id":"r1-c1-m1-g1","limit":10}'
```

Para abrir juegos archivados sin captura durante su ejecución, usa la reconstrucción original.

1. Compila el capturador por separado con `scripts/build-engine.sh ~/Desktop/mtg-trainer/playmat --replay`. Esta variante preserva el binario con el que se registró el torneo.
2. Con el visor Python activo en `8766`, ejecuta `node playmat_replay/start.mjs`. Reusa el `ReplayScreen` de Playmat y abre en `http://127.0.0.1:8767`. Usa **Abrir evaluador en Playmat** desde la mesa resumida o el selector del replay nativo. La primera apertura reconstruye el juego y comprueba la traza original.
3. Usa Play, pausa, avanzar, retroceder y la velocidad nativa. El evaluador combina ambas manos y señala al actor de la decisión en el cursor exacto. Revisa la jugada elegida, la regla que aplicó o el respaldo al que recurrió y la evidencia del arquetipo si quedó registrada. Un cuadro que solo muestra un estado del motor se identifica como tal. **Rulesets** muestra las versiones y el JSON de ambos bots. **Descargar replay** genera el `.playmat-replay.zip` del juego.
4. Abre **Torneo** para comparar las versiones congeladas, las reglas, el sideboard y los perfiles entre rondas. Tanto aquí como en el replay, las tarjetas agrupan mulligan, juego general, matchup y sideboard. Revisa el gatillo, la acción y el impacto buscado, usa `{}` para ver la regla original y abre **Política base compartida** para conocer el respaldo del bot. El marcador cuenta partidas BO3 por enfrentamiento. Para medir el efecto de un cambio, usa además un ensayo contra la misma versión del rival.

El ZIP contiene `manifest.json`, con el resultado y ambos rulesets congelados, páginas `events/<asiento>/<offset>.json` con los cuadros de Playmat y páginas `evaluation/<offset>.json` con la evidencia de las decisiones del evaluador. El evaluador combina las dos vistas. Los ZIP antiguos se abren con la evidencia que guardaron. Para abrir el archivo sin el torneo original, inicia `python3 -m solving_mtg viewer --port 8768 --replay-archive /ruta/juego.playmat-replay.zip` y ejecuta `PLAYMAT_VIEWER_PORT=8768 PLAYMAT_REPLAY_PORT=8769 node playmat_replay/start.mjs`.

Si tu checkout de Playmat avanzó, prepara una vez un worktree para la revisión que requiere `playmat_replay/start.mjs`. El visor usa ese directorio en los siguientes arranques. `PLAYMAT_REPLAY_CLIENT` permite elegir otro checkout compatible.

```sh
client="$PWD/.build/playmat-replay-client"
git -C ~/Desktop/mtg-trainer/playmat worktree add --detach "$client" 4f05857d4e2fcb73baab2acab888f1e1885e6b80
npm --prefix "$client/Mage.Web.Client" ci
node playmat_replay/start.mjs
```

## Editar un ruleset

Para un deck que aún no compite, prepara el primer borrador con [solving-mtg-initial-ruleset](../solving-mtg-initial-ruleset/SKILL.md).

Parte de los ejemplos en `fixtures`. Da a cada regla `id`, `title`, `explanation`, `decision`, `priority` y `then`. `when` puede combinar `all`, `any`, `not`, fase, turno, mano propia, vidas, pila, conteos y cartas públicas jugadas. Una respuesta `choose` selecciona entre las opciones del motor usando campos como `card`, `player`, `index` u `option_id`. Usa `pass` para pasar prioridad, `exclude` para retirar una opción de prioridad también del respaldo y `defer` para ceder a la siguiente regla. Prioridades mayores se evalúan primero. Un empate usa el orden declarado.

Los `profiles` infieren el arquetipo rival en un G1 a ciegas a partir de evidencia visible. Desde G2, el arquetipo rival está declarado para ambos bots desde el sideboard y el mulligan. Los planes `sideboard` tienen `id`, `in`, `out` y una condición opcional sobre cartas observadas o arquetipo. Mantén el pool registrado y verifica el resultado de G2 y G3 en las trazas. En los archivos históricos, comprueba qué información indica la traza original. Publica un `version` nuevo para cada cambio de contenido. Valida la regla y reproduce un ejemplo antes de usarla en una ronda.

El MCP local sirve a un operador de confianza. Las consultas presentan una perspectiva por llamada. Conserva los archivos privados de `runs/` bajo control del operador y comparte proyecciones por asiento.
