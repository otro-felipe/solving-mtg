import { QueryClientProvider, useQuery } from '@tanstack/react-query';
import * as Tooltip from '@radix-ui/react-tooltip';
import { useLayoutEffect, useRef, useState, type ReactNode, type RefObject } from 'react';
import { createRoot } from 'react-dom/client';
import { BrowserRouter, Navigate, Route, Routes, useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { api, rpc } from '@playmat/app/connection';
import { i18nReady } from '@playmat/app/i18n';
import { queryClient } from '@playmat/app/queries';
import { ReplayScreen } from '@playmat/app/replay/ReplayScreen';
import '@playmat/app/styles/base.css';
import { CorePolicy } from './CorePolicy';
import { ReplayDecisionPanel, type Decision } from './ReplayDecisionPanel';
import { RulesetAccordion, type PublishedRuleset } from './RulesetAccordion';
import { Tournament, ViewNav } from './Tournament';
import { botName, decisionNeighbors, nativeReplayPage, replayPath, replaySelection, rulesByCursor } from './source.mjs';
import './shell.css';

type Game = {
  id: string; match_id: string; round: number; stage: string; game_number: number;
  bots: string[]; winner: string | null;
};

type Ruleset = PublishedRuleset & { bot: string };
type Evidence = {
  rulesets: Ruleset[]; basePolicy?: string | null;
  byCursor: Map<number, Decision>; timeline: ReturnType<typeof decisionNeighbors>;
};
type Feed = { gameId: string; append: (page: Awaited<ReturnType<typeof nativeReplayPage>>) => void };
let activeFeed: Feed | undefined;

rpc.connect = async () => { throw new Error('La conexión en vivo está desactivada en el visor local.'); };
api.soloTurns = async () => [];
api.replayPage = async (gameId, start, limit) => {
  const selection = replaySelection(gameId, window.location.search);
  if (!selection) return null;
  const feed = activeFeed;
  const page = await nativeReplayPage(selection, start, limit);
  if (page && feed && feed === activeFeed && feed.gameId === gameId) feed.append(page);
  return page;
};

async function loadGames(signal: AbortSignal): Promise<Game[]> {
  const response = await fetch('/api/games', { cache: 'no-store', signal });
  if (!response.ok) throw new Error('No se pudieron cargar los juegos del torneo.');
  const catalog = await response.json();
  if (!Array.isArray(catalog.games)) throw new Error('El catálogo de juegos no está disponible.');
  return catalog.games;
}

function gamePath(game: Game) {
  return replayPath({ gameId: game.id, round: game.round });
}

function RulesetDisclosure({ rulesets, policy, selectedBot, onSelect, disclosure }: {
  rulesets: Ruleset[]; policy?: string | null; selectedBot?: string; onSelect: (bot: string) => void;
  disclosure: RefObject<HTMLDetailsElement | null>;
}) {
  if (!rulesets.length) return null;
  const current = rulesets.find((ruleset) => ruleset.bot === selectedBot) ?? rulesets[0];
  const { bot: _bot, ...originalRuleset } = current;
  return <details className="archive-rulesets" ref={disclosure}><summary>Rulesets</summary>
    <div className="archive-rule-list">
      <CorePolicy policy={policy} />
      <section className="archive-agent-rules">
        <h3>Reglas del agente</h3>
        <div className="ruleset-bot-picker" role="group" aria-label="Agente">
          {rulesets.map((ruleset) => <button key={ruleset.bot} type="button" aria-pressed={current.bot === ruleset.bot}
            onClick={() => onSelect(ruleset.bot)}>{botName(ruleset.bot)} · {ruleset.version}</button>)}
        </div>
        <RulesetAccordion key={`${current.bot}/${current.version}`} ruleset={originalRuleset} />
      </section>
    </div>
  </details>;
}

function NativeReplay({ game, toolbar }: { game: Game; toolbar: ReactNode }) {
  const board = useRef<HTMLDivElement>(null);
  const rulesetDrawer = useRef<HTMLDetailsElement>(null);
  const [cursor, setCursor] = useState<number>();
  const [selectedBot, setSelectedBot] = useState<string>();
  const [evidence, setEvidence] = useState<Evidence>(() => ({
    rulesets: [], byCursor: new Map(), timeline: decisionNeighbors([], { start: 0, events: [] }),
  }));

  useLayoutEffect(() => {
    const feed: Feed = {
      gameId: game.id,
      append(page) {
        if (!page) return;
        setEvidence((previous) => ({
          rulesets: page.info.rulesets ?? previous.rulesets,
          basePolicy: page.info.basePolicy ?? previous.basePolicy,
          byCursor: new Map([...previous.byCursor, ...rulesByCursor(page)]),
          timeline: decisionNeighbors(previous.timeline.frames, page),
        }));
      },
    };
    activeFeed = feed;
    return () => { if (activeFeed === feed) activeFeed = undefined; };
  }, [game.id]);

  useLayoutEffect(() => {
    const stage = board.current;
    if (!stage) return;
    const readCursor = () => {
      const value = stage.querySelector<HTMLElement>('[data-replay-cursor]')?.dataset.replayCursor;
      setCursor(value === undefined ? undefined : Number(value));
    };
    const observer = new MutationObserver(readCursor);
    observer.observe(stage, { attributes: true, attributeFilter: ['data-replay-cursor'], childList: true, subtree: true });
    readCursor();
    return () => observer.disconnect();
  }, []);

  function jumpTo(index: number) {
    const slider = board.current?.querySelector<HTMLInputElement>('input[type="range"][aria-label="Position in the replay"]');
    if (!slider) return;
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set?.call(slider, String(index));
    slider.dispatchEvent(new Event('input', { bubbles: true }));
  }

  function showRules(bot?: string, ruleId?: string) {
    const drawer = rulesetDrawer.current;
    if (!drawer) return;
    if (bot) setSelectedBot(bot);
    drawer.open = true;
    requestAnimationFrame(() => {
      if (!bot && !ruleId) {
        const summary = drawer.querySelector<HTMLElement>('#shared-policy > summary');
        if (summary?.parentElement instanceof HTMLDetailsElement) summary.parentElement.open = true;
        summary?.focus();
        return;
      }
      const card = ruleId ? drawer.querySelector<HTMLElement>(`[data-rule-id="${CSS.escape(ruleId)}"]`) : null;
      const category = card?.closest<HTMLDetailsElement>('details.ruleset-category');
      if (category) category.open = true;
      (card ?? drawer.querySelector<HTMLElement>('.ruleset-bot-picker button[aria-pressed="true"]'))?.focus();
    });
  }

  const nearby = cursor === undefined ? null : evidence.timeline.around(cursor);
  const exportQuery = new URLSearchParams({ round: String(game.round), id: game.id });
  return <div className="archive-replay">
    <header className="archive-toolbar">
      <ViewNav current="evaluator" />
      {toolbar}
      <span className="archive-result">{game.winner ? `Ganó ${botName(game.winner)}` : 'Empate'}</span>
      <div className="archive-toolbar-actions">
        <RulesetDisclosure rulesets={evidence.rulesets} policy={evidence.basePolicy} selectedBot={selectedBot}
          onSelect={setSelectedBot} disclosure={rulesetDrawer} />
        <a href={`/api/native-replay/export?${exportQuery}`} download>Descargar replay</a>
      </div>
    </header>
    <main className="archive-content">
      <div className="archive-board" ref={board}><ReplayScreen /></div>
      <aside className="archive-inspector" aria-label="Evaluación del juego">
        <header className="archive-inspector-title">
          <strong>Evaluación</strong>{cursor !== undefined && <span>Cuadro {cursor}</span>}
        </header>
        <ReplayDecisionPanel decision={cursor === undefined ? undefined : evidence.byCursor.get(cursor)}
          previous={cursor === undefined ? undefined : evidence.byCursor.get(cursor - 1)} rulesets={evidence.rulesets}
          showRules={evidence.rulesets.length ? showRules : undefined} />
        <nav className="archive-decision-nav" aria-label="Saltar por decisión">
          <button type="button" disabled={!nearby?.before} onClick={() => nearby?.before && jumpTo(nearby.before.index)}>Anterior</button>
          <button type="button" disabled={!nearby?.after} onClick={() => nearby?.after && jumpTo(nearby.after.index)}>Siguiente</button>
        </nav>
      </aside>
    </main>
  </div>;
}

function ArchiveReplay() {
  const { gameId } = useParams();
  const [search] = useSearchParams();
  const navigate = useNavigate();
  const catalog = useQuery({ queryKey: ['solving-mtg-catalog'], queryFn: ({ signal }) => loadGames(signal), retry: false });

  if (catalog.isPending) return <p className="archive-status" role="status">Cargando los juegos del torneo…</p>;
  if (catalog.isError) return <div className="archive-status"><p role="alert">{catalog.error.message}</p>
    <button type="button" onClick={() => void catalog.refetch()}>Reintentar</button></div>;
  if (!catalog.data.length) return <p className="archive-status" role="status">Todavía no hay rondas cerradas.</p>;
  if (!gameId) return <Navigate replace to={gamePath(catalog.data[0])} />;

  const game = catalog.data.find((entry) => entry.id === gameId);
  if (!game) return <div className="archive-status"><p role="alert">Ese juego no está disponible.</p>
    <button type="button" onClick={() => navigate(gamePath(catalog.data[0]))}>Abrir el primer juego</button></div>;
  const selection = replaySelection(game.id, search);
  if (selection?.round !== game.round || search.has('bot')) {
    return <Navigate replace to={replayPath({ gameId: game.id, round: game.round, frame: selection?.frame })} />;
  }

  return <NativeReplay key={game.id} game={game} toolbar={<label>Juego <select value={game.id} onChange={(event) => {
    const next = catalog.data.find((entry) => entry.id === event.target.value);
    if (next) navigate(gamePath(next));
  }}>
    {catalog.data.map((entry) => <option key={entry.id} value={entry.id}>
      {entry.stage === 'final' ? 'Final' : `Ronda ${entry.round}`} · {entry.bots.map(botName).join(' vs ')} · {entry.match_id.split('-').at(-1)?.toUpperCase()} · G{entry.game_number}
    </option>)}
  </select></label>} />;
}

void i18nReady.then(() => createRoot(document.getElementById('root')!).render(
  <QueryClientProvider client={queryClient}>
    <Tooltip.Provider delayDuration={300}>
      <BrowserRouter><Routes>
        <Route path="/" element={<ArchiveReplay />} />
        <Route path="/history" element={<ArchiveReplay />} />
        <Route path="/replay/:gameId" element={<ArchiveReplay />} />
        <Route path="/tournament" element={<Tournament />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes></BrowserRouter>
    </Tooltip.Provider>
  </QueryClientProvider>,
));
