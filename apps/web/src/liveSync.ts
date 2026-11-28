import { useCallback, useEffect, useRef, useState } from 'react';
import { api, cachePages, LiveOpsDelta, LiveOpsResponse, PageSummary } from './api';

export type LiveSyncStatus = 'live' | 'connecting' | 'offline';

export interface LiveSyncHandlers {
  /** In-place page patches from `page_upsert` deltas (no filter/search/scroll reset). */
  onPageUpsert?: (pages: PageSummary[]) => void;
  onPageDelete?: (paths: string[]) => void;
  /** `resync` deltas or explicit `refetch_paths`: a quiet full-library resync. */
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
 * `hello` and `delta` frames. Offline/test environments (no fetch/EventSource) degrade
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
    if (frame.ops) setOps((prev) => mergeOps(prev, frame.ops, typeof frame.rev === 'number' ? frame.rev : 0));
    const paths = Array.isArray(frame.paths) ? frame.paths : [];
    if (paths.length) pulsePaths(paths);
    if (frame.kind === 'page_upsert' && Array.isArray(frame.pages) && frame.pages.length) {
      const fullPages = frame.pages.filter(
        (p): p is PageSummary => Boolean(p && typeof p === 'object' && p.meta && typeof p.meta === 'object'),
      );
      if (fullPages.length) {
        cachePages(fullPages);
        handlers.current.onPageUpsert?.(fullPages);
      }
    }
    if (frame.kind === 'page_delete' && paths.length) {
      handlers.current.onPageDelete?.(paths);
    }
    if (frame.kind === 'resync' || (Array.isArray(frame.refetch_paths) && frame.refetch_paths.length)) {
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
            if (frame.ops) setOps((prev) => mergeOps(prev, frame.ops, frame.rev ?? 0));
            if (typeof frame.rev === 'number') setRev(frame.rev);
          } catch { /* malformed hello frames carry no state */ }
        });
        const onDeltaEvent = (event: Event) => {
          if (!mounted.current) return;
          setStatus('live');
          try {
            applyDelta(JSON.parse((event as MessageEvent).data) as LiveOpsDelta);
          } catch { /* a malformed delta is skipped, never fatal */ }
        };
        for (const evName of ['delta', 'page_upsert', 'page_delete', 'paper_update', 'health_update', 'resync']) {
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
