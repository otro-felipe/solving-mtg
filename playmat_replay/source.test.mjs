import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  decisionNeighbors, handsByPlayer, nativeReplayPage, replayPath, replaySelection, rulesByCursor, visibleChanges,
} from './source.mjs';

const selection = { gameId: 'r3-c1-m1-g1', round: 3, bot: 'burn' };

test('six-round leagues keep addressable final replay frames', () => {
  assert.deepEqual(replaySelection('r6-c1-m1-g1', '?round=6&frame=20'), {
    gameId: 'r6-c1-m1-g1', round: 6, frame: 20,
  });
});

test('[SOL-LEAGUE-AC-003] replay links handle rounds appended after round six', () => {
  const link = replayPath({ gameId: 'r7-c1-m1-g1', round: 7, frame: 25 });
  assert.equal(link, '/replay/r7-c1-m1-g1?round=7&frame=25');
  assert.deepEqual(replaySelection('r7-c1-m1-g1', link.split('?')[1]), {
    gameId: 'r7-c1-m1-g1', round: 7, frame: 25,
  });
  for (const invalid of ['', '0', '-1', '7e0', '7.0', '9007199254740993']) {
    assert.equal(replaySelection('r7-c1-m1-g1', `?round=${invalid}`), null);
  }
});

test('evaluator links preserve the legacy frame without a seat scope', () => {
  assert.equal(replayPath(selection), '/replay/r3-c1-m1-g1?round=3&frame=0');
  const old = replaySelection('r3-c1-m14-g2', '?round=3&bot=burn&frame=244');
  assert.deepEqual(old, { gameId: 'r3-c1-m14-g2', round: 3, frame: 244 });
  assert.equal(replayPath(old), '/replay/r3-c1-m14-g2?round=3&frame=244');
});

test('native fetch forwards paging without forwarding a legacy bot', async () => {
  const page = { info: { perspective: 'evaluator' }, start: 40, total: 41, events: [{ t: 500, view: { turn: 2 } }] };
  const result = await nativeReplayPage(selection, 40, 40, async (url, options) => {
    const target = new URL(url, 'http://127.0.0.1:8767');
    assert.equal(target.pathname, '/api/native-replay');
    assert.deepEqual(Object.fromEntries(target.searchParams), {
      round: '3', id: 'r3-c1-m1-g1', start: '40', limit: '40',
    });
    assert.equal(options.cache, 'no-store');
    return new Response(JSON.stringify(page), { status: 200 });
  });
  assert.deepEqual(result, page);
});

test('native API distinguishes missing games, invalid pages and seat-limited archives', async () => {
  assert.equal(await nativeReplayPage(selection, 0, 40, async () => new Response('{}', { status: 404 })), null);
  await assert.rejects(nativeReplayPage(selection, 0, 40, async () => new Response('{}', { status: 500 })), /replay/);
  const respond = async (body) => new Response(JSON.stringify(body), { status: 200 });
  await assert.rejects(nativeReplayPage(selection, 0, 40, () => respond({ total: 1, start: 0, events: [] })), /replay/);
  await assert.rejects(nativeReplayPage(selection, 0, 40, () => respond({
    info: { viewerName: 'uw' }, total: 1, start: 0, events: [{ view: { turn: 1 } }],
  })), /evaluador/);
});

test('rule evidence follows native event cursors, ignoring log-only events', () => {
  const decisions = rulesByCursor({ start: 40, events: [
    { log: { message: 'A log line' }, decision: { title: 'Ignore me' } },
    { view: { turn: 4 }, decision: { rule_id: 'burst', title: 'Burst Lightning' } },
    { cursor: 85, view: { turn: 5 }, decision: { title: 'Play a land' } },
  ] });
  assert.deepEqual([...decisions], [
    [41, { rule_id: 'burst', title: 'Burst Lightning' }], [85, { title: 'Play a land' }],
  ]);
});

test('decision navigation uses rendered frame indexes across pages and either actor', () => {
  const first = decisionNeighbors([], { start: 0, events: [
    { view: { turn: 0 } },
    { log: { message: 'log line' } },
    { view: { turn: 1 }, decision: { actor: 'uw', selected: 'A.I.M. Labs' } },
  ] });
  const combined = decisionNeighbors(first.frames, { start: 3, events: [
    { cursor: 30, view: { turn: 1 } },
    { cursor: 31, view: { turn: 1 }, decision: { actor: 'burn', selected: 'Lanzar una criatura' } },
  ] });
  assert.deepEqual(combined.around(30), { before: { cursor: 2, index: 1 }, after: { cursor: 31, index: 3 } });
  assert.deepEqual(combined.around(31), { before: { cursor: 2, index: 1 }, after: undefined });
});

test('native hand adapter preserves both recorded hands and handles name or player ID keys', () => {
  const alice = { a: { id: 'a', name: 'Mountain' } };
  const bob = { b: { id: 'b', name: 'Island' } };
  assert.deepEqual(handsByPlayer({ players: [{ playerId: 'one', name: 'burn' }, { playerId: 'two', name: 'uw' }],
    watchedHands: { one: alice, uw: bob } }), { one: alice, two: bob });
  assert.deepEqual(handsByPlayer({ players: [{ playerId: 'one', name: 'burn' }], watchedHands: {} }), {});
});

test('tournament changes include additions, removals, revisions and order-only changes', () => {
  const initial = { id: 'hold', title: 'Reserve removal' };
  const updated = { ...initial, priority: 110 };
  assert.deepEqual(visibleChanges({ added: [{ id: 'new' }], removed: [{ id: 'old' }],
    changed: [{ before: initial, after: updated }], reordered: true }), [
    { kind: 'added', item: { id: 'new' } }, { kind: 'removed', item: { id: 'old' } },
    { kind: 'changed', item: updated, before: initial }, { kind: 'reordered' },
  ]);
  assert.deepEqual(visibleChanges({ added: [], removed: [], changed: [], reordered: false }), []);
});
