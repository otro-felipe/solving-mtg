import assert from 'node:assert/strict';
import test from 'node:test';
import { decisionAction, replayDecision, appliedRule } from './decision.mjs';

const paymentFrame = (chosen, id = 'crew-activation') => ({
  decision: { kind: 'cards', actor: 'greasefang', context: { source_card: 'Parhelion II' }, chosen },
  view: { stack: { [id]: {
    abilityType: 'ACTIVATED_NONMANA', rules: ['Crew 4 <i>(Tap creatures…)</i>'], sourceCard: { name: 'Parhelion II' },
  } } },
});
const card = (name, zone = 'battlefield') => ({ type: 'card', card: name, zone });

test('shows both payment selections and identifies the extra creature after the first selection', () => {
  const first = replayDecision(paymentFrame(card('Greasefang, Okiba Boss')));
  const second = replayDecision(paymentFrame(card('Formidable Speaker')));
  assert.deepEqual(decisionAction(first), ['Elegir ', { card: 'Greasefang, Okiba Boss' }, ' para pagar Tripular 4 de ', { card: 'Parhelion II' }]);
  assert.deepEqual(decisionAction(second, first), ['Añadir ', { card: 'Formidable Speaker' }, ' al pago de Tripular 4 de ', { card: 'Parhelion II' }]);
  assert.deepEqual(decisionAction(replayDecision(paymentFrame({ type: 'decline' })), first), [
    'No elegir otra criatura para pagar Tripular 4 de ', { card: 'Parhelion II' },
  ]);
  const nextActivation = replayDecision(paymentFrame(card('Formidable Speaker'), 'next-crew-activation'));
  assert.match(decisionAction(nextActivation, first).join(''), /^Elegir /);
});

test('only calls a card selection crew when the named source and activated ability agree', () => {
  const frame = paymentFrame(card('Formidable Speaker'));
  frame.view.stack['crew-activation'].sourceCard.name = "Esika's Chariot";
  assert.deepEqual(decisionAction(replayDecision(frame)), ['Elegir ', { card: 'Formidable Speaker' }]);
});

test('renders recorded acts and target names, preserving legacy selection text', () => {
  assert.deepEqual(decisionAction({ kind: 'priority', chosen: { type: 'pass' } }), ['Pasar prioridad']);
  const priority = { kind: 'priority', actor: 'waste-not' };
  const view = { watchedHands: { 'waste-not': { push: { name: 'Fatal Push', cardTypes: ['INSTANT'] }, swamp: { name: 'Swamp', cardTypes: ['LAND'] } } } };
  assert.deepEqual(decisionAction(replayDecision({ view, decision: { ...priority, chosen: card('Fatal Push', 'hand') } })), ['Lanzar ', { card: 'Fatal Push' }]);
  assert.deepEqual(decisionAction(replayDecision({ view, decision: { ...priority, chosen: card('Swamp', 'hand') } })), ['Jugar tierra ', { card: 'Swamp' }]);
  assert.deepEqual(decisionAction({ ...priority, chosen: card('Swamp', 'hand') }), ['Jugar ', { card: 'Swamp' }]);
  assert.deepEqual(decisionAction({ kind: 'ability', chosen: { ...card('Parhelion II'), type: 'ability' } }), ['Activar una habilidad de ', { card: 'Parhelion II' }]);
  assert.deepEqual(decisionAction({ kind: 'target', chosen: card('Greasefang, Okiba Boss'), context: { source_card: 'Fatal Push' } }), [
    'Elegir ', { card: 'Greasefang, Okiba Boss' }, ' como objetivo de ', { card: 'Fatal Push' },
  ]);
  assert.deepEqual(decisionAction({ kind: 'target', chosen: { type: 'player', player: 'opponent' } }), ['Elegir ', 'al rival', ' como objetivo']);
  assert.deepEqual(decisionAction({ kind: 'cards', selected: { label: 'Opción de archivo antiguo' } }), ['Opción de archivo antiguo']);
});

test('finds the exact frozen rule for the acting bot and matches its recorded version', () => {
  const rule = { id: 'crew-with-fang', when: { source_card: 'Parhelion II' } };
  const rulesets = [
    { bot: 'waste-not', version: 'v1', rules: [{ id: rule.id, title: 'other bot' }] },
    { bot: 'greasefang', version: 'v1', rules: [rule] },
  ];
  const decision = { rule_id: rule.id, actor: 'greasefang', provenance: { kind: 'rule', ruleset_version: 'v1' } };
  assert.equal(appliedRule(decision, rulesets), rule);
  assert.equal(appliedRule({ ...decision, provenance: { ...decision.provenance, ruleset_version: 'v2' } }, rulesets), undefined);
  assert.equal(appliedRule({ ...decision, provenance: { kind: 'override' } }, rulesets), undefined);
});

test('names the resource and cause of a ward or forced sacrifice choice', () => {
  const ward = { source_card: 'Graveyard Trespasser', choice_context: {
    reason: 'ward', stage: 'offer', affected_card: 'Fatal Push', costs: [{ kind: 'discard', amount: 1 }],
  } };
  assert.deepEqual(decisionAction({ kind: 'yes_no', chosen: { type: 'no', value: false }, context: ward }), [
    'Declinar Ward de ', { card: 'Graveyard Trespasser' }, ' · Ward intenta contrarrestar ', { card: 'Fatal Push' },
  ]);
  assert.deepEqual(decisionAction({ kind: 'cards', chosen: card('Swamp', 'hand'), context: {
    ...ward, choice_context: { ...ward.choice_context, stage: 'select_cards' },
  } }), ['Descartar ', { card: 'Swamp' }, ' para pagar Ward de ', { card: 'Graveyard Trespasser' }]);
  assert.deepEqual(decisionAction({ kind: 'cards', chosen: card('Zombie'), context: {
    source_card: "Sheoldred's Edict", choice_context: { reason: 'effect', stage: 'select_cards', costs: [{ kind: 'sacrifice' }] },
  } }), ['Sacrificar ', { card: 'Zombie' }, ' por ', { card: "Sheoldred's Edict" }]);
});
