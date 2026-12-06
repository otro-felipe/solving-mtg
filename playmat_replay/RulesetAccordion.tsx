import { Fragment, useId, useRef, type ReactNode } from 'react';
import { CardReference, RulesetText } from './CardReference';
import { rulesetCardNames, rulesetSections } from './ruleset.mjs';
import { displayArchetype } from './archetype.mjs';
import './ruleset.css';

export type RulesetItem = {
  id?: string; archetype?: string; title?: string; explanation?: string;
  decision?: string; priority?: number; when?: Record<string, unknown>; then?: Record<string, unknown>;
  in?: Record<string, number>; out?: Record<string, number>; cards?: string[];
} & Record<string, unknown>;
export type PublishedRuleset = {
  id: string; version: string | number; bot?: string; name?: string; archetype?: string;
  rules?: RulesetItem[]; profiles?: RulesetItem[]; sideboard?: RulesetItem[]; card_groups?: Record<string, string[]>;
} & Record<string, unknown>;
export type ItemKind = 'rules' | 'sideboard' | 'profiles' | 'card_groups';

const DECISION: Record<string, string> = {
  mulligan: 'Mano inicial', bottom: 'Cartas al fondo', priority: 'Prioridad de juego', target: 'Objetivo',
  cards: 'Carta', ability: 'Habilidad', attackers: 'Atacantes', blockers: 'Bloqueadores',
  block_target: 'Objetivo del bloqueo', mode: 'Modo', yes_no: 'Sí o no', mana: 'Maná', amount: 'Cantidad',
  choice: 'Elección', trigger: 'Disparo', multi_amount: 'Reparto de cantidades',
};
const STEP: Record<string, string> = {
  PREGAME: 'Antes de empezar', UPKEEP: 'Mantenimiento', DRAW: 'Robo', PRECOMBAT_MAIN: 'Primera fase principal',
  BEGIN_COMBAT: 'Inicio del combate', DECLARE_ATTACKERS: 'Declaración de atacantes', DECLARE_BLOCKERS: 'Declaración de bloqueadores',
  END_COMBAT: 'Fin del combate', POSTCOMBAT_MAIN: 'Segunda fase principal', END_TURN: 'Paso final', CLEANUP: 'Limpieza',
};
const ACTION: Record<string, string> = {
  choose: 'Elegir', select: 'Elegir', prefer: 'Preferir', exclude: 'Quitar de las opciones', pass: 'Pasar prioridad',
  keep: 'Conservar la mano', mulligan: 'Hacer mulligan', done: 'Terminar la elección', decline: 'Rechazar la opción',
  defer: 'Dejar que se evalúen otras reglas',
};
const CARD_TYPE: Record<string, string> = {
  creature: 'Criatura', enchantment: 'Encantamiento', artifact: 'Artefacto', planeswalker: 'Planeswalker',
  battle: 'Batalla', land: 'Tierra', sorcery: 'Conjuro', instant: 'Instantáneo',
};

function archetypeName(value: string) {
  return displayArchetype(value)?.name ?? value;
}

function record(value: unknown): Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value) ? value as Record<string, unknown> : {};
}

function text(value: unknown): string {
  return typeof value === 'string' ? value : typeof value === 'number' || typeof value === 'boolean' ? String(value) : '';
}

function cardLink(value: unknown) {
  const name = text(value);
  return name ? <CardReference card={name} /> : '';
}

function joined(values: ReactNode[], separator = ' · ') {
  return values.filter(Boolean).map((value, index) => <Fragment key={index}>{index > 0 && separator}{value}</Fragment>);
}

function range(min: unknown, max: unknown) {
  if (typeof min === 'number' && typeof max === 'number') return min === max ? `${min}` : `${min} a ${max}`;
  if (typeof min === 'number') return `al menos ${min}`;
  if (typeof max === 'number') return `hasta ${max}`;
  return '';
}

function controller(value: unknown) {
  return value === 'opponent' ? 'Rival' : value === 'self' ? 'Propio' : text(value);
}

function costSummary(value: unknown) {
  const cost = record(value);
  const kind = text(cost.kind);
  const names: Record<string, string> = { discard: 'Descartar', sacrifice: 'Sacrificar', pay_life: 'Pagar vidas',
    collect_evidence: 'Reunir pruebas', exile: 'Exiliar', mana: 'Pagar maná' };
  return [names[kind] ?? kind, text(cost.amount), text(cost.mana)].filter(Boolean).join(' ');
}

function filterFields(value: unknown) {
  const filter = record(value);
  const type = text(filter.type);
  const mana = range(filter.mana_value_at_least, filter.mana_value_at_most);
  const parity = filter.mana_value_parity === 'even' ? 'par' : filter.mana_value_parity === 'odd' ? 'impar' : '';
  return [cardLink(filter.card), filter.card_group ? `Grupo ${text(filter.card_group)}` : '',
    CARD_TYPE[type.toLowerCase()] ?? type, controller(filter.controller), text(filter.kind),
    typeof filter.tapped === 'boolean' ? (filter.tapped ? 'girada' : 'enderezada') : '',
    mana ? `valor de maná ${mana}` : '',
    parity ? `valor de maná ${parity}` : '',
    typeof filter.ward === 'boolean' ? (filter.ward ? 'Con Ward' : 'Sin Ward efectivo') : '',
    filter.ward_cost ? costSummary(filter.ward_cost) : '',
    typeof filter.token === 'boolean' ? (filter.token ? 'Ficha' : 'No ficha') : '',
    Array.isArray(filter.produces_all) && filter.produces_all.length ? `produce ${filter.produces_all.join(' y ')}` : '',
  ];
}

function filterCount(value: unknown, zone: string) {
  const count = record(value);
  const amount = range(count.at_least, count.at_most);
  return joined([zone, amount && `${amount} ${amount === '1' ? 'carta' : 'cartas'}`, ...filterFields(count.filter)]);
}

function selectorFields(value: unknown) {
  const selector = record(value);
  const id = text(selector.id ?? selector.option_id);
  const copies = range(selector.same_name_on_battlefield_at_least, selector.same_name_on_battlefield_at_most);
  const type = text(selector.card_type);
  return [cardLink(selector.card), selector.card_group ? `Grupo ${text(selector.card_group)}` : '',
    controller(selector.player), controller(selector.controller), text(selector.zone), text(selector.type),
    id && `opción ${id}`, typeof selector.index === 'number' ? `índice ${selector.index}` : '', text(selector.value),
    CARD_TYPE[type.toLowerCase()] ?? type,
    typeof selector.legendary === 'boolean' ? (selector.legendary ? 'Legendaria' : 'No legendaria') : '',
    copies && `${copies} del mismo nombre en tu mesa`,
    typeof selector.same_name_on_battlefield_targeted_by_opponent === 'boolean'
      ? (selector.same_name_on_battlefield_targeted_by_opponent ? 'Copia apuntada por el rival' : 'Sin copia apuntada por el rival') : '',
    selector.additional_cost ? `Coste adicional · ${costSummary(selector.additional_cost)}` : '',
    selector.choice_cost ? `Pago ofrecido · ${costSummary(selector.choice_cost)}` : '',
    ...filterFields(selector.battlefield),
  ];
}

function conditionSummary(key: string, value: unknown): ReactNode {
  switch (key) {
    case 'step': return STEP[text(value)] ?? text(value);
    case 'your_turn': return value ? 'En tu turno' : 'En el turno rival';
    case 'on_play': return value ? 'Con el primer turno' : 'Con el primer robo';
    case 'mulligans_at_least': return `Al menos ${text(value)} mulligans`;
    case 'mulligans_at_most': return `Hasta ${text(value)} mulligans`;
    case 'hand_has': return <>{cardLink(value)} en mano</>;
    case 'own_life_at_most': return `Hasta ${text(value)} vidas propias`;
    case 'opponent_life_at_most': return `Rival a ${text(value)} vidas o menos`;
    case 'stack_empty': return value ? 'Pila vacía' : 'Pila con objetos';
    case 'stack_top': return joined(['Tope de la pila', ...filterFields(value)]);
    case 'source_card': return <>Carta de origen · {cardLink(value)}</>;
    case 'choice_context': {
      const choice = record(value);
      const reason: Record<string, string> = { ward: 'Ward', spell_cost: 'Coste del hechizo', effect: 'Efecto' };
      const stage: Record<string, string> = { offer: 'Aceptar o declinar', select_cards: 'Elegir cartas', select_amount: 'Elegir cantidad',
        select_alternative: 'Elegir cómo pagar' };
      return joined([reason[text(choice.reason)], stage[text(choice.stage)], controller(choice.source_controller),
        costSummary(choice.cost), cardLink(choice.affected_card)]);
    }
    case 'opponent_has_played': return <>El rival jugó {Array.isArray(value)
      ? joined(value.map(cardLink), ' y ') : typeof value === 'string' ? cardLink(value) : joined(filterFields(value))}</>;
    case 'opponent_has_revealed': return <>El rival reveló {typeof value === 'string' ? cardLink(value) : joined(filterFields(value))}</>;
    case 'opponent_is_archetype': return `Arquetipo rival · ${archetypeName(text(value))}`;
    case 'battlefield_count': return filterCount(value, 'En la mesa');
    case 'graveyard_count': return filterCount(value, 'En cementerio');
    case 'has_option': return joined(['Opción disponible', ...selectorFields(value)]);
    default: return 'Otra condición disponible en el JSON';
  }
}

function ConditionList({ when }: { when: Record<string, unknown> }) {
  const lands = range(when.lands_in_hand_at_least, when.lands_in_hand_at_most);
  return <ul className="ruleset-conditions">
    {lands && <li>{lands} {lands === '1' ? 'tierra' : 'tierras'} en mano</li>}
    {Object.entries(when).flatMap(([key, value]) => {
      if (value === null || value === undefined || key === 'lands_in_hand_at_least' || key === 'lands_in_hand_at_most') return [];
      if (key === 'all' || key === 'any') {
        const children = Array.isArray(value) ? value : [];
        if (key === 'all' && children.length === 0) return [];
        return <li key={key} className="ruleset-condition-group"><strong>{key === 'all' ? 'Todas estas condiciones' : 'Al menos una de estas condiciones'}</strong>
          {children.length ? <ul>{children.map((child, index) => <li key={index}><ConditionList when={record(child)} /></li>)}</ul>
            : <p>Conjunto vacío de alternativas</p>}</li>;
      }
      if (key === 'not') return <li key={key} className="ruleset-condition-group"><strong>Cuando no se cumple lo siguiente</strong>
        <ConditionList when={record(value)} /></li>;
      return <li key={key}>{conditionSummary(key, value)}</li>;
    })}
  </ul>;
}

function responseSummary(response: Record<string, unknown>) {
  const kind = text(response.type ?? response.action);
  const pick = response.pick === 'first' ? 'primera coincidencia' : response.pick === 'last' ? 'última coincidencia'
    : response.pick === 'group_order' ? 'orden del grupo' : '';
  return joined([ACTION[kind] ?? kind, ...selectorFields({ ...response, type: undefined }), pick]);
}

function CardCounts({ items, label }: { items?: Record<string, number>; label: string }) {
  if (!items || Object.keys(items).length === 0) return null;
  return <section className="ruleset-card-counts" aria-label={label}>
    <strong>{label}</strong>
    <ul>{Object.entries(items).map(([card, count]) => <li key={card}><span>{count}×</span><CardReference card={card} /></li>)}</ul>
  </section>;
}

export function RuleJson({ item, label, buttonLabel }: { item: Record<string, unknown>; label: string; buttonLabel?: string }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  return <>
    <button className="ruleset-json-button" type="button" aria-label={buttonLabel ?? `Ver JSON de ${label}`}
      onClick={() => dialog.current?.showModal()}>{'{}'}</button>
    <dialog className="ruleset-json-dialog" ref={dialog} aria-labelledby={titleId}>
      <header><h3 id={titleId}>{label}</h3><form method="dialog"><button type="submit" autoFocus>Cerrar</button></form></header>
      <pre>{JSON.stringify(item, null, 2)}</pre>
    </dialog>
  </>;
}

export function RulesetCard({ item, kind, knownCards = [], showTitle = true }: {
  item: RulesetItem; kind: ItemKind; knownCards?: readonly string[]; showTitle?: boolean;
}) {
  const title = item.title ?? (kind === 'sideboard' && typeof item.when?.opponent_is_archetype === 'string'
    ? `Contra ${archetypeName(item.when.opponent_is_archetype)}` : item.id ?? (item.archetype && archetypeName(item.archetype)) ?? 'Regla');
  const context = item.decision ? DECISION[item.decision] ?? item.decision : undefined;
  const when = item.when ?? {};
  if (kind === 'card_groups') return <div className="ruleset-card" data-kind={kind}>
    <div className="ruleset-card-heading">{showTitle && <strong>{title}</strong>}<RuleJson item={item} label={title} /></div>
    <ol>{item.cards?.map((card) => <li key={card}><CardReference card={card} /></li>)}</ol>
  </div>;
  const ranks: unknown[] = Array.isArray(item.then?.rank) ? item.then.rank : [];
  return <div className="ruleset-card" data-kind={kind} data-action={text(item.then?.type ?? item.then?.action)}
    data-rule-id={kind === 'rules' ? item.id : undefined} tabIndex={kind === 'rules' ? -1 : undefined}>
    <div className="ruleset-card-heading">
      <div>
        {showTitle && <strong><RulesetText text={title} cards={knownCards} /></strong>}
        {context && <span>{context}{typeof item.priority === 'number' && ` · prioridad ${item.priority}`}</span>}
      </div>
      <RuleJson item={item} label={title} />
    </div>
    <div className="ruleset-card-content">
      <div className="ruleset-condition"><strong>{kind === 'profiles' ? 'Evidencia para reconocerlo' : 'Se gatilla cuando'}</strong>
        {Object.keys(when).length ? <ConditionList when={when} /> : <p>Siempre que se evalúe este tipo de decisión.</p>}
      </div>
      {item.then && <div className="ruleset-action"><strong>Hace</strong><p>{responseSummary(item.then)}</p>
        {ranks.length > 0 && <ol aria-label="Preferencias en orden">{ranks.map((rank, index) => {
          const { when: condition, option } = record(rank);
          return <li key={index}>
            {joined(selectorFields(option))}
            {Object.keys(record(condition)).length > 0 && <ConditionList when={record(condition)} />}
          </li>;
        })}</ol>}
      </div>}
      {item.explanation && <div className="ruleset-impact"><strong>Impacto buscado</strong>
        <p><RulesetText text={item.explanation} cards={knownCards} /></p></div>}
      {kind === 'sideboard' && <div className="ruleset-sideboard-lists"><CardCounts items={item.in} label="Entran" /><CardCounts items={item.out} label="Salen" /></div>}
    </div>
  </div>;
}

function Category({ group, title, info, children, initialOpen = false }: {
  group: string; title: string; info: string; children: ReactNode; initialOpen?: boolean;
}) {
  return <details className="ruleset-category" name={group} open={initialOpen || undefined}>
    <summary><strong>{title}</strong><span>{info}</span><i aria-hidden="true" /></summary>
    <div className="ruleset-category-body">{children}</div>
  </details>;
}

function Cards({ items, kind, knownCards, empty }: { items: RulesetItem[]; kind: ItemKind; knownCards: readonly string[]; empty?: string }) {
  if (!items.length) return empty ? <p className="ruleset-empty">{empty}</p> : null;
  return <div className="ruleset-cards">{items.map((item, index) => <RulesetCard key={item.id ?? item.archetype ?? index} item={item} kind={kind} knownCards={knownCards} />)}</div>;
}

function countLabel(count: number, unit: string, plural = `${unit}s`) {
  return `${count} ${count === 1 ? unit : plural}`;
}

export function RulesetAccordion({ ruleset }: { ruleset: PublishedRuleset }) {
  const group = useId();
  const { mulligan, general, matchup, sideboard, profiles, groups } = rulesetSections(ruleset);
  const knownCards = rulesetCardNames(ruleset);
  const matchupCount = [countLabel(matchup.length, 'regla'), profiles.length > 0 && countLabel(profiles.length, 'perfil', 'perfiles')].filter(Boolean).join(' · ');
  return <div className="ruleset-accordion">
    <Category group={group} title="Mulligan" info={countLabel(mulligan.length, 'regla')} initialOpen={mulligan.length > 0}>
      <Cards items={mulligan} kind="rules" knownCards={knownCards} empty="Sin reglas de mulligan." />
    </Category>
    <Category group={group} title="General" info={countLabel(general.length, 'regla')}>
      <Cards items={general} kind="rules" knownCards={knownCards} empty="Sin reglas generales." />
    </Category>
    <Category group={group} title="Matchup" info={matchupCount}>
      <Cards items={matchup} kind="rules" knownCards={knownCards} empty={profiles.length ? undefined : 'Sin reglas ni perfiles de matchup.'} />
      {profiles.length > 0 && <section className="ruleset-profiles"><h3>Cómo identifica al rival</h3>
        <Cards items={profiles} kind="profiles" knownCards={knownCards} /></section>}
    </Category>
    <Category group={group} title="Sideboard" info={countLabel(sideboard.length, 'plan', 'planes')}>
      <Cards items={sideboard} kind="sideboard" knownCards={knownCards} empty="Sin planes de sideboard." />
    </Category>
    {groups.length > 0 && <Category group={group} title="Grupos de cartas" info={countLabel(groups.length, 'grupo')}>
      <Cards items={groups} kind="card_groups" knownCards={knownCards} />
    </Category>}
    <details className="ruleset-technical"><summary>Ver JSON</summary><pre>{JSON.stringify(ruleset, null, 2)}</pre></details>
  </div>;
}
