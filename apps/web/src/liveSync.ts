import { useCallback, useEffect, useRef, useState } from 'react';
import { api, cachePages, LiveOpsDelta, LiveOpsResponse, LivePaperState, PageSummary } from './api';

export type LiveSyncStatus = 'live' | 'connecting' | 'offline';

export interface LiveSyncHandlers {
  /** In-place page patches from `page_upsert`/`batch_delta` deltas (no filter/search/scroll reset). */
  onPageUpsert?: (pages: PageSummary[]) => void;
  onPageDelete?: (paths: string[]) => void;
  /** `resync` deltas, server restart (`instance_id` change), or explicit `refetch_paths`. */
  onResync?: () => void;
}

export interface LiveSyncState {
  ops: LiveOpsResponse | null;
  rev: number;
  status: LiveSyncStatus;
  opsFailed: boolean;
  /** Paths hot-patched within the last 600ms; views pulse them once with a soft-gold border. */
  recentPaths: Set<string>;
  refreshOps: () => void;
}

const PULSE_MS = 600;

export function isMethodOrScenarioPath(path: string): boolean {
  return path.startsWith('methods/') || path.startsWith('scenarios/');
}

/** O(N) Map-based in-place merge for SSE page upserts and deletes (preserves order). */
export function mergePagesInPlace(
  prev: PageSummary[],
  upserted: PageSummary[],
  deletedPaths: string[] = [],
): { pages: PageSummary[]; affectsMethodsHub: boolean } {
  const gone = new Set(deletedPaths);
  const fresh = new Map<string, PageSummary>();
  for (const p of upserted) {
    if (!gone.has(p.path)) fresh.set(p.path, p);
  }
  const merged: PageSummary[] = [];
  for (const existing of prev) {
    if (gone.has(existing.path)) continue;
    const replacement = fresh.get(existing.path);
    if (replacement) {
      merged.push(replacement);
      fresh.delete(existing.path);
    } else {
      merged.push(existing);
    }
  }
  for (const added of fresh.values()) merged.push(added);

  const affectsMethodsHub =
    upserted.some((p) => isMethodOrScenarioPath(p.path)) ||
    deletedPaths.some((path) => isMethodOrScenarioPath(path));

  return { pages: merged, affectsMethodsHub };
}

export interface DeltaEffects {
  pulsePaths: string[];
  upsertedPages: PageSummary[];
  deletedPaths: string[];
  shouldResync: boolean;
}

/** Pure decoder for one SSE delta frame (supports atomic `batch_delta` with simultaneous upserts + deletes). */
export function extractDeltaEffects(frame: LiveOpsDelta): DeltaEffects {
  const paths = Array.isArray(frame.paths) ? frame.paths : [];
  const deletedPaths = Array.isArray(frame.deleted_paths)
    ? frame.deleted_paths
    : frame.kind === 'page_delete'
      ? paths
      : [];
  const upsertedPages = Array.isArray(frame.pages)
    ? frame.pages.filter(
        (p): p is PageSummary => Boolean(p && typeof p === 'object' && p.meta && typeof p.meta === 'object'),
      )
    : [];
  const shouldResync =
    frame.kind === 'resync' ||
    (Array.isArray(frame.refetch_paths) && frame.refetch_paths.length > 0);
  const pulseSet = new Set<string>([...paths, ...deletedPaths]);
  return {
    pulsePaths: [...pulseSet],
    upsertedPages,
    deletedPaths,
    shouldResync,
  };
}

const EMPTY_GATES: LivePaperState['gates'] = {
  plan: { passed: false, status: 'pending' },
  deps: { passed: false, status: 'pending' },
  visual: { passed: false, status: 'pending' },
  mark_ready: { passed: false, status: 'pending' },
};

/**
 * Merge partial/compact `live_papers` patches by `paper_id` without ever erasing
 * rich fields (`stale_reasons`, `todo_checklist`, `gates`, `featured_figures`).
 * If a patch omits `live_papers` (e.g. pure `health_update`), the existing array stays intact.
 */
export function mergeLivePapers(
  base: LivePaperState[],
  patch: Partial<LivePaperState>[] | undefined,
): { papers: LivePaperState[]; needsFullOps: boolean } {
  if (!Array.isArray(patch)) {
    return { papers: base, needsFullOps: false };
  }
  const existingById = new Map(base.map((p) => [p.paper_id, p]));
  let needsFullOps = false;
  const merged: LivePaperState[] = [];
  for (const raw of patch) {
    if (!raw || typeof raw !== 'object' || !raw.paper_id) continue;
    const prev = existingById.get(raw.paper_id);
    const hasRichFields =
      Array.isArray(raw.todo_checklist) &&
      Array.isArray(raw.stale_reasons) &&
      Boolean(raw.gates);
    if (!prev && !hasRichFields) {
      needsFullOps = true;
    }
    const cleanPatch: Partial<LivePaperState> = {};
    for (const [k, v] of Object.entries(raw)) {
      if (v !== undefined) (cleanPatch as Record<string, unknown>)[k] = v;
    }
    merged.push({
      ...(prev ?? ({} as LivePaperState)),
      ...cleanPatch,
      paper_id: raw.paper_id,
      title: cleanPatch.title ?? prev?.title ?? raw.paper_id,
      stage: cleanPatch.stage ?? prev?.stage ?? 'fetch',
      stage_number: cleanPatch.stage_number ?? prev?.stage_number ?? 0,
      revision: cleanPatch.revision ?? prev?.revision ?? 0,
      updated_at: cleanPatch.updated_at ?? prev?.updated_at ?? '',
      gates: cleanPatch.gates ?? prev?.gates ?? EMPTY_GATES,
      todo_checklist: Array.isArray(cleanPatch.todo_checklist)
        ? cleanPatch.todo_checklist
        : (prev?.todo_checklist ?? []),
      stale_reasons: Array.isArray(cleanPatch.stale_reasons)
        ? cleanPatch.stale_reasons
        : (prev?.stale_reasons ?? []),
      featured_figures: Array.isArray(cleanPatch.featured_figures)
        ? cleanPatch.featured_figures
        : (prev?.featured_figures ?? []),
    });
  }
  return { papers: merged, needsFullOps };
}

export function mergeOps(
  base: LiveOpsResponse | null,
  patch: Partial<LiveOpsResponse> | undefined,
  rev: number,
): { ops: LiveOpsResponse | null; needsFullOps: boolean } {
  if (!patch) {
    return {
      ops: base ? { ...base, rev: Math.max(base.rev, rev) } : base,
      needsFullOps: false,
    };
  }
  const { papers, needsFullOps } = mergeLivePapers(
    base?.live_papers ?? [],
    patch.live_papers as Partial<LivePaperState>[] | undefined,
  );
  const merged: LiveOpsResponse = {
    rev,
    generated_at: patch.generated_at ?? base?.generated_at ?? '',
    counts: patch.counts ?? base?.counts ?? ({} as LiveOpsResponse['counts']),
    live_papers: papers,
    health: patch.health ?? base?.health ?? ({} as LiveOpsResponse['health']),
    wiki_root: patch.wiki_root ?? base?.wiki_root,
  };
  return { ops: merged, needsFullOps };
}

export interface HelloReconnectTracker {
  onHello: (frame: Pick<LiveOpsDelta, 'instance_id' | 'rev'>) => boolean;
  onCursorFrame: (lastEventId?: string | null) => void;
}

/**
 * Tracks whether this SSE connection has established a server cursor (`id:`).
 * On the 2nd+ `hello`: resync if `instance_id` changed OR no cursor-bearing delta
 * was ever received (browser reconnected with no `Last-Event-ID`); if a cursor
 * already exists on the same instance, let server replay handle it with no extra resync.
 */
export function createHelloTracker(): HelloReconnectTracker {
  let seenHello = false;
  let instanceId: string | null = null;
  let hasCursor = false;
  return {
    onHello(frame) {
      const nextInstance = typeof frame.instance_id === 'string' && frame.instance_id ? frame.instance_id : null;
      const restarted = Boolean(nextInstance && instanceId && instanceId !== nextInstance);
      const needsResync = restarted || (seenHello && !hasCursor);
      seenHello = true;
      if (nextInstance) instanceId = nextInstance;
      if (restarted) hasCursor = false;
      return needsResync;
    },
    onCursorFrame(lastEventId) {
      if (typeof lastEventId === 'string' && lastEventId.trim().length > 0) {
        hasCursor = true;
      }
    },
  };
}

/**
 * Real-time vault sync: one-shot `/api/live/ops` fetch, then `/api/events` SSE for
 * `hello` and atomic delta frames (`page_upsert`, `page_delete`, `batch_delta`,
 * `paper_update`, `health_update`, `resync`). Offline/test environments degrade
 * to `status: 'offline'` without touching the page list.
 */
export function useLiveSync({ onPageUpsert, onPageDelete, onResync }: LiveSyncHandlers): LiveSyncState {
  const [ops, setOps] = useState<LiveOpsResponse | null>(null);
  const [rev, setRev] = useState(0);
  const [status, setStatus] = useState<LiveSyncStatus>(() =>
    typeof EventSource === 'function' ? 'connecting' : 'offline',
  );
  const [opsFailed, setOpsFailed] = useState(false);
  const [recentPaths, setRecentPaths] = useState<Set<string>>(() => new Set());
  const timers = useRef(new Map<string, ReturnType<typeof setTimeout>>());
  const handlers = useRef({ onPageUpsert, onPageDelete, onResync });
  handlers.current = { onPageUpsert, onPageDelete, onResync };
  const mounted = useRef(true);

  const pulsePaths = useCallback((paths: string[]) => {
    if (!paths.length) return;
    setRecentPaths((prev) => {
      const next = new Set(prev);
      for (const p of paths) next.add(p);
      return next;
    });
    for (const path of paths) {
      const existing = timers.current.get(path);
      if (existing) clearTimeout(existing);
      timers.current.set(path, setTimeout(() => {
        timers.current.delete(path);
        if (!mounted.current) return;
        setRecentPaths((prev) => {
          if (!prev.has(path)) return prev;
          const next = new Set(prev);
          next.delete(path);
          return next;
        });
      }, PULSE_MS));
    }
  }, []);

  const refreshOps = useCallback(() => {
    if (typeof api.liveOps !== 'function') return;
    api.liveOps()
      .then((res) => {
        if (!mounted.current || !res) return;
        setOps(res);
        if (typeof res.rev === 'number') setRev((prev) => Math.max(prev, res.rev));
      })
      .catch(() => undefined);
  }, []);

  const applyDelta = useCallback((frame: LiveOpsDelta) => {
    if (!frame || typeof frame !== 'object') return;
    if (typeof frame.rev === 'number') setRev(frame.rev);
    if (frame.ops) {
      let hydrateNeeded = false;
      setOps((prev) => {
        const res = mergeOps(prev, frame.ops, typeof frame.rev === 'number' ? frame.rev : 0);
        hydrateNeeded = res.needsFullOps;
        return res.ops;
      });
      if (hydrateNeeded) refreshOps();
    }

    const effects = extractDeltaEffects(frame);
    if (effects.pulsePaths.length) pulsePaths(effects.pulsePaths);
    if (effects.upsertedPages.length) {
      cachePages(effects.upsertedPages);
      handlers.current.onPageUpsert?.(effects.upsertedPages);
    }
    if (effects.deletedPaths.length) {
      handlers.current.onPageDelete?.(effects.deletedPaths);
    }
    if (effects.shouldResync) {
      handlers.current.onResync?.();
    }
  }, [pulsePaths, refreshOps]);

  useEffect(() => {
    mounted.current = true;
    const bag = timers.current;
    if (typeof fetch === 'function') {
      api.liveOps()
        .then((res) => {
          if (!mounted.current) return;
          setOpsFailed(false);
          if (!res) return;
          setOps(res);
          if (typeof res.rev === 'number') setRev(res.rev);
        })
        .catch(() => {
          if (mounted.current) setOpsFailed(true);
        });
    }

    let source: EventSource | null = null;
    if (typeof EventSource === 'function') {
      try {
        const helloTracker = createHelloTracker();
        source = new EventSource('/api/events');
        source.addEventListener('open', () => { if (mounted.current) setStatus('connecting'); });
        source.addEventListener('hello', (event) => {
          if (!mounted.current) return;
          setStatus('live');
          try {
            const frame = JSON.parse((event as MessageEvent).data) as LiveOpsDelta;
            const shouldResync = helloTracker.onHello(frame);
            if (frame.ops) setOps((prev) => mergeOps(prev, frame.ops, frame.rev ?? 0).ops);
            if (typeof frame.rev === 'number') setRev(frame.rev);
            if (shouldResync) handlers.current.onResync?.();
          } catch { /* malformed hello frames carry no state */ }
        });
        const onDeltaEvent = (event: Event) => {
          if (!mounted.current) return;
          setStatus('live');
          try {
            const msg = event as MessageEvent;
            helloTracker.onCursorFrame(msg.lastEventId);
            applyDelta(JSON.parse(msg.data) as LiveOpsDelta);
          } catch { /* a malformed delta is skipped, never fatal */ }
        };
        for (const evName of ['delta', 'batch_delta', 'page_upsert', 'page_delete', 'paper_update', 'health_update', 'resync']) {
          source.addEventListener(evName, onDeltaEvent);
        }
        source.addEventListener('error', () => {
          // EventSource retries on its own; only the visual status degrades.
          if (mounted.current) setStatus((prev) => (prev === 'live' ? 'connecting' : 'offline'));
        });
      } catch {
        source = null;
        setStatus('offline');
      }
    } else {
      setStatus('offline');
    }

    return () => {
      mounted.current = false;
      source?.close();
      for (const timer of bag.values()) clearTimeout(timer);
      bag.clear();
    };
  }, [applyDelta]);

  return { ops, rev, status, opsFailed, recentPaths, refreshOps };
}
