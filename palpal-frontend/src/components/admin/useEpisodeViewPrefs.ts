'use client';

import { useEffect, useState } from 'react';
import type { SavedView } from './episodeViewUtils';

export type EpisodeDensity = 'comfortable' | 'compact';

const SAVED_VIEWS_KEY = 'palpal_admin_saved_views';
const DISPLAY_KEY = 'palpal_admin_episode_display';

export function useEpisodeViewPrefs() {
  const [savedViews, setSavedViews] = useState<SavedView[]>([]);
  const [density, setDensity] = useState<EpisodeDensity>('comfortable');
  const [visibleColumns, setVisibleColumns] = useState<Set<string>>(
    () => new Set(['podcast', 'status', 'published', 'length']),
  );

  useEffect(() => {
    try {
      const raw = window.localStorage.getItem(SAVED_VIEWS_KEY);
      if (raw) setSavedViews(JSON.parse(raw) as SavedView[]);
      const display = window.localStorage.getItem(DISPLAY_KEY);
      if (display) {
        const parsed = JSON.parse(display) as { density?: string; columns?: string[] };
        if (parsed.density === 'compact' || parsed.density === 'comfortable') {
          setDensity(parsed.density);
        }
        if (Array.isArray(parsed.columns)) setVisibleColumns(new Set(parsed.columns));
      }
    } catch {
      // ignore malformed local state
    }
  }, []);

  const updateDisplay = (nextDensity: EpisodeDensity, nextColumns: Set<string>) => {
    setDensity(nextDensity);
    setVisibleColumns(nextColumns);
    try {
      window.localStorage.setItem(
        DISPLAY_KEY,
        JSON.stringify({ density: nextDensity, columns: [...nextColumns] }),
      );
    } catch {
      // ignore
    }
  };

  const persistViews = (next: SavedView[]) => {
    setSavedViews(next);
    try {
      window.localStorage.setItem(SAVED_VIEWS_KEY, JSON.stringify(next));
    } catch {
      // storage can be unavailable; feature simply won't persist
    }
  };

  return { savedViews, density, visibleColumns, updateDisplay, persistViews };
}
