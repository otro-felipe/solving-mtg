export function replayPath({ gameId, round, frame = 0 }) {
  const query = new URLSearchParams({ round: String(round), frame: String(frame) });
  return `/replay/${encodeURIComponent(gameId)}?${query}`;
}

export function replaySelection(gameId, query) {
  const search = new URLSearchParams(query);
  const roundNumber = search.get('round');
  const round = Number(roundNumber);
  if (!gameId || !/^[1-9][0-9]*$/.test(roundNumber ?? '') || !Number.isSafeInteger(round)) return null;
  const frame = Number(search.get('frame'));
  return { gameId, round, frame: Number.isSafeInteger(frame) && frame >= 0 ? frame : 0 };
}

export async function nativeReplayPage({ gameId, round }, start, limit, load = fetch) {
  const query = new URLSearchParams({ round: String(round), id: gameId, start: String(start), limit: String(limit) });
  const response = await load(`/api/native-replay?${query}`, { cache: 'no-store' });
  if (response.status === 404) return null;
  if (!response.ok) throw new Error('No se pudo cargar el replay local.');
  const page = await response.json();
  if (!page?.info || !Array.isArray(page.events) || !Number.isSafeInteger(page.total)
    || page.total < 1 || page.start !== start || page.events.length > limit
    || start + page.events.length > page.total || (start < page.total && page.events.length === 0)) {
    throw new Error('El servidor no devolvió una página válida del replay.');
  }
  if (page.info.perspective !== 'evaluator') throw new Error('Este replay no tiene datos de evaluador.');
  return page;
}

/** Associate decision evidence with the same cursor the native replay assigns each frame. */
export function rulesByCursor(page) {
  return new Map(page.events.flatMap((event, offset) =>
    event.view && event.decision ? [[event.cursor ?? page.start + offset, replayDecision(event)]] : []));
}

export function decisionNeighbors(frames, page) {
  const next = [...frames];
  for (const [offset, event] of page.events.entries()) {
    if (event.view) next.push({ cursor: event.cursor ?? page.start + offset, decision: Boolean(event.decision) });
  }
  return {
    frames: next,
    around(cursor) {
      let before;
      for (const [index, frame] of next.entries()) {
        if (!frame.decision) continue;
        if (frame.cursor < cursor) before = { cursor: frame.cursor, index };
        if (frame.cursor > cursor) return { before, after: { cursor: frame.cursor, index } };
      }
      return { before, after: undefined };
    },
  };
}

export function handsByPlayer(view) {
  return Object.fromEntries((view?.players ?? []).flatMap(({ name, playerId }) => {
    const hand = view?.watchedHands?.[playerId] ?? view?.watchedHands?.[name];
    return playerId && hand ? [[playerId, hand]] : [];
  }));
}

export function visibleChanges(changes) {
  return [
    ...(changes?.added ?? []).map((item) => ({ kind: 'added', item })),
    ...(changes?.removed ?? []).map((item) => ({ kind: 'removed', item })),
    ...(changes?.changed ?? []).map(({ before, after }) => ({ kind: 'changed', item: after, before })),
    ...(changes?.reordered ? [{ kind: 'reordered' }] : []),
  ];
}

const BOT_NAMES = new Map([
  ['burn', 'Burn'], ['uw', 'UW Control'], ['waste-not', 'Mono-Black Waste Not'],
  ['mono-red', 'Mono Red Aggro'], ['greasefang', 'Greasefang'], ['jeskai-control', 'Jeskai Control'],
]);

export function botName(bot) {
  return BOT_NAMES.get(bot) ?? bot;
}
import { replayDecision } from './decision.mjs';

