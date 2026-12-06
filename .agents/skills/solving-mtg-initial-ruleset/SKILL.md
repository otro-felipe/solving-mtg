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
