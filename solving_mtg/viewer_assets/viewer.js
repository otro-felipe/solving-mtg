"use strict";
const el = (id) => document.getElementById(id);
const name = (bot) =>
  ({ burn: "Burn", uw: "UW Control" })[bot] || bot || "Empate";
const set = (id, text) => {
  el(id).textContent = text ?? "";
};
const stage = { practice: "Prueba", final: "Final" };
const steps = {
  PREGAME: "Mulligan",
  UPKEEP: "Mantenimiento",
  DRAW: "Robo",
  PRECOMBAT_MAIN: "Primera fase principal",
  POSTCOMBAT_MAIN: "Segunda fase principal",
  BEGIN_COMBAT: "Inicio del combate",
  DECLARE_ATTACKERS: "Atacantes",
  DECLARE_BLOCKERS: "Bloqueadores",
  COMBAT_DAMAGE: "Daño de combate",
  END_COMBAT: "Fin del combate",
  END_TURN: "Paso final",
  CLEANUP: "Limpieza",
};
const kinds = {
  priority: "Prioridad",
  target: "Objetivo",
  mulligan: "Mulligan",
  bottom: "Al fondo",
  mana: "Pago de maná",
  cards: "Elegir cartas",
  mode: "Modo",
  ability: "Habilidad",
  attackers: "Ataque",
  blockers: "Bloqueo",
  yes_no: "Elección",
  choice: "Elección",
};
const answers = {
  pass: "Pasar",
  done: "Terminar",
  keep: "Conservar mano",
  mulligan: "Tomar mulligan",
  decline: "Declinar",
};
const cardType = {
  land: "Tierra",
  creature: "Criatura",
  artifact: "Artefacto",
  enchantment: "Encantamiento",
  planeswalker: "Planeswalker",
  instant: "Instantáneo",
  sorcery: "Conjuro",
  battle: "Batalla",
};
const loc = new URLSearchParams(location.search);
let games = [],
  current = null,
  position = 0,
  generation = 0,
  controller;
function options(select, values, selected) {
  select.replaceChildren(
    ...values.map(
      ([value, label]) =>
        new Option(label, value, false, String(value) === String(selected)),
    ),
  );
}
function status(message) {
  set("status", message);
  el("status").hidden = !message;
}
async function get(url, signal) {
  const response = await fetch(url, { signal });
  if (!response.ok) throw new Error("No se pudieron cargar los registros.");
  return response.json();
}
function textChoice(option) {
  if (!option) return "Sin respuesta registrada";
  if (option.card) return option.card;
  if (option.player)
    return option.player === "opponent" ? "Jugador rival" : "Jugador propio";
  if (answers[option.type]) return answers[option.type];
  if (option.type === "boolean") return option.value ? "Sí" : "No";
  if (option.value !== undefined && option.value !== "")
    return String(option.value);
  if (option.index !== undefined) return `Opción ${option.index + 1}`;
  return kinds[option.type] || option.type || "Elección";
}
function showCards(id, cards, empty) {
  const target = el(id);
  target.replaceChildren();
  if (!cards.length) {
    const message = document.createElement("p");
    message.className = "empty";
    message.textContent = empty;
    target.append(message);
    return;
  }
  for (const value of cards) {
    const card = typeof value === "string" ? { card: value } : value;
    const tile = document.createElement("div");
    const types = card.types || [];
    tile.className = [
      "card",
      card.tapped ? "tapped" : "",
      types.includes("land")
        ? "land"
        : types.includes("creature")
          ? "creature"
          : "",
    ]
      .filter(Boolean)
      .join(" ");
    const title = document.createElement("span");
    title.textContent = card.card || "Carta sin identificar";
    tile.append(title);
    const hint = [
      ...types.map((type) => cardType[type] || type),
      ...(card.tapped ? ["Girado"] : []),
    ];
    if (hint.length) {
      const detail = document.createElement("small");
      detail.textContent = hint.join(" · ");
      tile.append(detail);
    }
    target.append(tile);
  }
}
function render() {
  if (!current?.decisions?.length) return;
  const list = current.decisions,
    frame = list[position],
    observation = frame.observation || {};
  const seat = el("seat").value,
    opponent = current.game.bots.find((bot) => bot !== seat);
  set(
    "result",
    current.game.winner
      ? `Ganó ${name(current.game.winner)} · ${current.game.turns} turnos`
      : "Empate",
  );
  set("step", `${position + 1} / ${list.length}`);
  el("position").max = list.length - 1;
  el("position").value = position;
  el("previous").disabled = position === 0;
  el("next").disabled = position === list.length - 1;
  el("turn").value = String(frame.turn);
  set("opponent", name(opponent));
  set("self", name(seat));
  set(
    "opp-life",
    observation.opponent_life === undefined
      ? "—"
      : `${observation.opponent_life} vidas`,
  );
  set(
    "own-life",
    observation.own_life === undefined ? "—" : `${observation.own_life} vidas`,
  );
  const battlefield = observation.battlefield || [];
  showCards(
    "opp-board",
    battlefield.filter((card) => card.controller === "opponent"),
    "Mesa vacía",
  );
  showCards(
    "own-board",
    battlefield.filter((card) => card.controller === "self"),
    "Mesa vacía",
  );
  showCards("hand", observation.own_hand || [], "Sin cartas visibles");
  showCards("stack", observation.stack || [], "Pila vacía");
  set(
    "phase",
    `Turno ${frame.turn} · ${steps[frame.step] || frame.step || "Decisión"} · ${kinds[frame.decision] || frame.decision}`,
  );
  set("choice", textChoice(frame.chosen));
  set(
    "rule",
    [
      frame.rule_id
        ? `Regla · ${frame.rule_id}`
        : frame.fallback
          ? "Política base"
          : "",
      ...(frame.excluded_by || []).map((id) => `Exclusión · ${id}`),
    ]
      .filter(Boolean)
      .join(" · "),
  );
  el("choices").replaceChildren(
    ...(frame.options || []).map((option) => {
      const li = document.createElement("li");
      li.textContent = textChoice(option);
      return li;
    }),
  );
  const params = new URLSearchParams({
    round: el("round").value,
    id: current.game.id,
    bot: seat,
    decision: String(frame.id),
  });
  history.replaceState(null, "", `?${params}`);
}
function move(index) {
  if (!current?.decisions?.length) return;
  position = Math.min(Math.max(index, 0), current.decisions.length - 1);
  render();
}
async function loadGame(requestedDecision) {
  const token = ++generation;
  controller?.abort();
  controller = new AbortController();
  el("review").hidden = true;
  el("playmat-link").hidden = true;
  set("result", "");
  status("Cargando decisiones…");
  try {
    const query = new URLSearchParams({
      round: el("round").value,
      id: el("game").value,
      bot: el("seat").value,
    });
    const evidence = await get(`/api/game?${query}`, controller.signal);
    if (token !== generation) return;
    current = evidence;
    const playmat = new URL(`/replay/${encodeURIComponent(current.game.id)}`, "http://127.0.0.1:8767");
    playmat.search = new URLSearchParams({ round: el("round").value, frame: "0" });
    el("playmat-link").href = playmat.href;
    el("playmat-link").hidden = false;
    if (!current.decisions?.length) {
      status("Este juego no tiene decisiones registradas.");
      return;
    }
    const selected = current.decisions.findIndex(
      (frame) => String(frame.id) === String(requestedDecision),
    );
    const inPlay = current.decisions.findIndex(
      (frame) =>
        frame.turn >= 2 && (frame.observation?.battlefield?.length || 0) >= 2,
    );
    position = selected >= 0 ? selected : Math.max(inPlay, 0);
    options(
      el("turn"),
      [...new Set(current.decisions.map((frame) => frame.turn))].map((turn) => [
        turn,
        `Turno ${turn}`,
      ]),
    );
    set(
      "opening",
      `Primeras siete · ${(current.hand?.initial_7 || []).join(", ") || "Sin datos registrados"}`,
    );
    const swaps = current.sideboard_changes;
    const describe = (group) =>
      Object.entries(group || {})
        .map(([card, count]) => `${count} ${card}`)
        .join(", ");
    set(
      "sideboard",
      swaps &&
        (Object.keys(swaps.in || {}).length ||
          Object.keys(swaps.out || {}).length)
        ? `Entraron: ${describe(swaps.in)}. Salieron: ${describe(swaps.out)}.`
        : "Sin cambios de sideboard registrados.",
    );
    status("");
    el("review").hidden = false;
    render();
  } catch (error) {
    if (token === generation && error.name !== "AbortError")
      status(error.message);
  }
}
function setSeats(preferred) {
  const game = games.find((item) => item.id === el("game").value);
  options(
    el("seat"),
    (game?.bots || []).map((bot) => [bot, name(bot)]),
    preferred,
  );
}
function setGames(preferred) {
  const rows = games.filter((game) => String(game.round) === el("round").value);
  options(
    el("game"),
    rows.map((game) => [
      game.id,
      `Partida ${game.match_id.match(/-m(\d+)$/)?.[1] || game.match_id} · G${game.game_number} · ${name(game.winner)}`,
    ]),
    preferred,
  );
}
el("round").onchange = () => {
  const seat = el("seat").value;
  setGames();
  setSeats(seat);
  loadGame();
};
el("game").onchange = () => {
  const seat = el("seat").value;
  setSeats(seat);
  loadGame();
};
el("seat").onchange = () => loadGame();
el("previous").onclick = () => move(position - 1);
el("next").onclick = () => move(position + 1);
el("position").oninput = () => move(Number(el("position").value));
el("turn").onchange = () =>
  move(
    current.decisions.findIndex(
      (frame) => String(frame.turn) === el("turn").value,
    ),
  );
document.addEventListener("keydown", (event) => {
  if (
    event.target.closest("select,input,button,summary") ||
    !current ||
    el("review").hidden
  )
    return;
  if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
    event.preventDefault();
    move(position + (event.key === "ArrowLeft" ? -1 : 1));
  }
});
async function start() {
  status("Cargando el torneo…");
  try {
    ({ games } = await get("/api/games"));
    if (!games.length) {
      status("Todavía no hay juegos de rondas cerradas.");
      return;
    }
    set("title", games[0].bots.map(name).join(" vs. "));
    const rounds = new Map(games.map((game) => [game.round, game.stage]));
    options(
      el("round"),
      [...rounds]
        .sort(([a], [b]) => b - a)
        .map(([round, label]) => [
          round,
          label === "final" ? "Final" : `${stage[label] || "Ronda"} ${round}`,
        ]),
      loc.get("round"),
    );
    setGames(loc.get("id"));
    setSeats(loc.get("bot"));
    await loadGame(loc.get("decision"));
  } catch (error) {
    status(error.message);
  }
}
start();
