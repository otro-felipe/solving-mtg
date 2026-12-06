import assert from 'node:assert/strict';
import test from 'node:test';
import { displayArchetype, decisionArchetypes, publicBattlefieldColors } from './archetype.mjs';

test('historical Greasefang aliases have one Pioneer archetype name and the same colors', () => {
  for (const alias of ['Grease Fang', 'grease-fang', 'Greasefang', 'Greasefang Parhelion', 'greasefang_parhelion']) {
    assert.deepEqual(displayArchetype(alias), { name: 'Greasefang Parhelion', colors: 'WB' }, alias);
  }
});

test('known deck colors refine generic Greasefang and explicit splashes keep their names', () => {
  assert.deepEqual(displayArchetype('Grease Fang', ['G', 'B', 'W']), { name: 'Abzan Greasefang', colors: 'WBG' });
  assert.deepEqual(displayArchetype('Greasefang', 'BUW'), { name: 'Esper Greasefang', colors: 'WUB' });
  assert.deepEqual(displayArchetype('Abzan Greasefang'), { name: 'Abzan Greasefang', colors: 'WBG' });
  assert.deepEqual(displayArchetype('Esper Grease-Fang', 'WBG'), { name: 'Esper Greasefang', colors: 'WUB' });
  assert.deepEqual(displayArchetype('Greasefang', 'G'), { name: 'Abzan Greasefang', colors: 'WBG' });
  assert.deepEqual(displayArchetype('Greasefang', 'UG'), { name: 'Greasefang Parhelion', colors: 'WB' });
});

test('replay uses the frozen archetype to style a custom bot name and to refine an already-known rival', () => {
  const rulesets = [
    { bot: 'test-15', name: 'Rat Lab', archetype: 'grease-fang', version: 'v1' },
    { bot: 'test-3', name: 'Sparring Lab', archetype: 'mono-red', version: 'v1' },
  ];
  const colors = { 'test-15': ['W', 'B', 'G'], 'test-3': ['R'] };
  assert.deepEqual(decisionArchetypes({ actor: 'test-15', opponent_profile: 'mono red' }, rulesets, colors), {
    actor: { name: 'Abzan Greasefang', colors: 'WBG' }, opponent: { name: 'Mono-Red Aggro', colors: 'R' },
  });
  assert.deepEqual(decisionArchetypes({ actor: 'test-3', opponent_profile: { archetype: 'Grease Fang', basis: 'inferred' } }, rulesets, colors), {
    actor: { name: 'Mono-Red Aggro', colors: 'R' }, opponent: { name: 'Abzan Greasefang', colors: 'WBG' },
  });
  assert.equal(decisionArchetypes({ actor: 'test-3', opponent_profile: { basis: 'unknown' } }, rulesets, colors).opponent, undefined);
  assert.deepEqual(rulesets[0], { bot: 'test-15', name: 'Rat Lab', archetype: 'grease-fang', version: 'v1' });
});

test('preserves unknown labels and distinguishes Mono-Red Burn from Aggro', () => {
  assert.deepEqual(displayArchetype('Goblin Experiment'), { name: 'Goblin Experiment', colors: '' });
  assert.deepEqual(displayArchetype('burn'), { name: 'Mono-Red Burn', colors: 'R' });
  assert.deepEqual(displayArchetype('mono-red'), { name: 'Mono-Red Aggro', colors: 'R' });
  assert.deepEqual(displayArchetype('UW Control'), { name: 'Azorius Control', colors: 'WU' });
  for (const alias of ['Mono Black Waste Not', 'waste-not', 'mono-black-waste-not']) {
    assert.deepEqual(displayArchetype(alias), { name: 'Mono-Black Waste Not', colors: 'B' });
  }
});

test('splash evidence uses the printed characteristics of visible, owned battlefield cards', () => {
  const view = { players: [{ name: 'greasefang', playerId: 'seat-2', battlefield: {
    land: { ownerId: 'seat-2', cardTypes: ['LAND'], originalColorIdentity: '{B}{G}' },
    pilot: { ownerId: 'seat-2', manaCostLeftStr: ['{1}', '{W}', '{B}'] },
    stolen: { ownerId: 'seat-1', manaCostLeftStr: ['{U}'] },
    token: { ownerId: 'seat-2', isToken: true, manaCostLeftStr: ['{R}'] },
    hidden: { ownerId: 'seat-2', faceDown: true, manaCostLeftStr: ['{U}'] },
    hybrid: { ownerId: 'seat-2', manaCostLeftStr: ['{U/B}'] },
  } }] };
  assert.deepEqual(publicBattlefieldColors(view), { greasefang: 'WBG' });
  assert.deepEqual(publicBattlefieldColors({ players: [] }), {});
});
