# Torneos locales de Solving MTG

La CLI y el MCP local pueden crear un torneo Pioneer, registrar bots y jugar dos rondas de práctica y una final. El Mac conserva los decks, reglas, semillas, trazas y replays. Una vez jugado el torneo, `upload_tournament` publica resultados y replays en Playmat con una cuenta autorizada. Playmat calcula la clasificación y vincula los bots con la cuenta que hizo la carga.

## Crear y jugar

Usa un binario de Playmat que soporte captura de replays. Un binario Mach-O se ejecuta de forma nativa en el Mac. El comando también acepta los binarios Linux que usa el entorno Docker local. Los archivos `--deck` contienen un objeto JSON con los conteos del mazo principal y del sideboard.

```sh
run="runs/pioneer-local"
engine=".build/mac-pioneer-crew-2072/solving-engine"
python3 -m solving_mtg --run "$run" --engine "$engine" init --empty --name "Pioneer local" --matches 25
python3 -m solving_mtg --run "$run" register-bot waste-not --name "Waste Not" --archetype waste-not --deck waste-not-deck.json
python3 -m solving_mtg --run "$run" register-bot mono-red --name "Mono Red" --archetype mono-red --deck mono-red-deck.json
python3 -m solving_mtg --run "$run" publish 1 waste-not waste-not-v1.json
python3 -m solving_mtg --run "$run" publish 1 mono-red mono-red-v1.json
python3 -m solving_mtg --run "$run" --engine "$engine" run-round 1 --workers 4
python3 -m solving_mtg --run "$run" publish 2 waste-not waste-not-v2.json
python3 -m solving_mtg --run "$run" --engine "$engine" run-round 2 --workers 4
python3 -m solving_mtg --run "$run" --engine "$engine" run-round 3 --workers 4
```

Los torneos con nombre graban replays por defecto. Agrega `--no-save-replays` para una corrida sin tablero. El registro se cierra al empezar la primera ronda. La versión anterior de cada bot sigue vigente hasta publicar una nueva con `publish` o `submit_ruleset`. La validación ocurre antes de iniciar la ronda. Durante la partida el motor resuelve la legalidad y ejecuta esas reglas. El G1 empieza a ciegas por defecto y desde G2 se declara el arquetipo del rival.

Con más de un worker, la ronda distribuye partidas entre los enfrentamientos a medida que cada worker se libera. Los IDs, las semillas y el orden del marcador se mantienen al cambiar el número de workers o reanudar la ronda.

Las capturas nuevas guardan los fotogramas en archivos `.playmat-replay.zip`, por páginas Zstandard cuando Python dispone de ese códec. Para abrir esos archivos portables o subirlos con `upload_tournament`, usa Python 3.14 o posterior con soporte Zstandard. El visor y el publicador pueden leer en la misma corrida los replays nuevos y los que se grabaron con Deflate. Si Python carece del códec, las capturas nuevas usan Deflate.

El binario Mach-O del ejemplo conserva el fin de un pago de Tripular o Ensillar ya satisfecho y permite un sobrepago elegido explícitamente. Usa el binario archivado para reproducir una ronda anterior.

## Revisar decisiones por enfrentamiento

`decision_matchup_stats` acepta `round_number` o `training_id` y `bot_id`. Devuelve una fila por rival, decisión, fase, opción elegida y regla o respaldo. El win rate usa juegos completos distintos. La fila también incluye activaciones, empates, incompletos y la diferencia contra el win rate general del mismo cruce en la muestra. Un mismo juego puede aportar evidencia a varias filas. Usa ensayos pareados para medir el efecto de un cambio.

```sh
python3 -m solving_mtg --run "$run" tool decision_matchup_stats '{
  "round_number": 1, "bot_id": "waste-not",
  "filters": {"opponent_bot_id": "mono-red"},
  "decision": "priority", "min_games": 5, "sort": "delta",
  "limit": 10, "example_limit": 1
}'
```

Copia `next_cursor` como `cursor` con los mismos filtros para pedir otra página. Usa `example_limit: 0` para omitir los ejemplos. Puedes acotar por `rule_id`, `step`, `source_card`, `chosen_card` y los filtros de juegos de `decision_stats`. Abre un ejemplo por su `game_id` y `decision_id` con `read_game`.

## Registrar y revisar fricciones

Cuando encuentres una jugada inesperada, una excepción difícil de expresar o un problema de herramientas, guarda el hallazgo con `report_tournament_feedback`. Indica su categoría (`ruleset`, `dsl`, `engine`, `mcp` o `replay`), lo observado, lo esperado y la referencia más precisa disponible. Cada descripción admite una línea breve. Usa IDs y hechos visibles en lugar de adjuntar logs, credenciales, manos ocultas o enlaces autenticados.

```sh
python3 -m solving_mtg --run "$run" tool report_tournament_feedback '{
  "reporter":"mono-red-agent", "category":"dsl", "bot_id":"mono-red",
  "title":"Condición de maná para activar una tierra criatura",
  "expected":"El ruleset puede distinguir el maná sobrante después de un pago.",
  "observed":"El selector de este pago permite identificar la acción, pero falta la condición que expresa el plan.",
  "evidence":{"game_id":"r1-c2-m2-g1","decision_id":145,"frame":176}
}'
```

Para una fricción en una llamada al MCP usa `evidence.tool_name` y `evidence.call_id`. Puedes usar `evidence.rule_id` y `training_id` si el hallazgo proviene de un ensayo. El mismo reporte conserva su `feedback_id` al reintentar. El registro funciona también con el directorio local de un benchmark que conserva sus propios replays. Cuando hay un juego del torneo, el reporte incluye un `replay_path` que se puede abrir en el visor de esa corrida.

Los autores de la liga usan `league_evidence` con identidad y asiento fijos. Desde la apertura pueden registrar un hallazgo o una hipótesis pendiente y consultar sus propios reportes. Después de la primera ronda pueden anclar el reporte a evidencia de su asiento en la ronda cerrada asignada. Un reporte puede quedar registrado aunque la propuesta de estrategia recomiende mantener el ruleset.

Al final de cada torneo, recorre `list_tournament_feedback` con `status: "open"` y `status: "confirmed"`, `limit` de 1 a 30 y `cursor` si quedan filas. También puedes filtrar por `category`, `bot_id`, `round_number`, `training_id` o `feedback_id`. Contrasta la evidencia con el replay, la traza del motor y las opciones legales. Revisa primero si la decisión necesita una regla específica y después si falta expresividad del DSL, evidencia en el visor o una corrección del motor. Vincula el resultado a una prueba o un seguimiento reproducible.

```sh
python3 -m solving_mtg --run "$run" tool list_tournament_feedback '{"status":"open","limit":5}'
python3 -m solving_mtg --run "$run" tool review_tournament_feedback '{
  "feedback_id":"feedback-REEMPLAZAR-CON-EL-ID-DEL-REPORTE",
  "reviewer":"organizer", "expected_status":"open", "status":"confirmed",
  "resolution":"La misma posición reproduce la limitación descrita.",
  "follow_up":"docs/local-tournaments.md"
}'
```

El MCP local guarda el registro original en `feedback.sqlite3` bajo el `--run`. Cada reporte con bot y cada revisión actualizan `feedback/<bot_id>/FEEDBACK.md`. Si falla la escritura del documento, puedes reintentar la llamada con los mismos argumentos para regenerarlo sin duplicar el reporte. Después de las revisiones independientes de la final, genera el índice de cierre y revisa las anotaciones de todos los pilotos. El índice incluye enlaces a los archivos de bots sin reportes propios. Cada archivo muestra por separado los reportes del autor y los recibidos de revisores, el estado de cada hallazgo y su seguimiento.

```sh
python3 -m solving_mtg --run "$run" tool export_tournament_feedback '{}'
```

La carga pública del torneo excluye el registro y sus documentos. Prueba los cambios al motor y al contrato con la revisión archivada y aplica las correcciones en una nueva versión.

## Publicar la edición local

```sh
python3 -m solving_mtg --run "$run" upload-tournament --dry-run
python3 -m solving_mtg --run "$run" upload-tournament
```

La primera llamada comprueba el resultado y los archivos de replay localmente. La segunda abre el consentimiento de Playmat en el navegador. Selecciona la conexión de cuenta y autoriza biblioteca y administración de torneos. Los tokens de esta ejecución se mantienen en memoria. Para el MCP local, configura `PLAYMAT_UPLOAD_TOKEN` en el entorno del proceso con una conexión de cuenta que tenga ambos permisos. La herramienta usa esta llamada.

```json
{"name":"upload_tournament","arguments":{"dry_run":true}}
```

La carga pública incluye resultados de los juegos, identidades de los bots y replays con ambas manos y las reglas aplicadas. El servidor reutiliza bots de la misma cuenta con el mismo nombre y arquetipo. El pool registrado del mazo, el ruleset completo y las semillas de entrenamiento permanecen en el Mac. El marcador aparece primero y cada juego se vuelve reproducible cuando se publica su archivo. Si una carga se interrumpe, repite el mismo comando desde la corrida original. El servidor reutiliza el marcador y los replays confirmados. Puedes usar `--results-only` para una publicación sin replays y repetir después sin ese flag para adjuntarlos.

El torneo publicado queda identificado como local. La vía oficial de Playmat sigue congelando y ejecutando sus rondas en Railway.
