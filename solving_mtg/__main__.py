import argparse
from functools import partial
import json
from pathlib import Path
import sys
import time

from .engine import Engine, ROOT
from .league_engine import archived_engine, prepare_engine, select_engine
from .mcp import Server, serve
from .native_replay import NativeReplay
from .tournament import Tournament
from .viewer import DEFAULT_PORT, serve_viewer


FIXTURES = ROOT / "fixtures"


def load(path):
    return json.loads(path.read_text())


def print_json(value):
    print(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False))


def parser():
    result = argparse.ArgumentParser(description="Torneo local de bots de rulesets")
    result.add_argument("--run", type=Path, default=ROOT / "runs" / "demo")
    result.add_argument("--engine", type=Path, help="Ejecutable del motor para la corrida y sus replays")
    commands = result.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init")
    initial_roster = init.add_mutually_exclusive_group()
    initial_roster.add_argument("--decks", type=Path, help="Carga las listas desde un archivo JSON")
    initial_roster.add_argument("--empty", action="store_true", help="Empieza sin bots inscritos")
    init.add_argument("--name", help="Nombre del torneo local")
    init.add_argument("--matches", required=True, type=int)
    duration = init.add_mutually_exclusive_group()
    duration.add_argument("--practice-rounds", type=int,
                          help="Cantidad de rondas antes de la final. Cada ronda se inicia a mano.")
    duration.add_argument("--open-ended", action="store_true",
                          help="Liga local que permite agregar rondas hasta ejecutar finish.")
    init.add_argument("--open-archetypes", action="store_true")
    init.add_argument("--save-replays", action=argparse.BooleanOptionalAction,
                      help="Guarda cuadros Playmat durante cada juego. Por defecto en torneos con nombre o vacíos.")
    register = commands.add_parser("register-bot", help="Crea e inscribe un bot local antes de la primera ronda")
    register.add_argument("bot_id")
    register.add_argument("--name", required=True)
    register.add_argument("--archetype", required=True)
    register.add_argument("--deck", type=Path, required=True)
    publish = commands.add_parser("publish")
    publish.add_argument("round", type=int)
    publish.add_argument("bot")
    publish.add_argument("ruleset", type=Path)
    publish.add_argument("--deck", type=Path, help="Publica también un nuevo main y sideboard con esta versión")
    run = commands.add_parser("run-round")
    run.add_argument("round", type=int)
    run.add_argument("--workers", type=int, default=1)
    commands.add_parser("finish", help="Cierra la liga local abierta al terminar su última ronda")
    prepare = commands.add_parser("prepare-engine", help="Prueba y fija un motor para la siguiente ronda sin arrancarla")
    prepare.add_argument("round", type=int)
    prepare.add_argument("--previous-engine", type=Path, help="Binario exacto de la ronda anterior, si falta su copia")
    prepare.add_argument("--workers", type=int, default=4)
    prepare.add_argument("--rules-correction", help="Registra la corrección verificada y los cambios de jugadas o resultados entre revisiones")
    upload = commands.add_parser("upload-tournament", help="Publica resultados y replays del torneo local en Playmat")
    upload.add_argument("--server", default="https://mtg.eigen.cl")
    upload.add_argument("--dry-run", action="store_true", help="Verifica la exportación sin publicar ni iniciar sesión")
    upload.add_argument("--results-only", action="store_true", help="Publica el marcador y los resultados sin replays")
    upload.add_argument("--publish-strategy", action="store_true", help="Publica decks, rulesets y tasas agregadas por carta")
    tool = commands.add_parser("tool")
    tool.add_argument("name")
    tool.add_argument("arguments", default="{}", nargs="?")
    commands.add_parser("status")
    commands.add_parser("mcp")
    bench = commands.add_parser("benchmark")
    bench.add_argument("--games", type=int, default=24)
    viewer = commands.add_parser("viewer", help="Abre el servidor local de revisión de juegos")
    viewer.add_argument("--port", type=int, default=DEFAULT_PORT)
    viewer.add_argument("--replay-archive", type=Path, help="Abre un archivo .playmat-replay.zip en el visor nativo")
    return result


def benchmark(games, engine_factory=Engine):
    if not 1 <= games <= 1000:
        raise ValueError("El número de juegos debe estar entre 1 y 1000")
    decks = load(FIXTURES / "decks.json")
    rules = [load(FIXTURES / f"{bot}-v1.json") for bot in ("burn", "uw")]
    request = {"decks": [decks["burn"], decks["uw"]], "rulesets": rules,
               "archetypes": ["burn", "uw-control"], "open_archetypes": False,
               "prior_seen": [[], []], "turn_cap": 150}
    completed = 0
    incomplete = []
    with engine_factory() as engine:
        warmup = engine({**request, "seed": 76, "first": 0})
        if warmup.get("status") != "complete":
            raise ValueError(f"Falló el juego de calentamiento: {warmup.get('status')} {warmup.get('error', '')}")
        started = time.perf_counter()
        for index in range(games):
            outcome = engine({**request, "seed": 76 + index, "first": index % 2})
            completed += outcome.get("status") == "complete"
            if outcome.get("status") != "complete":
                incomplete.append({"seed": 76 + index, "status": outcome.get("status"),
                                   "turns": outcome.get("turns"), "error": outcome.get("error")})
        elapsed = time.perf_counter() - started
    return {"engine": "playmat-rust", "games": games, "completed": completed,
            "seconds": round(elapsed, 4), "completed_per_second": round(completed / elapsed, 2),
            "incomplete": incomplete}


def main():
    args = parser().parse_args()
    engine_factory = partial(Engine, args.engine) if args.engine else Engine
    try:
        if args.command == "benchmark":
            print_json(benchmark(args.games, engine_factory))
            return 0
        if args.command == "viewer":
            native_replay = None
            if args.engine:
                native_replay = NativeReplay(partial(engine_factory, timeout=120),
                                             archived_engine_factory=partial(archived_engine, Tournament(args.run),
                                                                             timeout=120))
            serve_viewer(args.run, port=args.port, replay_archive=args.replay_archive, native_replay=native_replay)
            return 0
        if args.command == "init":
            local = args.empty or args.name is not None or args.open_ended
            deck_path = args.decks or (None if local else FIXTURES / "decks.json")
            save_replays = local if args.save_replays is None else args.save_replays
            tournament = Tournament.create(args.run, decks=load(deck_path) if deck_path else None,
                                           name=args.name, matches_per_round=args.matches,
                                           open_archetypes=args.open_archetypes, engine_version=engine_factory().version(),
                                           save_replays=save_replays, practice_rounds=args.practice_rounds,
                                           open_ended=args.open_ended)
        else:
            tournament = Tournament(args.run)
        if args.command == "finish":
            print_json(tournament.finish())
            return 0
        if args.command == "prepare-engine":
            if args.engine is None:
                raise ValueError("Indica el binario nuevo con --engine antes de prepare-engine")
            print_json(prepare_engine(tournament, args.round, args.engine, previous_binary=args.previous_engine,
                                      workers=args.workers, correction=args.rules_correction))
            return 0
        selected_engine = partial(select_engine, tournament, args.engine, fallback=engine_factory)
        server = Server(tournament, selected_engine, archived_engine_factory=selected_engine)
        if args.command == "mcp":
            serve(server, sys.stdin, sys.stdout)
        elif args.command == "tool":
            print_json(server.call(args.name, json.loads(args.arguments)))
        elif args.command == "publish":
            revision = {"round_number": args.round, "bot_id": args.bot, "ruleset": load(args.ruleset)}
            if args.deck is not None:
                revision["deck"] = load(args.deck)
            print_json(server.call("submit_ruleset", revision))
        elif args.command == "register-bot":
            print_json(server.call("register_bot", {"bot_id": args.bot_id, "name": args.name,
                                                     "archetype": args.archetype, "deck": load(args.deck)}))
        elif args.command == "run-round":
            print_json(server.call("run_round", {"round_number": args.round, "workers": args.workers}))
        elif args.command == "upload-tournament":
            from .upload import upload_tournament
            from .upload_auth import browser_access_token
            print_json(upload_tournament(tournament, server=args.server, dry_run=args.dry_run,
                                         results_only=args.results_only, publish_strategy=args.publish_strategy,
                                         authorize=browser_access_token,
                                         progress=lambda status: print(json.dumps(status), file=sys.stderr, flush=True)))
        else:
            print_json(server.call("tournament_status", {}))
    except (ValueError, OSError, KeyError) as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
