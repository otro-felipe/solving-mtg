# Torneo Pioneer de ocho arquetipos

Cinco rondas de práctica y una final, todos contra todos, con 25 BO3 por enfrentamiento. El coordinador invoca cada ronda por separado. Los agentes redactan y prueban versiones del ruleset. Playmat ejecuta las versiones congeladas. Cada arquetipo conserva su identidad, deck, versiones, revisiones y resultados en la corrida local.

## Preparar la edición

1. Crea el directorio de la corrida. Guarda un `roster.json` con `id` y `name` por participante y un `decks/<id>.json` con los conteos de main y sideboard. Registra la fuente de cada lista fuera del payload público. Incluye el companion declarado cuando corresponda. Verifica Pioneer con el validador de MTG Eigen y cruza todas las cartas contra el binario Rust.
2. Implementa cualquier carta o interacción que falte y valida el caso real. Ejecuta `init` con el binario validado y registra cada bot con `register-bot`. Conserva el identificador estable del arquetipo para los planes post-sideboard.
3. Abre una sesión limpia por bot con el encargo inicial y su propia lista. G1 es a ciegas y desde G2 cada bot conoce el arquetipo rival. Verifica la identidad, versión, DSL y movimientos exactos de sideboard. El coordinador prueba jugadas y ejecuta al menos un BO3 de ensayo de los cruces antes de avanzar.

En Mac, compila `solving-engine` desde el checkout de Playmat fijado para esa ronda. Guarda el SHA completo junto al ejecutable para que el runner registre la revisión y la huella del binario.

```sh
playmat="/ruta/al/checkout/limpio/de/playmat"
target="$PWD/.build/target-native"
engine="$PWD/.build/pioneer-local/solving-engine"
test -z "$(git -C "$playmat" status --porcelain --untracked-files=no -- rust)" || exit 1
cargo build --locked --release --manifest-path "$playmat/rust/Cargo.toml" \
  --target-dir "$target" -p playmat-solving-engine --bin solving-engine || exit 1
mkdir -p "$(dirname "$engine")"
cp "$target/release/solving-engine" "$engine"
git -C "$playmat" rev-parse HEAD > "${engine}.revision"
```

```sh
run="runs/pioneer-ocho"
python3 -m solving_mtg --run "$run" --engine "$engine" init --empty --name "Pioneer · Ocho arquetipos" --matches 25 --practice-rounds 5 --save-replays
jq -r '.[] | [.id, .name] | @tsv' "$run/roster.json" |
  while IFS="$(printf '\t')" read -r bot name; do
    python3 -m solving_mtg --run "$run" --engine "$engine" register-bot "$bot" \
      --name "$name" --archetype "$bot" --deck "$run/decks/$bot.json" || exit 1
  done
python3 -m solving_mtg.league_sessions --run "$run" --round 1 --workers 4
for bot in $(jq -r '.[].id' "$run/roster.json"); do
  python3 -m solving_mtg --run "$run" --engine "$engine" publish 1 "$bot" \
    "$run/authors/r1/$bot/attempt-01/ruleset.json" || exit 1
done
python3 -m solving_mtg --run "$run" --engine "$engine" run-round 1 --workers 6
```

## Revisar una ronda cerrada

Elige una semilla de muestreo. Por cada rival, el juez recibe dos BO3 ganados y dos perdidos al azar desde el asiento de su arquetipo. Si faltan victorias o derrotas en ese cruce, revisa las disponibles y registra el faltante. Cada encargo queda archivado por arquetipo y rival. Revisa jugadas y alternativas, registra aciertos y distingue errores claros, oportunidades, decisiones defendibles y problemas de herramientas. Enlaza `game_id`, `decision_id`, regla aplicada, opción disponible y siguiente estado. El coordinador concilia las revisiones con la traza del motor y guarda las fricciones reproducibles con `report_tournament_feedback`.

```sh
python3 -m solving_mtg.league_review --run "$run" --round 1 --seed 411101 --by-matchup --workers 12
python3 -m solving_mtg.league_sessions --run "$run" --round 2 --matchup-feedback --cost-decisions --cost-reductions --workers 8
python3 -m solving_mtg.league_trials --run "$run" --engine "$engine" --round 2 --seed 57019 --matches 12 --workers 6
```

Si el motor ganó expresividad entre rondas, prepara el binario nuevo con `prepare-engine 2 --previous-engine "$engine"` y `--engine` apuntando al candidato. La preparación compara los dos binarios en ambos inicios de cada cruce y conserva la revisión antigua. Usa `--cost-decisions` al abrir las sesiones de autores con el motor que expone Ward, los costes y las copias en mesa. Los ensayos usan la revisión preparada en ambos brazos.

El autor recibe su estrategia anterior, la revisión reciente y los resultados de ensayos anteriores. Propone cambios al main, al sideboard o a las reglas. El ensayo conserva el rival, el binario, la semilla y el play/draw. Compara el cambio de reglas, el cambio de cartas y la propuesta completa cuando se pueden validar por separado. Revisa el tamaño de muestra y los bloques incompletos. Valida cada lista seleccionada con MTG Eigen en Pioneer antes de publicarla. Usa `--stage` para publicar una versión respaldada por el ensayo o publica una propuesta manual revisada con `publish --deck`. Invoca `run-round` cuando estén listas las ocho versiones. Repite desde R2 hasta la final. Conserva los replays y los checkpoints de cada BO3.

Desde R2, los autores devuelven `ruleset_changes` con las reglas agregadas o reemplazadas por ID en `upsert_rules` y eliminaciones explícitas en `remove_rules`. Pueden reemplazar la lista de perfiles o planes de sideboard cuando cambie. El coordinador aplica la propuesta sobre el ruleset anterior y conserva la estrategia completa en el archivo de la ronda.

Para investigar el efecto de una carta, usa `card_winrate` por arquetipo rival y una exposición explícita. La cohorte de mano conservada describe episodios con y sin la carta en esa mano. Abre algunas derrotas para ver si se lanzó en la ventana y al objetivo adecuados. `compact_game_history` ofrece fragmentos paginados de la vista de un asiento. `decision_matchup_stats` agrupa las jugadas y el win rate del cruce. Las asociaciones sirven para elegir hipótesis que luego se prueban con semillas independientes.

En el MCP de una sesión, `compact_game_history` y `read_game` reducen la página para respetar el tamaño de respuesta. Usa `next_cursor` con los mismos filtros para continuar. Consulta la definición congelada con `read_frozen_ruleset` y `{"rule_id":"ID registrado"}`.

Las sesiones usan Codex CLI en directorios privados por rol, ronda, bot e intento. Cada intento conserva su JSONL nativo y sus archivos de contexto. Los documentos de aprendizaje enlazan resultados y decisiones útiles. La publicación pública incluye marcadores, decks y rulesets congelados, tasas agregadas y el replay de cada juego. Las notas privadas y los JSONL del CLI quedan en la corrida.

## Auditar las sesiones de los autores

Después de los ensayos de una revisión, abre un revisor de proceso para cada autor. Puede trabajar mientras el motor ejecuta esa ronda. El revisor contrasta las instrucciones con las consultas realizadas, la justificación que entregó el autor y los ensayos. Pide cambios concretos al prompt, una forma de mejorar el análisis y una hipótesis de carta que se pueda ensayar. Si recomienda conservar la lista, pide la evidencia que respalda esa decisión.

```sh
python3 -m solving_mtg.league_coaching --run "$run" --round 3 --author-attempt 1 --workers 4 \
  --bot dimir-aggro --bot the-rock --bot greasefang --bot mono-black-control \
  --bot mono-red-aggro --bot selesnya-aggro
python3 -m solving_mtg.league_coaching --run "$run" --round 3 --author-attempt 2 \
  --bot uw-control --bot mono-black-aggro
```

Usa `--author-attempt` para escoger el intento que produjo los insumos de ensayo. La siguiente sesión del autor recibe el resultado de su propia auditoría. Autores, jueces y revisores de proceso pueden usar `report_tournament_feedback` con su identidad de sesión.

## Cerrar el aprendizaje del torneo

Una vez cerrada la final y recibidas sus revisiones, genera el índice y lee el `FEEDBACK.md` de cada piloto. Los autores registran hallazgos mediante el MCP desde la sesión de apertura y pueden retomar sus propios reportes entre rondas. El registro incluye hallazgos que quedaron fuera del JSON final o que se guardaron antes de que una sesión se interrumpiera.

```sh
python3 -m solving_mtg --run "$run" tool export_tournament_feedback '{}'
```

Abre `feedback/FEEDBACK.md`, comprueba la cobertura de los ocho autores y reúne los casos que comparten causa. Usa `review_tournament_feedback` para dejar una reproducción y un seguimiento. Distingue un defecto del motor, una decisión de ruleset, una hipótesis sin prueba y una señal de un ensayo pequeño. Para transferir una lección conserva el patrón, el caso positivo y el caso cercano donde la acción original funciona. Incorpora los patrones comunes al prompt de autor y a las guías de construcción y evaluación. En roles de control revisa en particular el ritmo inicial, los colores disponibles, las ventanas de interacción y las amenazas que sobreviven a un barrido.

## Publicar y verificar

```sh
python3 -m solving_mtg --run "$run" upload-tournament --dry-run --publish-strategy
python3 -m solving_mtg --run "$run" upload-tournament --publish-strategy
```

Verifica el torneo en el índice público, la única ronda final, el ganador, los cambios por versión y las tasas de carta junto a sus denominadores. En el detalle, abre el historial paginado y reproduce un juego de cada ronda. Prueba los enlaces de los bots con la versión exacta de la final e incluye el enlace al torneo y los retos habilitados.

## Liga local abierta

Para seguir iterando con los mismos ocho bots, inicializa una corrida separada con
`init --open-ended --empty --name "Pioneer · Liga iterativa" --matches 25`.
Registra los decks y publica las ocho versiones de referencia en R1. El visor
local sigue las rondas cerradas y mantiene disponible el replay de cada juego.
`finish` cierra el torneo cuando el operador decida terminar.

Antes de cada siguiente ronda, usa el coordinador con el piloto que quieras
evaluar primero.

```sh
python3 -m solving_mtg.league_iteration --run runs/pioneer-iterativa \
  --lead mono-black-control --seed 4112602 --matches 24
```

Los jueces detectan desperdicios claros a partir de un BO3 ganado y uno perdido
por cruce, más señales de todos los juegos. Abren cada episodio desde el asiento
asignado y entregan un hallazgo reproducible con una alternativa ofrecida. La
revisión de herramientas queda en `judges/rN/tool-feedback-NN.json`. El autor
corrige todos los hallazgos tácticos confirmados. La misma posición comprueba
cada corrección antes de ensayar los cambios estratégicos opcionales.

El coordinador ensaya al piloto elegido antes de abrir los encargos de los
otros siete. Una candidata sin respaldo deja pendiente la ronda para que el
autor pueda iterar con otro intento. Usa `--review-attempt` para renovar una
asignación y `--author-attempt` para enviar una nueva propuesta. Añade
`--start` cuando quieras ejecutar esa única ronda después de las verificaciones.
