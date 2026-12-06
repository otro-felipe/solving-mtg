# Solving MTG

Simula torneos locales de Magic: The Gathering con bots que siguen reglas editables en JSON. Puedes comparar cambios de estrategia y revisar qué regla aplicó el bot en cada jugada.

## Instalar

Necesitas Git con `sparse-checkout`, Python 3.11 o superior y Docker activo. La CLI usa la biblioteca estándar de Python. Docker compila y ejecuta el motor de Playmat.

```sh
git clone https://github.com/otro-felipe/solving-mtg.git
cd solving-mtg

git init .build/playmat
git -C .build/playmat remote add origin https://github.com/otro-felipe/playmat.git
git -C .build/playmat sparse-checkout set rust
git -C .build/playmat fetch --depth=1 --filter=blob:none origin 4f05857d4e2fcb73baab2acab888f1e1885e6b80
git -C .build/playmat checkout --detach FETCH_HEAD
sh scripts/build-engine.sh .build/playmat
```

La revisión fija de Playmat permite reproducir las partidas con el mismo motor. El script ejecuta las pruebas de Rust y genera `.build/solving-engine`.

## Jugar una ronda de prueba

Desde la raíz del repositorio, inicializa una corrida con dos partidas al mejor de tres y publica las reglas de los dos mazos Pioneer incluidos.

```sh
python3 -m solving_mtg --run runs/demo init --matches 2
python3 -m solving_mtg --run runs/demo publish 1 burn fixtures/burn-v1.json
python3 -m solving_mtg --run runs/demo publish 1 uw fixtures/uw-v1.json
python3 -m solving_mtg --run runs/demo run-round 1 --workers 1
python3 -m solving_mtg --run runs/demo status
```

El último comando muestra el estado de la ronda y su marcador. Usa otra ruta bajo `runs/` para empezar una corrida nueva.

Para revisar las jugadas, ejecuta `python3 -m solving_mtg --run runs/demo viewer` y abre el [visor local](http://127.0.0.1:8766). Para conectar un agente al MCP local, usa `python3 -m solving_mtg --run runs/demo mcp` como comando del servidor `stdio`, con la raíz del repo como directorio de trabajo.

Consulta la [guía de torneos locales](docs/local-tournaments.md) para registrar bots propios, guardar replays y publicar resultados en Playmat.

## Liga local abierta

Inicia el torneo con `init --open-ended --empty --name "Liga Pioneer" --matches 25`. Después de registrar los bots y publicar sus reglas de arranque, ejecuta `run-round 1`. `status` muestra `next_round` y la clasificación de la última ronda cerrada. Antes de ejecutar la siguiente, publica solo las versiones nuevas. Las demás estrategias pasan a esa ronda con sus listas congeladas.

El visor local se entera de cada ronda cerrada al actualizar. Con el visor de Python en el puerto 8766, ejecuta `node playmat_replay/start.mjs` para abrir el [torneo y el evaluador nativo](http://127.0.0.1:8767/tournament). La página de torneo ordena primero la ronda más reciente.

El comando `finish` cierra la liga después de la última ronda terminada y conserva sus resultados y replays. La [spec de liga local](docs/specs/local-tournament/open-ended-league.md) describe el formato y su cobertura.
