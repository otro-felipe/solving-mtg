import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { CorePolicy } from './CorePolicy';
import { RulesetText } from './CardReference';
import { RulesetAccordion, RulesetCard, type PublishedRuleset, type RulesetItem } from './RulesetAccordion';
import { displayArchetype } from './archetype.mjs';
import { rulesetCardNames } from './ruleset.mjs';
import { botName, visibleChanges } from './source.mjs';

type Item = RulesetItem;
type Changes = { added: Item[]; removed: Item[]; changed: { before: Item; after: Item }[]; reordered: boolean };
type Category = 'rules' | 'sideboard' | 'profiles';
type BotRevision = { bot: string; ruleset: PublishedRuleset; previous_version: string | number | null; delta: Record<Category, Changes> };
type Confrontation = { bots: string[]; wins: number[]; draws: number; completed: number; expected: number;
  percentages: number[]; winner: string | null };
type Round = { round: number; stage: 'practice' | 'final'; bots: BotRevision[]; confrontations: Confrontation[] };
type TournamentData = { rounds: Round[]; base_policy?: string | null };
type Change = { kind: 'added' | 'removed' | 'changed'; item: Item; before?: Item } | { kind: 'reordered' };

const CATEGORIES: [Category, string][] = [['rules', 'Reglas'], ['sideboard', 'Planes de sideboard'], ['profiles', 'Perfiles de arquetipo']];
const CHANGE_LABELS = { added: 'Agregada', removed: 'Eliminada', changed: 'Editada' };
const percentage = new Intl.NumberFormat('es-CL', { maximumFractionDigits: 1 });

export function ViewNav({ current }: { current: 'evaluator' | 'tournament' }) {
  return <nav className="archive-navigation" aria-label="Solving MTG">
    <Link to="/" aria-current={current === 'evaluator' ? 'page' : undefined}>Evaluador</Link>
    <Link to="/tournament" aria-current={current === 'tournament' ? 'page' : undefined}>Torneo</Link>
  </nav>;
}

async function loadTournament(signal: AbortSignal): Promise<TournamentData> {
  const response = await fetch('/api/tournament', { signal, cache: 'no-store' });
  if (!response.ok) throw new Error('No se pudo cargar el torneo.');
  const payload = await response.json();
  if (!Array.isArray(payload.rounds)) throw new Error('El historial de rondas no está disponible.');
  return payload;
}

function ConfrontationScore({ result }: { result: Confrontation }) {
  return <div className="tournament-score">
    <div className="tournament-score-teams">
      {result.bots.map((bot, index) => <div key={bot} data-winner={bot === result.winner}>
        <span>{botName(bot)}</span><strong>{result.wins[index]}</strong>
        {Number.isFinite(result.percentages[index]) && <small>{percentage.format(result.percentages[index])} %</small>}
      </div>)}
    </div>
    <p>{result.winner ? `Ganó ${botName(result.winner)}` : 'Empate'} · {result.completed}/{result.expected} partidas
      {result.draws > 0 && ` · ${result.draws} ${result.draws === 1 ? 'empate' : 'empates'}`}</p>
  </div>;
}

function ChangeEntry({ change, category, currentCards }: { change: Change; category: Category; currentCards: readonly string[] }) {
  if (change.kind === 'reordered') return <li className="tournament-reordered">Cambió el orden de evaluación.</li>;
  const { item } = change;
  const knownCards = [...new Set([...currentCards, ...rulesetCardNames({[category]: change.before ? [change.before, item] : [item]})])];
  return <li><details className="tournament-change" data-kind={change.kind}>
    <summary><span>{CHANGE_LABELS[change.kind]}</span><strong><RulesetText text={item.title ?? item.id ?? item.archetype ?? 'Regla'} cards={knownCards} /></strong></summary>
    {change.before ? <div className="tournament-compare">
      <div><h4>Antes</h4><RulesetCard item={change.before} kind={category} knownCards={knownCards} showTitle={false} /></div>
      <div><h4>Después</h4><RulesetCard item={item} kind={category} knownCards={knownCards} showTitle={false} /></div>
    </div> : <RulesetCard item={item} kind={category} knownCards={knownCards} showTitle={false} />}
  </details></li>;
}

function BotVersions({ revision }: { revision: BotRevision }) {
  const currentCards = rulesetCardNames(revision.ruleset);
  const name = revision.ruleset.name || botName(revision.bot);
  const archetype = displayArchetype(revision.ruleset.archetype)?.name;
  const versionLabel = revision.previous_version === null ? 'Versión inicial · '
    : revision.previous_version === revision.ruleset.version ? 'Versión mantenida · ' : `${revision.previous_version} → `;
  return <article className="tournament-version">
    <header>
      <div><h3>{name}</h3>{archetype && archetype !== name && <small>{archetype}</small>}</div>
      <p>{versionLabel}<strong>{revision.ruleset.version}</strong></p>
    </header>
    {revision.previous_version !== null && CATEGORIES.map(([key, label]) => {
      const changes = visibleChanges(revision.delta[key]) as Change[];
      return <section key={key} className="tournament-revision">
        <h4>{label}</h4>
        {changes.length ? <ul>{changes.map((change, index) => <ChangeEntry key={`${change.kind}:${index}`} change={change} category={key} currentCards={currentCards} />)}</ul>
          : <p>Sin cambios</p>}
      </section>;
    })}
    <details className="tournament-full-ruleset"><summary>Reglas del agente</summary>
      <RulesetAccordion ruleset={revision.ruleset} /></details>
  </article>;
}

export function Tournament() {
  const query = useQuery({ queryKey: ['solving-mtg-tournament'], queryFn: ({ signal }) => loadTournament(signal), retry: false });
  return <div className="archive-tournament">
    <header className="archive-toolbar"><ViewNav current="tournament" /></header>
    <main className="tournament-main">
      <h1>Torneo de rulesets</h1>
      {query.isPending && <p role="status">Cargando las rondas…</p>}
      {query.isError && <div role="alert"><p>{query.error.message}</p>
        <button type="button" onClick={() => void query.refetch()}>Reintentar</button></div>}
      {query.data && <CorePolicy policy={query.data.base_policy} />}
      {query.data?.rounds.length === 0 && <p>Todavía no hay rondas cerradas.</p>}
      {query.data?.rounds.map((round) => <section key={round.round} className="tournament-round"
        aria-label={round.stage === 'final' ? 'Ronda final' : `Ronda de prueba ${round.round}`}>
        <header><h2>{round.stage === 'final' ? 'Ronda final' : `Ronda de prueba ${round.round}`}</h2></header>
        <div className="tournament-scores">{round.confrontations.map((result) => <ConfrontationScore key={result.bots.join('/')} result={result} />)}</div>
        <div className="tournament-versions">{round.bots.map((revision) => <BotVersions key={revision.bot} revision={revision} />)}</div>
      </section>)}
    </main>
  </div>;
}
