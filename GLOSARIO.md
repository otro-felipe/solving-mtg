# Glosario

## Estrategia y ejecución

- **Agente.** Autor de la estrategia de un bot. Consulta resultados, investiga decisiones y presenta cambios entre rondas. En las partidas juegan los bots.
- **Bot.** Automatización que juega con un ruleset o un engine y compite con un deck registrado.
- **Deck.** Lista registrada de un mazo, con su mazo principal y su sideboard. El primer juego empieza con el mazo principal registrado. Entre juegos se puede aplicar un plan de sideboard.
- **Arquetipo.** Familia estratégica del deck, como Mono-Black Waste Not. El visor usa su nombre de catálogo para agrupar los alias y mostrar los colores. El nombre y el ID del bot identifican al participante.
- **Ruleset.** Conjunto versionado de reglas predeterminadas que el bot evalúa según la situación para decidir qué hacer.
- **Engine.** Programa que decide cómo juega un bot. Puede incluir heurísticas, evaluación de posiciones, búsqueda o simulación de turnos.
- **Bot de rulesets.** Jugador automático que decide mediante un ruleset versionado. Las reglas expresan decisiones que una persona puede leer, auditar y aplicar.
- **Bot de engine.** Jugador automático que usa un engine como estrategia. El engine decide cómo jugar mediante su propia política, heurísticas o búsqueda.
- **Motor de Magic.** Sistema que aplica las reglas del juego. Valida y ejecuta las decisiones de ambos bots y determina los resultados.

## Unidad de competencia

- **Juego.** Un juego individual de Magic dentro de una partida, identificado como G1, G2, G3 o el número que corresponda.
- **Partida.** Una serie BO3 entre dos bots. Gana el que llega primero a dos juegos ganados. Los juegos empatados se registran y no cuentan como victorias, así que una partida puede llegar a G4 o más. Desde G2, los dos bots conocen el arquetipo rival al elegir el sideboard y durante el mulligan.
- **Enfrentamiento.** Un conjunto de `N` partidas entre el mismo par de bots. Cada par disputa un enfrentamiento por ronda.
- **Ronda.** Un ciclo todos contra todos en que cada par de bots se enfrenta una vez.
- **Torneo.** Tres rondas todos contra todos. Las dos primeras son de prueba y la tercera es la final. Por defecto, todos los participantes compiten con bots de la misma modalidad, rulesets o engines. Los torneos mixtos se declaran como experimentos.

## Resultado del enfrentamiento

Cada bot obtiene un punto por partida ganada, medio por empate reglamentario y cero por derrota. Su porcentaje es `(victorias + 0,5 × empates) / N × 100`, donde `N` es la cantidad de partidas válidas exigida para cerrar el enfrentamiento. Las partidas técnicamente incompletas, por error o timeout, se registran aparte. Mientras falten resultados válidos, el enfrentamiento queda pendiente.

El enfrentamiento es empate si el porcentaje está entre **49,9 % y 50,1 %**, ambos incluidos. Fuera de ese intervalo gana el bot con mayor porcentaje. Se compara el valor exacto y se redondea solo al mostrarlo.

- **49,900001 %** y **50,099998 %** caen en el intervalo de empate.
- **501 puntos en 1.000 partidas** equivalen a **50,1 %** y dan empate.
- **502 puntos en 1.000 partidas** equivalen a **50,2 %** y dan victoria al bot que los obtuvo.

## Clasificación final

**Ganador.** Bot que ocupa el primer lugar por victorias de enfrentamiento en la ronda final. Si varios bots igualan en victorias, armar una minitabla solo con sus enfrentamientos directos en esa ronda y ordenar por las victorias en esa minitabla. Los bots que sigan igualados comparten posición, incluido el primer lugar.
