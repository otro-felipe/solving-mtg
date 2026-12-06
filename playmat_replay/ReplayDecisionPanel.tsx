import { Fragment } from 'react';
import { CardReference, RulesetText } from './CardReference';
import { RuleJson, type PublishedRuleset } from './RulesetAccordion';
import { decisionArchetypes } from './archetype.mjs';
import { appliedRule, decisionAction, optionParts, STEP_NAMES } from './decision.mjs';
import { botName } from './source.mjs';

type Cost = { kind: string; amount?: number; mana?: string; reduction?: { generic_saved?: number } };
type Option = { id?: string; type?: string; card?: string; player?: string; value?: string | number | boolean;
  index?: number; zone?: string; choice_cost?: Cost; mode?: { text?: string } };
type CardPart = string | { card: string };
const RECORDED_REASONS: Record<string, string> = {
  base_policy: 'El bot recurrió a la política compartida para elegir entre las opciones ofrecidas.',
  guard: 'La protección del motor respondió ante una secuencia repetida.',
  override: 'Una instrucción de la simulación fijó esta respuesta.',
};
const COLOR_NAMES: Record<string, string> = { W: 'blanco', U: 'azul', B: 'negro', R: 'rojo', G: 'verde' };
const COLOR_LIST = new Intl.ListFormat('es', { style: 'long', type: 'conjunction' });
export type Decision = {
  id?: number; actor?: string; actor_seat?: number; kind?: string; source?: string;
  selected?: string | { name?: string; label?: string; kind?: string };
  title?: string; rule_id?: string; explanation?: string;
  excluded?: ({ id?: string; title?: string } | string)[];
  opponent_profile?: string | { archetype?: string; basis?: string; evidence?: string[] };
  provenance?: { kind?: string; policy?: string; ruleset_version?: string | number };
  preference?: { rank?: number; card_group?: string; group_position?: number; next_option_id?: string };
  context?: { source_card?: string; step?: string; turn?: number; choice_context?: {
    reason: 'ward' | 'spell_cost' | 'effect'; stage: string; affected_card?: string; costs?: Cost[];
  } };
  chosen?: Option; options?: Option[];
  crew?: { id: string; source: string; power: number }; playedLand?: boolean;
  publicColors?: Record<string, string>;
};

function ArchetypeMana({ colors }: { colors: string }) {
  const symbols = [...colors];
  return <span className="archive-archetype-mana" role="img" aria-label={`Colores: ${COLOR_LIST.format(symbols.map(color => COLOR_NAMES[color]))}`}>
    {symbols.map(color => <i key={color} className={`ms ms-cost ms-${color.toLowerCase()}`} aria-hidden="true" />)}
  </span>;
}

function ActionParts({ parts }: { parts: CardPart[] }) {
  return parts.map((part, index) => <Fragment key={index}>
    {typeof part === 'string' ? part : <CardReference card={part.card} />}
  </Fragment>);
}

export function ReplayDecisionPanel({ decision, previous, rulesets, showRules }: {
  decision?: Decision; previous?: Decision; rulesets: PublishedRuleset[];
  showRules?: (bot?: string, ruleId?: string) => void;
}) {
  if (!decision) return <section className="archive-decision archive-state" aria-label="Estado del motor">
    <h2>Estado del motor</h2>
    <p>Este cuadro registra la mesa entre decisiones.</p>
  </section>;

  const rule = appliedRule(decision, rulesets);
  const origin = decision.provenance?.kind;
  const usedBasePolicy = origin === 'base_policy' || (!origin && decision.source === 'fallback');
  const usedRule = origin === 'rule' || (!origin && Boolean(decision.rule_id));
  const ruleTitle = rule?.title ?? decision.title ?? decision.rule_id;
  const reason = usedRule ? rule?.explanation ?? decision.explanation
    : RECORDED_REASONS[usedBasePolicy ? 'base_policy' : (origin ?? '')];
  const reasonTitle = usedRule ? ruleTitle ?? 'Regla aplicada' : usedBasePolicy ? 'Política base del bot'
    : origin === 'guard' ? 'Protección del motor' : origin === 'override' ? 'Respuesta fijada' : 'Motor de juego';
  const profile = typeof decision.opponent_profile === 'string' ? { archetype: decision.opponent_profile }
    : decision.opponent_profile;
  const profileLabel = profile?.basis === 'inferred' ? 'inferido' : profile?.basis === 'declared' ? 'declarado' : undefined;
  const archetypes = decisionArchetypes(decision, rulesets, decision.publicColors);
  const colors = archetypes.actor?.colors;
  const tones = colors ? [...colors].map(color => `var(--archive-mana-${color.toLowerCase()})`) : [];
  const gradient = tones.length ? `linear-gradient(110deg, ${tones.join(', ')}${tones.length === 1 ? ', #29262d' : ''})` : undefined;
  const actorRuleset = rulesets.find(ruleset => ruleset.bot === decision.actor);
  const actorName = actorRuleset?.name || (decision.actor ? botName(decision.actor) : 'Decisión del motor');
  const exclusions = decision.excluded?.flatMap(item => {
    const title = typeof item === 'string' ? item : item.title ?? item.id;
    return title ? [title] : [];
  }) ?? [];
  const options = decision.options ?? [];
  const preference = decision.preference;
  const next = preference?.next_option_id ? options.find((option) => option.id === preference.next_option_id) : undefined;
  const nextParts = next ? optionParts(next) : [];
  const phase = decision.context?.step;
  const version = decision.provenance?.ruleset_version;
  const { crew: _crew, playedLand: _playedLand, publicColors: _publicColors, ...record } = decision;

  return <section className="archive-decision" aria-label="Decisión registrada">
    <header className="archive-decision-actor" data-bot={decision.actor} data-seat={decision.actor_seat} data-colors={colors || undefined}
      style={gradient ? { backgroundImage: gradient } : undefined}>
      <div className="archive-actor-label">
        <strong>{actorName}</strong>
        {archetypes.actor?.name && archetypes.actor.name !== actorName && <span>{archetypes.actor.name}</span>}
      </div>
      <div className="archive-actor-markers">
        {colors && <ArchetypeMana colors={colors} />}
        {decision.id !== undefined && <small title={`ID de la decisión ${decision.id}`}>Regla {decision.id}</small>}
      </div>
    </header>
    <div className="archive-decision-content">
      <h2 className="archive-decision-action"><ActionParts parts={decisionAction(decision, previous)} /></h2>
      <div className="archive-decision-reason" data-origin={usedBasePolicy ? 'base_policy' : usedRule ? 'rule' : origin}>
        <h3><RulesetText text={reasonTitle} /></h3>
        {reason && <p><RulesetText text={reason} /></p>}
      </div>
      <dl className="archive-decision-meta">
        {profile && <><dt>Arquetipo rival</dt><dd>{archetypes.opponent?.name ?? 'Sin identificar'}
          {archetypes.opponent?.colors && <ArchetypeMana colors={archetypes.opponent.colors} />}
          {archetypes.opponent && profileLabel && <span className="archive-profile-basis">{profileLabel}</span>}</dd></>}
        {phase && <><dt>Fase</dt><dd>{STEP_NAMES[phase] ?? phase}</dd></>}
        {version != null && <><dt>Ruleset del bot</dt><dd>{version}</dd></>}
        {preference?.rank != null && <><dt>Preferencia</dt><dd>{preference.rank}</dd></>}
        {preference?.card_group && <><dt>Grupo</dt><dd>{preference.card_group}
          {preference.group_position != null && ` · posición ${preference.group_position}`}</dd></>}
        {nextParts.length > 0 && <><dt>Siguiente en esta preferencia</dt><dd><ActionParts parts={nextParts} /></dd></>}
      </dl>
      {(options.length > 0 || Boolean(profile?.evidence?.length) || exclusions.length > 0 || decision.provenance?.policy) &&
        <details className="archive-evidence" key={decision.id}>
          <summary>Evidencia{options.length ? ` · ${options.length} ${options.length === 1 ? 'opción' : 'opciones'}` : ''}</summary>
          {decision.provenance?.policy && <p>Política · {decision.provenance.policy}</p>}
          {!!profile?.evidence?.length && <p>Cartas observadas · {profile.evidence.map((card, index) =>
            <Fragment key={card}>{index > 0 && ', '}<CardReference card={card} /></Fragment>)}</p>}
          {exclusions.length > 0 && <><p>Reglas que excluyeron opciones</p><ul>
            {exclusions.map((item, index) => <li key={`${item}:${index}`}><RulesetText text={item} /></li>)}
          </ul></>}
          {!!options.length && <ul aria-label="Opciones ofrecidas">{options.slice(0, 12).map((option, index) => {
            const parts = optionParts(option);
            return <li key={option.id ?? index}><ActionParts parts={parts.length ? parts : [option.type ?? option.id ?? 'Opción']} /></li>;
          })}</ul>}
          {options.length > 12 && <p>{options.length - 12} opciones adicionales en el registro</p>}
        </details>}
      <footer className="archive-decision-footer">
        {showRules && (usedBasePolicy || (usedRule && decision.rule_id)) && <button type="button" className="archive-open-policy"
          onClick={() => usedBasePolicy ? showRules() : showRules(decision.actor, decision.rule_id)}>
          {usedBasePolicy ? 'Ver política base compartida' : 'Ver en el ruleset'}
        </button>}
        <RuleJson key={`${decision.actor}:${decision.id}`} item={rule ?? record}
          label={rule ? `Regla ${rule.id}` : 'Registro de la decisión'}
          buttonLabel={rule ? `Ver JSON de la regla ${rule.id}` : 'Ver JSON del registro de la decisión'} />
      </footer>
    </div>
  </section>;
}
