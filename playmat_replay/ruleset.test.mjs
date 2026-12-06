import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { rulesetCardNames, rulesetSections, rulesetTextParts } from './ruleset.mjs';

function fixture(name) {
  return JSON.parse(readFileSync(new URL(`../fixtures/${name}.json`, import.meta.url), 'utf8'));
}

test('the tournament rulesets expose setup, general play and explicit matchups', () => {
  const burn = fixture('burn-v2');
  const sections = rulesetSections(burn);
  assert.deepEqual(sections.mulligan.map((rule) => rule.id), ['keep-pressure']);
  assert.deepEqual(sections.general.map((rule) => rule.id), ['strike-lethal', 'fire-lethal', 'strike-at-face', 'burst-at-end']);
  assert.deepEqual(sections.matchup.map((rule) => rule.id), ['finish-through-fish']);
  assert.deepEqual(sections.profiles, burn.profiles);
  assert.deepEqual(sections.sideboard, burn.sideboard);

  const uw = rulesetSections(fixture('uw-v2'));
  assert.equal(uw.general.length, 6);
  assert.equal(uw.matchup.length, 0);
  assert.equal(uw.profiles[0].id, 'burn');
  assert.equal(uw.sideboard[0].in['Knockout Blow'], 2);
});

test('nested archetype or named-card evidence indicates matchup scope without moving mulligan decisions', () => {
  const combo = { any: [{ opponent_is_archetype: 'greasefang' }, { not: { opponent_is_archetype: 'burn' } }] };
  const prepared = { id: 'keep-vs-combo', decision: 'bottom', when: combo };
  const react = { id: 'react-vs-combo', decision: 'target', when: { all: [combo, { opponent_is_archetype: 'greasefang' }] } };
  const evidence = { id: 'respond-to-evidence', decision: 'priority', when: { any: [{ opponent_has_revealed: { card: 'Parhelion II' } }] } };
  const unscoped = { id: 'general-use', decision: 'priority', when: { opponent_has_played: { type: 'Creature' } } };
  const sections = rulesetSections({ rules: [prepared, react, evidence, unscoped] });
  assert.deepEqual(sections.mulligan, [prepared]);
  assert.deepEqual(sections.matchup, [react, evidence]);
  assert.deepEqual(sections.general, [unscoped]);
  assert.deepEqual(sections.sideboard, []);
  assert.deepEqual(sections.profiles, []);
});

test('frozen rule text links known full card names and preserves the original wording', () => {
  const cards = rulesetCardNames(fixture('burn-v2'));
  assert.ok(cards.includes('Monastery Swiftspear'));
  assert.ok(cards.includes('Fish Token'));
  assert.ok(cards.includes('No More Lies'));
  assert.ok(cards.includes('Roiling Vortex'));
  assert.ok(!cards.includes('uw-control'));
  assert.deepEqual(rulesetCardNames({ sideboard: [{ when: { opponent_has_played: ['Hall of Storm Giants'] } }] }),
    ['Hall of Storm Giants']);
  assert.deepEqual(rulesetTextParts('Cerrar con lightning strike, Lightning Strike.', cards), [
    { text: 'Cerrar con ' }, { text: 'lightning strike', card: 'Lightning Strike' },
    { text: ', ' }, { text: 'Lightning Strike', card: 'Lightning Strike' }, { text: '.' },
  ]);
  assert.deepEqual(rulesetTextParts('Get Lostness. Get Lost.', ['Lost', 'Get Lost']), [
    { text: 'Get Lostness. ' }, { text: 'Get Lost', card: 'Get Lost' }, { text: '.' },
  ]);
});

test('[SOL-LEAGUE-AC-005] frozen groups preserve order and reference their cards', () => {
  const data = { card_groups: { 'dual-lands': ['Temple Garden', 'Brushland'], basics: ['Forest'] } };
  assert.deepEqual(rulesetSections(data).groups, [
    { id: 'dual-lands', cards: ['Temple Garden', 'Brushland'] }, { id: 'basics', cards: ['Forest'] },
  ]);
  assert.deepEqual(rulesetCardNames(data), ['Temple Garden', 'Brushland', 'Forest']);
});

test('bracketed names or IDs can have a display label, and literal text stays in place', () => {
  const id = '704db276-8ff8-4fdf-9c10-2f473c960d29';
  assert.deepEqual(rulesetTextParts(`Usa [[Lightning Strike|el rayo]] y [[${id}]]. [[ ]]`), [
    { text: 'Usa ' }, { text: 'el rayo', card: 'Lightning Strike' }, { text: ' y ' }, { text: id, card: id },
    { text: '. ' }, { text: '[[ ]]' },
  ]);
  assert.deepEqual(rulesetTextParts('<img src=x> [[A.I.M. Labs]]'), [
    { text: '<img src=x> ' }, { text: 'A.I.M. Labs', card: 'A.I.M. Labs' },
  ]);
});
