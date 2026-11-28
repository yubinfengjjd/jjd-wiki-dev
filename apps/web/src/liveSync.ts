import { useCallback, useEffect, useRef, useState } from 'react';
import { api, cachePages, LiveOpsDelta, LiveOpsResponse, PageSummary } from './api';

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

function mergeOps(base: LiveOpsResponse | null, patch: Partial<LiveOpsResponse> | undefined, rev: number): LiveOpsResponse | null {
  if (!patch) return base ? { ...base, rev: Math.max(base.rev, rev) } : base;
  const merged: LiveOpsResponse = {
    rev,
    generated_at: patch.generated_at ?? base?.generated_at ?? '',
    counts: patch.counts ?? base?.counts ?? ({} as LiveOpsResponse['counts']),
    live_papers: patch.live_papers ?? base?.live_papers ?? [],
    health: patch.health ?? base?.health ?? ({} as LiveOpsResponse['health']),
    wiki_root: patch.wiki_root ?? base?.wiki_root,
  };
  return merged;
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
  const [recentPaths, setRecentPaths] = useState<Set<string>>(() => new Set());
  const timers = useRef(new Map<string, ReturnType<typeof setTimeout>>());
  const instanceIdRef = useRef<string | null>(null);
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
    if (typeof frame.instance_id === 'string' && frame.instance_id && !instanceIdRef.current) {
      instanceIdRef.current = frame.instance_id;
    }
    if (typeof frame.rev === 'number') setRev(frame.rev);
    if (frame.ops) setOps((prev) => mergeOps(prev, frame.ops, typeof frame.rev === 'number' ? frame.rev : 0));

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
  }, [pulsePaths]);

  useEffect(() => {
    mounted.current = true;
    const bag = timers.current;
    if (typeof fetch === 'function') {
      api.liveOps()
        .then((res) => {
          if (!mounted.current || !res) return;
          setOps(res);
          if (typeof res.rev === 'number') setRev(res.rev);
        })
        .catch(() => undefined);
    }

    let source: EventSource | null = null;
    if (typeof EventSource === 'function') {
      try {
        source = new EventSource('/api/events');
        source.addEventListener('open', () => { if (mounted.current) setStatus('connecting'); });
        source.addEventListener('hello', (event) => {
          if (!mounted.current) return;
          setStatus('live');
          try {
            const frame = JSON.parse((event as MessageEvent).data) as LiveOpsDelta;
            const nextInstance = typeof frame.instance_id === 'string' && frame.instance_id ? frame.instance_id : null;
            const restarted = Boolean(nextInstance && instanceIdRef.current && instanceIdRef.current !== nextInstance);
            if (nextInstance) instanceIdRef.current = nextInstance;
            if (frame.ops) setOps((prev) => mergeOps(prev, frame.ops, frame.rev ?? 0));
            if (typeof frame.rev === 'number') setRev(frame.rev);
            if (restarted) handlers.current.onResync?.();
          } catch { /* malformed hello frames carry no state */ }
        });
        const onDeltaEvent = (event: Event) => {
          if (!mounted.current) return;
          setStatus('live');
          try {
            applyDelta(JSON.parse((event as MessageEvent).data) as LiveOpsDelta);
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

  return { ops, rev, status, recentPaths, refreshOps };
}
