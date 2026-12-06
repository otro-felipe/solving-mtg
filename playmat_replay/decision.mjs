import { publicBattlefieldColors } from './archetype.mjs';

const SIMPLE_ACTIONS = {
  attack_all: 'Atacar con todas las criaturas disponibles', decline: 'Declinar',
  done: 'Confirmar selección', keep: 'Conservar la mano', mulligan: 'Hacer mulligan',
  pass: 'Pasar prioridad', yes: 'Confirmar',
};

const LEGACY_ACTIONS = { Pasar: SIMPLE_ACTIONS.pass, 'Conservar mano': SIMPLE_ACTIONS.keep, 'Tomar mulligan': SIMPLE_ACTIONS.mulligan };

export const STEP_NAMES = {
  PREGAME: 'Antes de empezar', UNTAP: 'Enderezar', UPKEEP: 'Mantenimiento', DRAW: 'Robo', PRECOMBAT_MAIN: 'Primera fase principal',
  BEGIN_COMBAT: 'Inicio del combate', DECLARE_ATTACKERS: 'Declaración de atacantes', DECLARE_BLOCKERS: 'Declaración de bloqueadores',
  COMBAT_DAMAGE: 'Daño de combate', FIRST_COMBAT_DAMAGE: 'Primer daño de combate', END_COMBAT: 'Fin del combate',
  POSTCOMBAT_MAIN: 'Segunda fase principal', END_TURN: 'Paso final', CLEANUP: 'Limpieza',
};

/** Enrich a recorded decision only with evidence carried by that same replay frame. */
export function replayDecision({ decision, view }) {
  const colors = publicBattlefieldColors(view);
  if (Object.keys(colors).length) decision = { ...decision, publicColors: colors };
  const source = decision.context?.source_card;
  if (decision.kind === 'cards' && source) {
    const matches = Object.entries(view.stack ?? {}).flatMap(([id, item]) => {
      if (item.abilityType !== 'ACTIVATED_NONMANA' || item.sourceCard?.name !== source) return [];
      const crew = item.rules?.map(text => /^Crew\s+(\d+)\b/i.exec(text)).find(Boolean);
      return crew ? [{ id, source, power: Number(crew[1]) }] : [];
    });
    if (matches.length === 1) return { ...decision, crew: matches[0] };
  }
  if (decision.kind === 'priority' && decision.chosen?.zone === 'hand') {
    const hand = view.watchedHands?.[decision.actor_player_id] ?? view.watchedHands?.[decision.actor];
    const picked = Object.values(hand ?? {}).find(card => card.name === decision.chosen.card);
    if (picked?.cardTypes?.length) return { ...decision, playedLand: picked.cardTypes.includes('LAND') };
  }
  return decision;
}

export function appliedRule(decision, rulesets) {
  if (!decision.rule_id || (decision.provenance?.kind && decision.provenance.kind !== 'rule')) return undefined;
  const { ruleset_id: id, ruleset_version: version } = decision.provenance ?? {};
  return rulesets.find(ruleset => ruleset.bot === decision.actor
    && (id == null || ruleset.id === id) && (version == null || ruleset.version === version))
    ?.rules?.find(rule => rule.id === decision.rule_id);
}

export function optionParts(option) {
  if (option.type === 'mode' && option.mode?.text) return [option.mode.text];
  if (option.card) return [{ card: option.card }];
  if (option.player === 'opponent') return ['el rival'];
  if (option.player === 'self') return ['a sí mismo'];
  if (SIMPLE_ACTIONS[option.type]) return [SIMPLE_ACTIONS[option.type]];
  const indexed = option.type === 'mode' ? 'Modo' : option.type === 'trigger' ? 'Disparo' : null;
  if (indexed && Number.isInteger(option.index)) return [`${indexed} ${option.index + 1}`];
  if (typeof option.value === 'string' || typeof option.value === 'number') return [String(option.value)];
  return [];
}

function costAction(chosen, context) {
  const payment = context?.choice_context;
  if (!chosen || !payment) return null;
  const source = context.source_card ? [{ card: context.source_card }] : [];
  const choice = chosen.choice_cost ?? payment.costs?.[0];
  if (payment.stage === 'select_amount' && choice?.kind === 'exile' && Number.isInteger(chosen.value)) {
    const count = chosen.value;
    const selection = count === 0 ? 'Elegir no exiliar cartas' : `Elegir exiliar ${count} ${count === 1 ? 'carta' : 'cartas'}`;
    const savings = choice.reduction?.generic_saved;
    return [selection, ...(source.length ? [' para lanzar ', ...source] : []),
      ...(Number.isInteger(savings) && savings > 0 ? [` · ahorra {${savings}}`] : [])];
  }
  if (payment.reason === 'ward' && payment.stage === 'offer' && typeof chosen.value === 'boolean') {
    const label = chosen.value ? 'Pagar Ward' : 'Declinar Ward';
    const result = !chosen.value && payment.affected_card
      ? [' · Ward intenta contrarrestar ', { card: payment.affected_card }] : [];
    return source.length ? [`${label} de `, ...source, ...result] : [label, ...result];
  }
  const verb = { discard: 'Descartar ', sacrifice: 'Sacrificar ', collect_evidence: 'Exiliar ', exile: 'Exiliar ' }[choice?.kind];
  if (payment.stage === 'select_cards' && chosen.card && verb) {
    const reason = payment.reason === 'ward' ? ' para pagar Ward de '
      : payment.reason === 'spell_cost' ? ' para lanzar ' : ' por ';
    return [verb, { card: chosen.card }, ...(source.length ? [reason, ...source] : [])];
  }
  return null;
}

export function decisionAction(decision, previous) {
  const { chosen, selected, context, kind, crew } = decision;
  const source = context?.source_card;
  const from = prefix => source ? [prefix, { card: source }] : [];
  const payment = costAction(chosen, context);
  if (payment) return payment;
  if (crew) {
    const cost = `Tripular ${crew.power} de `;
    const additional = previous?.crew?.id === crew.id && previous.actor === decision.actor && previous.chosen?.card;
    if (chosen?.type === 'decline') return [`No elegir ${additional ? 'otra ' : ''}criatura para pagar ${cost}`, { card: crew.source }];
    if (chosen?.card) {
      return [additional ? 'Añadir ' : 'Elegir ', { card: chosen.card }, `${additional ? ' al pago de ' : ' para pagar '}${cost}`, { card: crew.source }];
    }
  }
  if (chosen?.type === 'done') {
    const done = { attackers: 'Confirmar atacantes', blockers: 'Confirmar bloqueadores', mode: 'Confirmar modos' };
    return [done[kind] ?? SIMPLE_ACTIONS.done];
  }
  if (chosen?.type === 'pass' || chosen?.type === 'keep' || chosen?.type === 'mulligan' || chosen?.type === 'attack_all') {
    return [SIMPLE_ACTIONS[chosen.type]];
  }
  if (chosen?.type === 'decline') {
    if (kind === 'mana') return ['Cancelar el pago de maná', ...from(' de ')];
    if (kind === 'target') return ['Terminar sin elegir objetivo', ...from(' para ')];
    return ['Declinar', ...from(' la opción de ')];
  }
  const card = chosen?.card ? { card: chosen.card } : null;
  if (card) {
    if (kind === 'priority') {
      const verb = decision.playedLand ? 'Jugar tierra ' : decision.playedLand === false ? 'Lanzar '
        : chosen.zone === 'battlefield' ? 'Elegir en mesa ' : 'Jugar ';
      return [verb, card];
    }
    if (kind === 'ability') return ['Activar una habilidad de ', card];
    if (kind === 'mana') return ['Usar ', card, ' para pagar maná', ...from(' de ')];
    if (kind === 'attackers') return ['Seleccionar atacante ', card];
    if (kind === 'blockers') return ['Seleccionar bloqueador ', card];
    if (kind === 'block_target') return ['Bloquear a ', card];
    if (kind === 'bottom') return ['Poner al fondo ', card];
  }
  const parts = chosen ? optionParts(chosen) : [];
  if (parts.length) {
    if (kind === 'target') {
      const target = chosen.player === 'opponent' ? ['al rival'] : parts;
      return ['Elegir ', ...target, ...(source ? [' como objetivo de ', { card: source }] : [' como objetivo'])];
    }
    if (kind === 'cards') return ['Elegir ', ...parts];
    if (kind === 'amount') return ['Elegir cantidad ', ...parts, ...from(' para ')];
    if (kind === 'multi_amount') return ['Repartir cantidades: ', ...parts];
    if (kind === 'mode' || kind === 'trigger') return ['Elegir ', ...parts, ...from(' de ')];
    return [...parts, ...from(' para ')];
  }
  const legacy = typeof selected === 'string' ? selected : selected?.label ?? selected?.name ?? selected?.kind;
  return [LEGACY_ACTIONS[legacy] ?? legacy ?? 'Decisión registrada'];
}

