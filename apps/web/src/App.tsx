import { Component, ReactNode, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { AnimatePresence, motion, MotionConfig } from 'motion/react';
import { cachePages, effectiveStatus, evictCachedPage, GraphData, isItem, loadLibrary, loadLibraryDirect, LiveOpsResponse, MethodTaxonomy, pageCache, PageSummary } from './api';
import { Flow } from './flow';
import { singlePanelKnowledge } from './figureModels';
import { RenderEnv } from './markdown';
import { useRoute } from './route';
import { isMethodOrScenarioPath, mergePagesInPlace, useLiveSync } from './liveSync';
import { Gallery } from './views/Gallery';
import { LiveOpsView } from './views/LiveOpsView';
import { MethodsPapersView } from './views/MethodsPapersView';
import { PageView } from './views/PageView';
import { SearchView } from './views/SearchView';
import { StudioView } from './views/StudioView';
import { SpotlightPalette } from './SpotlightPalette';

export interface AppData {
  pages: PageSummary[];
  /** Archived whole-figure sources: hidden from browsing, listed only for traceability and deletion. */
  hiddenPages: PageSummary[];
  graph: GraphData;
  flow: Flow;
  env: RenderEnv;
  /** Derived by the backend from analysis pages; never a second frontend word list. */
  taxonomy: MethodTaxonomy;
  reload: () => Promise<void>;
  removePageLocally?: (path: string) => void;
  /** Increments after each local mutation (e.g. deletion); views holding fetched hub data refetch on change. */
  mutationRevision?: number;
  /** Increments after each manual library refresh so open page detail & hub hooks refetch fresh receipts. */
  refreshNonce?: number;
  /** Latest `/api/live/ops` snapshot (null until the live channel answers). */
  ops?: LiveOpsResponse | null;
  /** Paths hot-patched within the last 600ms — cards pulse once with a soft-gold border. */
  recentPaths?: Set<string>;
}

/** One broken view must not blank the whole app; the route key resets it. */
class ViewBoundary extends Component<{ children: ReactNode }, { error: Error | null }> {
  state = { error: null as Error | null };
  static getDerivedStateFromError(error: Error) { return { error }; }
  render() {
    return this.state.error
      ? <p className="notice error" role="alert">这个页面显示出错（{this.state.error.message}）。返回 <a href="#/methods">方法与论文库</a> 或刷新后重试。</p>
      : this.props.children;
  }
}

/** Graph rings and labels follow the same derived workflow as cards. */
function withEffectiveStatus(graph: GraphData, pages: PageSummary[]): GraphData {
  const byPath = new Map(pages.map((p) => [p.path, p]));
  return {
    ...graph,
    nodes: graph.nodes.map((n) => {
      const page = byPath.get(n.id);
      return page && isItem(page.meta) && page.workflow
        ? { ...n, status: effectiveStatus(page.meta, page.workflow), label: page.workflow.label }
        : n;
    }),
  };
}

const NAV = [
  { view: 'ops', label: '今日指挥台', href: '#/ops' },
  { view: 'gallery', label: '精品图库', href: '#/gallery' },
  { view: 'methods', label: '方法与论文库', href: '#/methods' },
] as const;

/** Retired v5 routes fold into the two library/ops screens — zero dead routes. */
const LEGACY_METHODS_VIEWS = new Set(['resources', 'recipes', 'sources', 'scenarios', 'projects', 'figureya']);
const LEGACY_OPS_VIEWS = new Set(['next', 'playbooks', 'log']);

const NAV_SPRING = { type: 'spring', stiffness: 440, damping: 34, mass: 0.75 } as const;

function isNavActive(navView: string, currentView: string): boolean {
  if (navView === 'ops') return currentView === 'ops' || LEGACY_OPS_VIEWS.has(currentView);
  if (navView === 'gallery') return currentView === 'gallery';
  if (navView === 'methods') return currentView === 'methods' || currentView === 'papers' || LEGACY_METHODS_VIEWS.has(currentView);
  return false;
}

const SYNC_LABEL = { live: '实时同步', connecting: '连接中', offline: '离线' } as const;

export type LibrarySyncMode = 'none' | 'light' | 'full';

/** Decide whether the current route/state requires no library fetch, a light listing, or full hydration. */
export function resolveLibrarySyncMode(state: {
  view: string;
  isOpsRoute: boolean;
  hasPages: boolean;
  hydrated: boolean;
  hydrating: boolean;
  lightLoading: boolean;
  spotlightOpen: boolean;
  opsFailed: boolean;
}): LibrarySyncMode {
  if (state.hydrated || state.hydrating) return 'none';
  const needsFull =
    (!state.isOpsRoute && state.view !== 'search' && state.view !== 'page') ||
    state.spotlightOpen ||
    state.opsFailed;
  if (needsFull) return 'full';
  if (!state.isOpsRoute && !state.hasPages && !state.lightLoading) return 'light';
  return 'none';
}

export function App() {
  const route = useRoute();
  const isOpsRoute = route.view === 'ops' || LEGACY_OPS_VIEWS.has(route.view);
  const [pages, setPages] = useState<PageSummary[] | null>(null);
  const [graph, setGraph] = useState<GraphData>({ nodes: [], links: [] });
  const [taxonomy, setTaxonomy] = useState<MethodTaxonomy>({ total: 0, domains: [], purposes: [], unclassified: [] });
  const [error, setError] = useState('');
  const [checking, setChecking] = useState(() => !isOpsRoute);
  const [backgroundErrors, setBackgroundErrors] = useState<string[]>([]);
  const generation = useRef(0);
  /** Generation number of the full hydration in flight (0 = none). */
  const hydratingRef = useRef(0);
  /** Generation number of a light listing fetch in flight (0 = none). */
  const lightLoadingRef = useRef(0);
  /** True only after a full hydration (pages, graph, taxonomy) completed successfully. */
  const hydratedRef = useRef(false);
  const pagesRef = useRef<PageSummary[] | null>(null);
  pagesRef.current = pages;
  const opsRef = useRef<LiveOpsResponse | null>(null);
  const [mutationRevision, setMutationRevision] = useState(0);
  const [refreshNonce, setRefreshNonce] = useState(0);
  const [spotlightOpen, setSpotlightOpen] = useState(false);

  useEffect(() => {
    const onGlobalKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        setSpotlightOpen((open) => !open);
      }
    };
    window.addEventListener('keydown', onGlobalKey);
    return () => window.removeEventListener('keydown', onGlobalKey);
  }, []);

  /** `silent` keeps current content on failure (background resync after a local mutation). */
  const syncLibrary = useCallback(async (hydrate: boolean, silent = false) => {
    const own = ++generation.current;
    const current = () => generation.current === own;
    if (hydrate) {
      hydratingRef.current = own;
      lightLoadingRef.current = 0;
    } else {
      lightLoadingRef.current = own;
      hydratingRef.current = 0;
    }
    setChecking(true);
    if (!silent) setError('');
    setBackgroundErrors([]);
    let hydrated = false;
    try {
      const observer = {
        pages: setPages,
        graph: setGraph,
        taxonomy: setTaxonomy,
        error: (message: string) => setBackgroundErrors((previous) => [...previous, message]),
      };
      hydrated = hydrate && opsRef.current !== null && pagesRef.current === null
        ? await loadLibraryDirect(observer, current)
        : await loadLibrary(observer, current, hydrate);
    } catch (failure) {
      if (current()) {
        if (silent) setBackgroundErrors((previous) => [...previous, (failure as Error).message]);
        else setError((failure as Error).message);
      }
    } finally {
      // Only the active generation releases its own claim so a superseded/slow request never clears a newer round.
      if (current()) {
        if (hydratingRef.current === own) {
          hydratingRef.current = 0;
          if (hydrated) hydratedRef.current = true;
        }
        if (lightLoadingRef.current === own) {
          lightLoadingRef.current = 0;
        }
        setChecking(false);
      }
    }
  }, []);

  const removePageLocally = useCallback((targetPath: string) => {
    // Supersede any in-flight listing/hydration so a pre-delete response cannot republish the page.
    generation.current++;
    const removed = pagesRef.current?.find((p) => p.path === targetPath);
    evictCachedPage(targetPath, removed?.meta);
    setPages((prev) => (prev ? prev.filter((p) => p.path !== targetPath) : prev));
    setGraph((prev) => ({
      nodes: prev.nodes.filter((n) => n.id !== targetPath),
      links: prev.links.filter((l) => l.source !== targetPath && l.target !== targetPath),
    }));
    // Views holding method-hub data refetch on this revision.
    setMutationRevision((value) => value + 1);
    // Resync surviving summaries, graph and evidence in the background.
    const wasHydrating = hydratingRef.current !== 0;
    if (wasHydrating) hydratingRef.current = 0;
    void syncLibrary(hydratedRef.current || wasHydrating, true);
  }, [syncLibrary]);

  /** SSE `page_upsert`/`batch_delta` deltas merge in place via Map — filters, search and scroll stay put. */
  const handlePageUpsert = useCallback((upserted: PageSummary[]) => {
    cachePages(upserted);
    const fresh = new Map(upserted.map((p) => [p.path, p]));
    setPages((prev) => (prev ? mergePagesInPlace(prev, upserted).pages : prev));
    setGraph((prev) => ({
      nodes: prev.nodes.map((n) => {
        const page = fresh.get(n.id);
        return page ? { ...n, title: page.meta.title, type: page.meta.type } : n;
      }),
      links: prev.links,
    }));
    if (upserted.some((p) => isMethodOrScenarioPath(p.path))) {
      setMutationRevision((value) => value + 1);
    }
  }, []);

  const handlePageDelete = useCallback((paths: string[]) => {
    const gone = new Set(paths);
    const existingByPath = new Map((pagesRef.current ?? []).map((p) => [p.path, p]));
    for (const path of paths) {
      const removed = existingByPath.get(path);
      evictCachedPage(path, removed?.meta);
    }
    setPages((prev) => (prev ? mergePagesInPlace(prev, [], paths).pages : prev));
    setGraph((prev) => ({
      nodes: prev.nodes.filter((n) => !gone.has(n.id)),
      links: prev.links.filter((l) => !gone.has(l.source) && !gone.has(l.target)),
    }));
    setMutationRevision((value) => value + 1);
  }, []);

  const handleResync = useCallback(() => {
    void syncLibrary(hydratedRef.current || hydratingRef.current !== 0, true);
    setMutationRevision((value) => value + 1);
  }, [syncLibrary]);

  const { ops, rev, status, opsFailed, recentPaths, refreshOps } = useLiveSync({
    onPageUpsert: handlePageUpsert,
    onPageDelete: handlePageDelete,
    onResync: handleResync,
  });
  opsRef.current = ops;

  const reload = useCallback(async () => {
    pageCache.clear();
    await syncLibrary(true);
    if (isOpsRoute) refreshOps();
    setRefreshNonce((value) => value + 1);
  }, [syncLibrary, isOpsRoute, refreshOps]);

  useEffect(() => () => {
    generation.current++;
    hydratingRef.current = 0;
    lightLoadingRef.current = 0;
  }, []);

  useEffect(() => {
    const mode = resolveLibrarySyncMode({
      view: route.view,
      isOpsRoute,
      hasPages: pagesRef.current !== null,
      hydrated: hydratedRef.current,
      hydrating: hydratingRef.current !== 0,
      lightLoading: lightLoadingRef.current !== 0,
      spotlightOpen,
      opsFailed,
    });
    if (mode === 'full') void syncLibrary(true);
    else if (mode === 'light') void syncLibrary(false);
  }, [isOpsRoute, route.view, spotlightOpen, opsFailed, syncLibrary]);

  const visible = useMemo(() => singlePanelKnowledge(pages ?? [], graph), [pages, graph]);
  const displayedGraph = useMemo(() => withEffectiveStatus(visible.graph, visible.pages), [visible]);
  const env = useMemo<RenderEnv>(() => ({
    titles: new Map(visible.pages.map((p) => [p.path, p.meta.title])),
    hiddenSources: visible.hiddenSources,
  }), [visible]);
  const flow = useMemo(() => new Flow(displayedGraph), [displayedGraph]);

  const data = useMemo<AppData>(() => ({
    pages: visible.pages,
    hiddenPages: (pages ?? []).filter((page) => visible.hiddenSources.has(page.path)),
    graph: displayedGraph,
    flow,
    env,
    taxonomy,
    reload,
    removePageLocally,
    mutationRevision,
    refreshNonce,
    ops,
    recentPaths,
  }), [visible, pages, displayedGraph, flow, env, taxonomy, reload, removePageLocally, mutationRevision, refreshNonce, ops, recentPaths]);

  let content;
  if (error && !(isOpsRoute && ops)) content = <p className="notice error">连不上本地服务（{error}）。在终端运行 wiki.py serve 后刷新页面。</p>;
  else if (!pages && !(isOpsRoute && ops)) content = <p className="notice" role="status">正在读取目录…</p>;
  else {
    if (route.view === 'page') content = <PageView key={route.arg} path={route.arg} query={route.query} data={data} />;
    else if (route.view === 'studio') content = <StudioView data={data} query={route.query} />;
    else if (route.view === 'search') content = <SearchView query={route.query} />;
    else if (route.view === 'gallery') content = <Gallery data={data} />;
    else if (route.view === 'papers') content = <MethodsPapersView data={data} query={route.query} section="papers" workflowId={route.arg} />;
    else if (route.view === 'ops' || LEGACY_OPS_VIEWS.has(route.view)) content = <LiveOpsView data={data} />;
    else content = <MethodsPapersView data={data} query={route.query} section="methods" />;
    content = <ViewBoundary key={`${route.view}/${route.arg}`}>{content}</ViewBoundary>;
  }

  return (
    <MotionConfig reducedMotion="user">
      <div className="shell">
        <header className="masthead">
          <a className="brand" href="#/ops">
            <svg className="ed-brand-mark" viewBox="0 0 24 24" aria-hidden="true">
              <circle cx="12" cy="12" r="9" />
              <ellipse cx="12" cy="12" rx="9" ry="3.4" />
              <ellipse cx="12" cy="12" rx="3.4" ry="9" />
              <circle className="ed-brand-dot" cx="17.4" cy="7.6" r="2.2" />
            </svg>
            <span>Research-Wiki</span>
          </a>
          <nav aria-label="主导航">
            {NAV.map((item) => {
              const active = isNavActive(item.view, route.view);
              return (
                <a key={item.view} href={item.href} className={active ? 'active' : ''}>
                  {active && (
                    <motion.span
                      className="ed-nav-indicator"
                      layoutId="ed-nav-indicator"
                      transition={NAV_SPRING}
                    />
                  )}
                  {item.label}
                </a>
              );
            })}
          </nav>
          <div className="masthead-actions">
            <button
              type="button"
              className="spotlight-trigger"
              onClick={() => setSpotlightOpen(true)}
              aria-label="打开快速搜索 (Ctrl+K)"
              title="快速搜索方法、模版与论文 (Ctrl+K / ⌘K)"
            >
              <svg viewBox="0 0 20 20" aria-hidden="true">
                <circle cx="9" cy="9" r="5.8" />
                <path d="M13.4 13.4L17.2 17.2" />
              </svg>
              <span>快速检索…</span>
              <kbd>⌘K</kbd>
            </button>
            <button
              type="button"
              className={`ed-sync-pill ${status}`}
              onClick={() => void reload()}
              disabled={checking}
              title={status === 'offline' ? '实时通道未连接，点击手动同步' : '点击手动重新同步知识库'}
              role="status"
            >
              <span className="ed-sync-dot" aria-hidden="true" />
              {checking ? '同步中' : SYNC_LABEL[status]} · rev #{rev}
            </button>
          </div>
        </header>
        <main className={route.view === 'studio' ? 'main full studio-main' : 'main'}>
          {pages && checking && (
            <p className="floating-sync-pill" role="status">
              <span className="sync-pulse-dot" aria-hidden="true" />
              目录已加载，正在核对运行证据与关联
            </p>
          )}
          {backgroundErrors.length > 0 && (
            <p className="notice error" role="alert">
              部分证据或关联未加载完成：{backgroundErrors.join('；')} <button onClick={() => void reload()}>重试</button>
            </p>
          )}
          {content}
        </main>
        <AnimatePresence>
          <SpotlightPalette
            open={spotlightOpen}
            onClose={() => setSpotlightOpen(false)}
            pages={visible.pages}
            onReload={() => void reload()}
          />
        </AnimatePresence>
      </div>
    </MotionConfig>
  );
}
