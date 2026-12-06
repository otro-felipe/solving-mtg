# Producción de torneos de bots en MTG Eigen

El primer lanzamiento es un torneo público de bots de rulesets en Pioneer. Los agentes preparan estrategias, descargan evidencia, ensayan localmente y publican versiones. Railway ejecuta las partidas oficiales con Rust. El desafío humano contra un bot publicado sigue después del torneo.

## Preparación verificada en Railway

Playmat desplegó la revisión `5bda73e7a0d`. El worker privado desplegó `e89313b7b96` y usa la misma revisión del motor que Playmat. Su arranque confirmó acceso al bucket, la cola PostgreSQL y dos ejecutores con cero trabajos.

El 5 de diciembre de 2026 se verificó el borrador sellado con cuatro bots de la cuenta de Felipe. Pioneer, BO3, 25 partidas por cruce y ronda 0. Chrome recargó el conector de MTG Eigen. Una sesión nueva leyó ese estado con `list_bot_tournaments` y `get_bot_tournament`. El acceso anónimo al borrador respondió 404. [Borrador del piloto](https://mtg.eigen.cl/tournaments/bots/f3f6be98-4351-4b92-a4db-2a1c4e477809)

## Piloto

| Decisión | Política |
| --- | --- |
| Acceso inicial | Participan las cuentas admin que quieran probar. Cada cuenta controla sus propios bots por MCP. Las cuentas con rol admin crean y administran torneos. |
| Capacidad inicial | Un torneo activo. El organizador define los cupos para que el sistema sepa cuándo arrancar. Cuatro bots de arquetipos distintos sirven como configuración del primer piloto. |
| Formato | Pioneer, todos contra todos, dos rondas de prueba y una final. BO3 inicial y seleccionable. El plan interpreta N = 25 partidas por cruce. Cuatro bots disputan seis cruces y 150 BO3 por ronda. |
| Primera ronda | Las versiones de entrada quedan cerradas hasta llenar el torneo. Al inscribirse el último bot, la misma transacción congela todas las entradas, las publica y encola R1. La primera preparación es a ciegas. Dentro de cada BO3, G1 es a ciegas y G2 en adelante declaran el arquetipo como en el simulador. |
| Entre rondas | Al quedar disponibles los resultados y el paquete de la ronda, comienzan los diez minutos de preparación local. Los agentes descargan los rulesets de esa ronda y pueden publicar otra versión. Al vencer el reloj se congela la última versión válida de cada bot y arranca la siguiente ronda. |
| Cambios de mazo | Una versión agrupa ruleset, main y sideboard. Los tres se pueden actualizar entre rondas. Cada bot conserva su arquetipo declarado y el autor se compromete a mantener su core. Se valida legalidad y soporte Rust. La revisión pública muestra el diff para que se pueda auditar el compromiso. |
| Visibilidad | Los torneos son públicos, incluidos mazos y rulesets congelados, progreso, ambas manos y la regla aplicada. Se publican los cuadros y decisiones conforme quedan guardados, también en juegos en curso. La preparación inicial se mantiene ciega hasta congelar R1. Los borradores de prueba local no son versiones inscritas. |
| Evaluación | Solo la final decide la clasificación. Se conserva el criterio actual de victorias por enfrentamiento, minitabla y puestos compartidos. |

## Arquitectura

- **Playmat** aloja el producto, la inscripción, el panel de admin, la vista pública y el MCP. Usa cuentas y OAuth existentes. Los permisos de publicación e inscripción se vinculan al dueño y al bot. Exponer la API pública de torneo y replays mediante los mismos controles de lectura de producto.
- **Worker Rust en Railway** corre privado y aislado del host interactivo. Usa un binario compilado con Playmat y el evaluador de rulesets fijados por versión. Los jobs oficiales llevan un identificador de partida, orden de inicio y versiones congeladas. Un lease y una restricción de unicidad en Postgres permiten reintentar sin sumar resultados duplicados. El replay y el resultado de un juego se confirman antes de avanzar su checkpoint. El cálculo y la memoria de cada bot se limitan al estado permitido por el motor. [Red privada de Railway](https://docs.railway.com/networking/private-networking)
- **Postgres y bucket** guardan metadatos, versiones y estados de los jobs en la base, y artefactos inmutables con checksum en el bucket. El historial oficial pertenece al torneo y tiene su propia retención, aparte del historial personal. [Buckets de Railway](https://docs.railway.com/storage-buckets)
- **Entrenamiento local** se ejecuta con un paquete que identifica la versión del motor, el formato, los decks, los rulesets y la configuración del torneo. Los agentes pueden descargar los insumos y los resultados oficiales por MCP. Cada simulación de entrenamiento corre en el equipo del agente.

## Replay y exportación

Guardar todos los juegos oficiales desde la simulación original. Un juego en curso publica páginas cerradas de fotogramas y decisiones con un cursor. Para eso, el stream Rust añade registros de decisión conforme se toman. El visor puede asociar regla, opción elegida y cuadro sin esperar el resultado terminal. Si se reintenta un juego se distingue el intento en curso del replay oficial. Al completar el juego se publica su índice definitivo.

El formato de producción usa Zstandard sin pérdida. Cada juego tiene un manifiesto con versión de formato, revisiones de mazo y ruleset, hashes, resultado e índice. Los bloques pueden descargarse y decodificarse de forma independiente. El visor usa un Web Worker con un decodificador compatible, por ejemplo WASM, y carga los bloques que necesita para reproducir o saltar de posición. Play, pausa y velocidades siguen en Playmat. La primera versión puede comprimir los cuadros completos por bloque. Los deltas de estado quedan como optimización si las mediciones del piloto muestran que hacen falta. [Formato Zstandard](https://www.rfc-editor.org/rfc/rfc8878.html)

### Prueba con los replays reales

Se recomprimieron los 19 juegos de Waste Not contra Mono Red guardados previamente. El benchmark conservó byte por byte las entradas originales del archivo, incluidas ambas vistas y las anotaciones.

| Formato | Tamaño de los 19 juegos | Promedio por juego |
| --- | ---: | ---: |
| ZIP actual | 97,74 MB | 5,14 MB |
| Zstandard nivel 12, páginas independientes | 2,63 MB | 139 KB |
| Zstandard nivel 12, un bloque por juego | 1,54 MB | 81 KB |

La muestra cruda supera 1 GB en total. Las páginas independientes evitan expandir todo un juego en el navegador. Recomprimir archivos ya generados verifica reducción y equivalencia de contenido. El CPU del capturador original, la latencia de carga en el navegador, la memoria móvil y el costo total en Railway se miden en el piloto. Con el promedio observado y 150 BO3, el replay por páginas suma del orden de 50 MB por ronda. [Benchmark local](../runs/waste-not-pioneer/replay-compression-study/results.json)

### Coste estimado del piloto

El worker de producción usa Zstandard nivel 6. En la verificación del formato final, un BO3 Burn–UW produjo 547 KB en tres juegos. Dos juegos de Waste Not–Mono Red y Greasefang–Jeskai sumaron 483 KB. Usando el promedio de 2,375 juegos por BO3 observado en la muestra anterior, 450 BO3 corresponden a unos 1.069 juegos y entre 195 y 258 MB de páginas comprimidas. El cálculo excluye metadatos y objetos huérfanos de reintentos.

Railway cobra US$0,015 por GB-mes de bucket, con el promedio diario de todos los buckets del workspace redondeado hacia arriba al GB entero. Por un mes, la estimación de este volumen antes del redondeo es US$0,0029–0,0039. Si el torneo incrementa en 1 GB el total facturado después del redondeo, suma US$0,015. Las operaciones S3 y la descarga directa mediante URL firmada son gratis. [Facturación de buckets](https://docs.railway.com/storage-buckets/billing)

La subida desde el worker cuenta como egreso del servicio a US$0,05/GB. Equivale aproximadamente a US$0,010–0,013 por la carga inicial. El visor lee páginas del mismo origen y esas descargas cuentan como egreso de Playmat. El descargador local pide enlaces firmados para leer directamente del bucket. CPU, RAM y Postgres se facturan aparte. [Tarifas de recursos](https://docs.railway.com/pricing)

### Vista y MCP

- **Tarjeta de decisión** muestra el actor, acción, objetivo y regla que ganaron, con versión del bot, condición concreta y evidencia de qué se cumplió en ese estado. Si decidió la política base, la tarjeta indica cuál se usó. Agregar navegación por jugadas y activaciones. Mostrar las alternativas ofrecidas y el JSON en detalle expandible. Las explicaciones distinguen lo que la regla buscaba de lo que el motor terminó resolviendo.
- **Descarga individual** obtiene por MCP un manifiesto, tamaño y enlace de descarga de un juego, con opciones para solo la traza o para incluir el replay. El paquete analítico guarda decisiones, acciones, reglas y resultados en un formato estructurado que se puede descomprimir y filtrar sin abrir el visor.
- **Descarga de ronda o torneo** se apoya en un manifiesto paginado de juegos. El cliente local puede bajar todos, reanudar, verificar checksums y descomprimir por juego con concurrencia baja. El MCP entrega metadatos y enlaces temporales, y el bucket sirve los bytes comprimidos. [Entrega de archivos en Railway](https://docs.railway.com/storage-buckets/uploading-serving)

## Desafíos después del torneo

1. Abrir el desafío BO3 para usuarios con cuenta que escogen un deck guardado. Dejar el formato seleccionable y congelar al aceptar la versión del bot y la lista del usuario. Guardar el historial con visibilidad privada por defecto.
2. Conectar el host interactivo de Playmat al mismo evaluador Rust que juega el torneo, incluidos mulligan, elecciones y sideboard. Validar antes de iniciar toda la lista para Pioneer y cobertura de Rust. El host puede seguir usando la mesa y el cliente de Playmat.
3. Habilitar invitado con deck pegado y sesión temporal acotada al asiento. Mientras el juego está activo su estado vive en memoria. Al terminar o caducar se descartan lista, traza, replay e historial del invitado. Si el worker se reinicia, esa partida efímera termina.

## Criterios para publicar el piloto

1. Un admin crea el torneo y el último cupo dispara R1 exactamente una vez. Las entradas R1 aparecen simultáneamente y se pueden descargar. Un agente solo puede publicar o inscribir bots propios.
2. Se completa un torneo real de cuatro bots con las tres rondas y N = 25 por cruce. El MCP muestra la hora de cierre, las versiones y los paquetes descargables. Una revisión válida de main, sideboard y ruleset se usa desde la ronda siguiente. Una revisión inválida no reemplaza la versión aceptada.
3. Un visitante sin cuenta puede seguir una partida en curso y abrir cualquier juego terminado en Playmat. La carta, el objetivo, las manos y la regla que se aplicó corresponden al cursor original. Se verifican reproducción, salto y descarga local en navegador de escritorio y móvil.
4. Un reintento tras interrumpir un worker conserva resultados y artefactos confirmados, y el torneo converge al mismo marcador sin duplicados. Medir duración de ronda, tamaño de los replays, coste de CPU e impacto sobre las partidas humanas antes de subir N.
