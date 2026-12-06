function* conditions(when) {
  if (!when) return;
  yield when;
  for (const nested of [...(when.all ?? []), ...(when.any ?? []), when.not]) {
    yield* conditions(nested);
  }
}

export function rulesetSections(ruleset) {
  const sections = {
    mulligan: [], general: [], matchup: [], sideboard: ruleset.sideboard ?? [], profiles: ruleset.profiles ?? [],
    groups: Object.entries(ruleset.card_groups ?? {}).map(([id, cards]) => ({ id, cards })),
  };
  for (const rule of ruleset.rules ?? []) {
    if (rule.decision === 'mulligan' || rule.decision === 'bottom') {
      sections.mulligan.push(rule);
      continue;
    }
    const scoped = [...conditions(rule.when)].some((condition) => condition.opponent_is_archetype
      || condition.opponent_has_played?.card || condition.opponent_has_revealed?.card);
    sections[scoped ? 'matchup' : 'general'].push(rule);
  }
  return sections;
}

export function rulesetCardNames(ruleset) {
  const names = new Set();
  const add = (name) => {
    if (typeof name === 'string' && name.trim()) names.add(name.trim());
  };
  function collect(value) {
    if (!value || typeof value !== 'object') return;
    for (const [key, entry] of Object.entries(value)) {
      if (['card', 'hand_has', 'source_card'].includes(key)) add(entry);
      else if (key === 'opponent_has_played' && Array.isArray(entry)) entry.forEach(add);
      else collect(entry);
    }
  }
  for (const entry of [...(ruleset.rules ?? []), ...(ruleset.profiles ?? []), ...(ruleset.sideboard ?? [])]) {
    collect(entry.when);
    collect(entry.then);
  }
  for (const plan of ruleset.sideboard ?? []) {
    Object.keys(plan.in ?? {}).forEach(add);
    Object.keys(plan.out ?? {}).forEach(add);
  }
  for (const cards of Object.values(ruleset.card_groups ?? {})) cards.forEach(add);
  return [...names];
}

const explicitReference = String.raw`\[\[([^\[\]\r\n]+)\]\]`;

export function rulesetTextParts(text, knownCards = []) {
  const names = new Map(knownCards.map((name) => [name.toLowerCase(), name]));
  const exact = [...names.values()].sort((a, b) => b.length - a.length)
    .map((name) => name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|');
  const automatic = exact ? String.raw`|(?<![\p{L}\p{N}_])(?:${exact})(?![\p{L}\p{N}_])` : '';
  const pattern = new RegExp(explicitReference + automatic, 'giu');
  const parts = [];
  let end = 0;
  for (const match of text.matchAll(pattern)) {
    if (match.index > end) parts.push({ text: text.slice(end, match.index) });
    const [reference, ...label] = match[1] === undefined ? [match[0]] : match[1].split('|');
    const id = reference.trim();
    const card = names.get(id.toLowerCase()) ?? id;
    parts.push(card ? { text: label.join('|').trim() || (match[1] === undefined ? match[0] : id), card }
      : { text: match[0] });
    end = match.index + match[0].length;
  }
  if (end < text.length) parts.push({ text: text.slice(end) });
  return parts;
}
