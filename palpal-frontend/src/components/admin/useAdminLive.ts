'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import type { Bumps } from './types';

export type BumpKey = keyof Bumps;

const EMPTY_BUMPS: Bumps = {
  overview: 0,
  episodes: 0,
  jobs: 0,
  podcasts: 0,
  settings: 0,
  content: 0,
  audit: 0,
};

const ALL_BUMP_KEYS = Object.keys(EMPTY_BUMPS) as BumpKey[];

const TABLE_BUMPS: Record<string, readonly BumpKey[]> = {
  episodes: ['episodes', 'overview'],
  jobs: ['jobs', 'overview', 'episodes'],
  job_events: ['jobs'],
  podcasts: ['podcasts', 'overview', 'episodes'],
  sources: ['podcasts', 'overview', 'episodes'],
  settings: ['settings', 'overview', 'content'],
  whats_new: ['content'],
  worker_heartbeats: ['overview'],
  admin_audit: ['audit'],
};

/**
 * Map a live invalidation's changed table names onto the data keys that need
 * refetching. Unknown tables are ignored instead of forcing a full reload;
 * only an explicit wildcard (`*`) or a missing table list refreshes everything.
 */
export function bumpKeysForTables(
  tables: readonly string[],
  activeKeys?: ReadonlySet<BumpKey> | null,
): BumpKey[] {
  const keys = new Set<BumpKey>();
  for (const table of tables) {
    if (table === '*') {
      ALL_BUMP_KEYS.forEach((key) => keys.add(key));
      continue;
    }
    const mapped = TABLE_BUMPS[table];
    if (!mapped) continue;
    mapped.forEach((key) => keys.add(key));
  }
  return [...keys].filter((key) => !activeKeys || activeKeys.has(key));
}

export type LiveState = 'connecting' | 'live' | 'reconnecting';

export function useAdminLive(activeKeys?: readonly BumpKey[]) {
  const [bumps, setBumps] = useState<Bumps>(EMPTY_BUMPS);
  const [liveState, setLiveState] = useState<LiveState>('connecting');
  const [lastEventAt, setLastEventAt] = useState<number | null>(null);
  const sourceRef = useRef<EventSource | null>(null);
  const connectedOnce = useRef(false);
  const disconnected = useRef(false);
  const activeKeysRef = useRef<ReadonlySet<BumpKey> | null>(
    activeKeys ? new Set(activeKeys) : null,
  );

  useEffect(() => {
    activeKeysRef.current = activeKeys ? new Set(activeKeys) : null;
  }, [activeKeys]);

  const applyTables = useCallback((tables: string[]) => {
    const keys = bumpKeysForTables(tables, activeKeysRef.current);
    if (keys.length > 0) {
      setBumps((prev) => {
        const next = { ...prev };
        keys.forEach((key) => {
          next[key] += 1;
        });
        return next;
      });
    }
    setLastEventAt(Date.now());
  }, []);

  const bumpAll = useCallback(() => {
    const active = activeKeysRef.current;
    setBumps((prev) => {
      const keys = ALL_BUMP_KEYS.filter((key) => !active || active.has(key));
      if (keys.length === 0) return prev;
      const next = { ...prev };
      keys.forEach((key) => {
        next[key] += 1;
      });
      return next;
    });
  }, []);

  useEffect(() => {
    let closed = false;
    const source = new EventSource('/api/admin/stream');
    sourceRef.current = source;

    const onReady = () => {
      if (closed) return;
      setLiveState('live');
      // Refetch after a reconnection; the initial mount already fetched, so
      // don't immediately double every request on first connect.
      if (disconnected.current) {
        disconnected.current = false;
        bumpAll();
      }
      connectedOnce.current = true;
    };

    const onInvalidate = (event: MessageEvent<string>) => {
      if (closed) return;
      setLiveState('live');
      try {
        const payload = JSON.parse(event.data) as { tables?: string[] };
        applyTables(payload.tables ?? ['*']);
      } catch {
        applyTables(['*']);
      }
    };

    const onError = () => {
      if (closed) return;
      if (connectedOnce.current) disconnected.current = true;
      setLiveState('reconnecting');
    };

    source.addEventListener('ready', onReady);
    source.addEventListener('invalidate', onInvalidate as EventListener);
    source.onopen = () => {
      if (!closed) setLiveState('live');
    };
    source.onerror = onError;

    return () => {
      closed = true;
      source.close();
      sourceRef.current = null;
    };
  }, [applyTables, bumpAll]);

  // Safety net for SSE being blocked entirely (corporate proxy, browser
  // extension) or the conductor listener dying while the connection stays up.
  // The console still works; updates just arrive on a slower cadence.
  useEffect(() => {
    const interval = liveState === 'live' ? 60_000 : 10_000;
    const timer = window.setInterval(bumpAll, interval);
    return () => window.clearInterval(timer);
  }, [liveState, bumpAll]);

  return { bumps, liveState, lastEventAt, bumpAll };
}
