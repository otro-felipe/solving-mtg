const COLOR_ORDER = 'WUBRG';

const GREASEFANG = { name: 'Greasefang Parhelion', colors: 'WB' };
const ABZAN_GREASEFANG = { name: 'Abzan Greasefang', colors: 'WBG' };
const ESPER_GREASEFANG = { name: 'Esper Greasefang', colors: 'WUB' };
const WASTE_NOT = { name: 'Mono-Black Waste Not', colors: 'B' };
const MONO_RED = { name: 'Mono-Red Aggro', colors: 'R' };
const BURN = { name: 'Mono-Red Burn', colors: 'R' };
const AZORIUS = { name: 'Azorius Control', colors: 'WU' };
const JESKAI = { name: 'Jeskai Control', colors: 'WUR' };

const ALIASES = new Map([
  ['grease fang', GREASEFANG], ['greasefang', GREASEFANG], ['greasefang parhelion', GREASEFANG],
  ['grease fang parhelion', GREASEFANG],
  ['abzan greasefang', ABZAN_GREASEFANG], ['abzan grease fang', ABZAN_GREASEFANG],
  ['esper greasefang', ESPER_GREASEFANG], ['esper grease fang', ESPER_GREASEFANG],
  ['waste not', WASTE_NOT], ['mono black waste not', WASTE_NOT],
  ['mono red', MONO_RED], ['mono red aggro', MONO_RED], ['burn', BURN], ['mono red burn', BURN],
  ['uw', AZORIUS], ['uw control', AZORIUS], ['azorius control', AZORIUS], ['jeskai control', JESKAI],
]);

export function displayArchetype(value, colors = '') {
  if (typeof value !== 'string' || !value.trim()) return undefined;
  const key = value.trim().toLowerCase().replace(/[\s_\p{Pd}]+/gu, ' ');
  const archetype = ALIASES.get(key);
  if (archetype === GREASEFANG) {
    if (colors.includes('G') && !colors.includes('U') && !colors.includes('R')) return ABZAN_GREASEFANG;
    if (colors.includes('U') && !colors.includes('G') && !colors.includes('R')) return ESPER_GREASEFANG;
  }
  return archetype ?? { name: value, colors: '' };
}

export function publicBattlefieldColors(view) {
  return Object.fromEntries((view.players ?? []).flatMap(player => {
    if (!player.name || !player.playerId) return [];
    const symbols = Object.values(player.battlefield ?? {}).flatMap(card => {
      if (card.ownerId !== player.playerId || card.isToken || card.originalIsCopy || card.faceDown || card.hideInfo) return [];
      const cost = card.cardTypes?.includes('LAND') ? [card.originalColorIdentity ?? '']
        : [...(card.manaCostLeftStr ?? []), ...(card.manaCostRightStr ?? [])];
      return cost.flatMap(text => [...text.matchAll(/\{([WUBRG])\}/g)].map(match => match[1]));
    });
    const colors = [...COLOR_ORDER].filter(color => symbols.includes(color)).join('');
    return colors ? [[player.name, colors]] : [];
  }));
}

export function decisionArchetypes(decision, rulesets, colors = {}) {
  const own = rulesets.find(ruleset => ruleset.bot === decision.actor);
  const rival = rulesets.length === 2 ? rulesets.find(ruleset => ruleset.bot !== decision.actor) : undefined;
  const profile = typeof decision.opponent_profile === 'string' ? decision.opponent_profile : decision.opponent_profile?.archetype;
  return {
    actor: displayArchetype(own?.archetype ?? decision.actor, colors[decision.actor]),
    opponent: displayArchetype(profile, colors[rival?.bot]),
  };
}
