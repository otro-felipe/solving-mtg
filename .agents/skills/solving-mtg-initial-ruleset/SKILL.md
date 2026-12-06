---
name: solving-mtg-initial-ruleset
description: Diseñar y validar el primer ruleset de un deck de Solving MTG a partir de su plan, cartas y matchups. Usar al preparar un bot para su primera ronda o al traducir una estrategia de Magic a reglas ejecutables.
---

# Preparar el ruleset inicial

Trabaja desde la raíz de `solving-mtg`. Lee `AGENTS.md`, `GLOSARIO.md` y el deck registrado del bot. Usa `fixtures/*-v1.json` como referencia de formato. Para confirmar una condición o respuesta, consulta `engine/src/ruleset.rs`, `engine/src/observation.rs` y los ejemplos de `engine/src/tests.rs`. La skill `solving-mtg-tournament` contiene los comandos de ejecución y consulta.

## Estudiar el deck y el matchup

- Describe cómo gana el deck, en qué turno necesita empezar a funcionar, qué recursos le faltan y qué amenazas cambian su rol. Revisa curva, fuentes de colores, tierras giradas, ventanas de interacción, redundancia y cartas que pierden valor en ciertas mesas. Confirma el texto de las cartas y sus interacciones con el motor y, cuando haya duda, con los rulings oficiales.
- Para cada matchup objetivo, identifica quién debe presionar, qué estabiliza al defensor, qué interacción hay que respetar y qué amenazas justifican gastar una respuesta. Separa play y draw cuando cambien el mulligan, el orden de tierras o el plan. Estudia arquetipos y listas públicas como hipótesis. La lista real del rival solo cuenta como conocimiento durante el juego si el formato la declara.
- Escribe ejemplos de manos que conservas, manos que devuelves y cartas que pones al fondo tras el mulligan. Cuenta fuentes de los colores que necesitas, amenazas e interacción que se pueden lanzar a tiempo. El número de tierras por sí solo deja manos engañosas. Planea entradas y salidas de sideboard por cantidad desde el pool registrado. Comprueba qué evidencia permite activar cada plan.
- Para cada tierra utilitaria, identifica una amenaza del matchup contra la que importe su habilidad y cuánto cuesta adelantarla. Por ejemplo, en UW con No More Lies en mano, comprueba qué par de tierras deja maná blanco y azul en el segundo turno antes de preferir una tierra que solo da incoloro.
- Usa [`mulligan_lab`](../solving-mtg-tournament/SKILL.md#laboratorio-de-mulligan-y-sideboard) para estimar exactamente la frecuencia de manos que cumplen el objetivo antes y después del sideboard. Compara por separado play y draw, prueba el costo de ir a seis o cinco, y distingue encontrar una respuesta de poder lanzarla con el maná disponible.

### Cuando el deck cumple el rol de control

- Traza los turnos 1 a 4 en play y draw. Para cada cruce, anota qué mano y secuencia de tierras permiten la primera respuesta, qué presión te obliga a gastar vidas para enderezar, y en qué turno puedes cubrir el coste de tu barrido. Comprueba también los colores cuando dos hechizos compiten por el mismo maná.
- Separa amenaza presente, amenaza próxima y alcance después del barrido. Da a cada respuesta una ventana. Un counter puede evitar un disparo al entrar. Un removal al inicio del combate puede evitar un disparo al atacar. Si esperas un barrido, comprueba la vida que te queda y qué amenazas sobreviven, incluidas tierras animables y daño directo.
- Prueba una mesa donde conviene desarrollar el motor de robo o una restricción y otra donde hacerlo sacrifica la única respuesta a la criatura que ya presiona. Cubre la estabilización posterior con una ruta de victoria y una reserva de maná. Define cómo cambia el plan post-sideboard con las amenazas nuevas que el rival puede presentar.

### Compartir un plan entre arquetipos

- Cuando varios rivales exijan la misma pauta, escríbela una vez. Una regla táctica basada en amenaza visible sirve también en G1 a ciegas. Si el criterio depende de un grupo conocido, usa `when.any` con un `opponent_is_archetype` por miembro. Escoge los IDs registrados para ese cruce. Reserva `profiles` para arquetipos exactos, porque un perfil de familia podría coincidir con uno específico y volver ambigua la identificación.
- Modela cada excepción con el arquetipo concreto, las condiciones observables y una prioridad mayor. Una preferencia con la opción ausente deja evaluar la regla general. Prueba un miembro del grupo, la excepción con ambas opciones ofrecidas, la excepción sin su opción, un rival fuera del grupo y la posición en G1 cuando aún se desconoce el arquetipo.
- Para UW, los rivales que presentan presión temprana pueden compartir criterios para conservar interacción y llegar al primer barrido. Contra Mono Red la excepción puede ser reservar una respuesta a [[Screaming Nemesis]], [[Sunspine Lynx]] o daño directo. Contra Selesnya, puede ser reservar un counter para [[Collected Company]] y juzgar el barrido según qué criaturas quedarían fuera de su alcance. Contra rivales de control, un plan compartido puede reservar interacción para sus cartas decisivas y robar en el paso final si la presión lo permite.
- En `sideboard` escribe un plan completo por rival. Usa el mismo conjunto de cartas en varios planes cuando cumpla el mismo rol, y ajusta las entradas y salidas del arquetipo que requiera una excepción. Mantén los planes mutuamente excluyentes. Con un plan genérico superpuesto, el motor podría aplicar la excepción en G2 y todavía aplicar el plan genérico en G3. Comprueba la lista en ambos juegos.

Ejemplo de condición para una regla de prioridad compartida. Aplica la condición de mesa del plan por separado en el mismo `when` y comprueba que la jugada está ofrecida.

```json
{
  "your_turn": true,
  "step": "PRECOMBAT_MAIN",
  "stack_empty": true,
  "any": [
    {"opponent_is_archetype": "mono-red-aggro"},
    {"opponent_is_archetype": "mono-black-aggro"},
    {"opponent_is_archetype": "dimir-aggro"},
    {"opponent_is_archetype": "selesnya-aggro"},
    {"battlefield_count": {"filter": {"controller": "opponent", "type": "Creature", "power_at_least": 2}, "at_least": 2}}
  ],
  "battlefield_count": {
    "filter": {"controller": "opponent", "type": "Creature", "mana_value_at_most": 2}, "at_least": 2
  },
  "has_option": {"card": "Temporary Lockdown", "zone": "hand"}
}
```

Con dos criaturas baratas, una regla así puede darle prioridad a Lockdown. Una regla específica de mayor prioridad puede preferir [[Supreme Verdict]] si ambas limpiezas están ofrecidas, no controlas criaturas y Red tiene una amenaza que Lockdown dejaría viva. Con arquetipo desconocido, la rama de fuerza visible permite la respuesta genérica sin etiquetar al rival.

## Traducir a decisiones del motor

1. Para cada situación importante escribe la señal visible, el tipo de decisión (`mulligan`, `bottom`, `priority`, `target`, `choice`, `attackers`, etc.), la acción legal, el motivo y la condición en que la acción cambia. Incluye un caso positivo y otro cercano donde la regla debe dejar pasar otra jugada. Distingue lanzar un hechizo en `priority` de elegir su objetivo en `target`.
2. Da a cada regla `id`, `title`, `explanation`, `decision`, `priority` y `then`. Usa `when` para comprobar datos que realmente ofrece `Observation`. Por ejemplo, combina `source_card`, `opponent_life_at_most` y `has_option` con `then: {"type":"choose","player":"opponent"}` para que una regla de objetivos de daño directo elija la cara únicamente cuando esa opción está ofrecida. Evita atar una regla reutilizable a un `option_id` que identifica un prompt concreto.
3. Ordena las reglas de prioridad de mayor a menor. Coloca respuestas críticas y exclusiones por encima de preferencias generales. Una `choose` seleccionada termina la evaluación del prompt. Una condición que falla, una selección sin coincidencia y `defer` dejan que se evalúe la siguiente regla. `pass` compromete el pase. `exclude` retira cartas de las opciones de prioridad y del respaldo en ese prompt. Revisa las reglas con la misma prioridad en el orden declarado.
4. Cubre los prompts que deciden de verdad el matchup, incluidos nombres de carta, modos, pagos y objetivos cuando afecten al plan. Lee `options`, `chosen`, `rule_id`, `fallback` y `guarded` para verificar qué ocurrió. Si una acción legal nunca aparece como opción o falta un dato visible, anota el ID de decisión, la mínima posición que lo demuestra, la primitiva faltante y la utilidad estratégica. Conserva el comportamiento base explícito mientras se resuelve. Usa trazas para distinguir una regla ausente de una limitación del adaptador.

En los títulos y las explicaciones, `[[Lightning Strike]]` abre una vista de la carta en el evaluador. Usa `[[Lightning Strike|el rayo]]` para mostrar otra etiqueta, o el ID de una impresión de Scryfall dentro de los corchetes. En los campos ejecutables del DSL conserva siempre el nombre canónico sin corchetes.

## Qué sabe el bot

En G1 a ciegas, cubre primero el plan genérico del deck. Los `profiles` infieren un arquetipo con señales como `opponent_has_played` y `opponent_has_revealed`. Verifica qué ocurre con evidencia insuficiente o que encaja en varios perfiles. Una conclusión incierta debe conservar una línea genérica. Desde G2, el arquetipo rival se declara antes del sideboard y del mulligan. La traza marca `archetype_basis: "declared"`. Comprueba por separado los planes que requieren cartas públicas observadas durante la partida. La mano rival, el orden de biblioteca y las semillas reservadas quedan fuera de las entradas del bot.

## Validar el borrador

Guarda el ruleset candidato fuera de `fixtures/` y de los archivos congelados del torneo. Conserva `id` y `archetype` para una revisión del mismo bot y usa una versión nueva para un cambio de contenido. Valida el JSON con `validate_ruleset` y confirma en una corrida de prueba que las decisiones alcanzadas ejecutan la regla y que las salidas y entradas corresponden al sideboard registrado. La validación de sintaxis no demuestra activación.

Aplica la [skill de evaluación](../solving-mtg-ruleset-evaluation/SKILL.md) a los `exclude`, pases y reglas generales antes de publicar. Prueba posiciones casi iguales donde la alternativa pasa a ser útil, por ejemplo por una acción anterior en el turno, un cambio de controlador o un coste alternativo. Registra si el motor ofreció la línea y qué parte del ruleset la descartó.

```sh
python3 -m solving_mtg --run runs/demo tool validate_ruleset "$(python3 -c 'import json,sys; print(json.dumps({"ruleset": json.load(open(sys.argv[1]))}))' /ruta/al/borrador.json)"
```

Antes de publicar, ejecuta `run_training` con semillas de práctica. Consulta `rule_stats` y `find_rule_activations` para verificar la frecuencia de cada regla y abre ejemplos con `read_game` desde el asiento propio. Usa `compare_training` con un único cambio y el mismo rival para aislar el efecto de una regla. En un lote de práctica o ronda cerrada, usa `compare_lines` para contrastar retrospectivamente una decisión con el azar original. Reporta las reglas que se activaron, los casos que cedieron al respaldo, los fallos técnicos y el intervalo si hay muestra suficiente. Entrega el JSON candidato y un resumen de líneas, supuestos y primitivas faltantes. Publica para una ronda cuando el encargo incluya esa publicación.
