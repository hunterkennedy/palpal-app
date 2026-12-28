'use client';

import React from 'react';
import { X } from 'lucide-react';
import { STATUS_COLORS, STATUS_TABS } from './episodeViewUtils';
import type { EpisodeFilters, Podcast } from './types';

export default function EpisodesFilterChips({
  filters,
  podcasts,
  onPatchFilters,
}: {
  filters: EpisodeFilters;
  podcasts: Podcast[];
  onPatchFilters: (patch: Partial<EpisodeFilters>) => void;
}) {
  if (
    filters.status === 'all' &&
    filters.podcastId === 'all' &&
    filters.site === 'all' &&
    !filters.q
  ) {
    return null;
  }

  return (
    <div className="ac-chips">
      <span className="ac-chips-label">Filters</span>
      {filters.status !== 'all' ? (
        <button
          type="button"
          className="ac-chip"
          onClick={() => onPatchFilters({ status: 'all', page: 1 })}
        >
          <span className="ac-chip-dot" style={{ background: STATUS_COLORS[filters.status] }} />
          {STATUS_TABS.find((tab) => tab.key === filters.status)?.label ?? filters.status}
          <X size={11} />
        </button>
      ) : null}
      {filters.podcastId !== 'all' ? (
        <button
          type="button"
          className="ac-chip"
          onClick={() => onPatchFilters({ podcastId: 'all', page: 1 })}
        >
          {podcasts.find((pod) => pod.id === filters.podcastId)?.display_name ?? filters.podcastId}
          <X size={11} />
        </button>
      ) : null}
      {filters.site !== 'all' ? (
        <button
          type="button"
          className="ac-chip"
          onClick={() => onPatchFilters({ site: 'all', page: 1 })}
        >
          {filters.site === 'youtube' ? 'YouTube' : filters.site === 'patreon' ? 'Patreon' : 'RSS'}
          <X size={11} />
        </button>
      ) : null}
      {filters.q ? (
        <button type="button" className="ac-chip" onClick={() => onPatchFilters({ q: '', page: 1 })}>
          “{filters.q}”
          <X size={11} />
        </button>
      ) : null}
      <button
        type="button"
        className="ac-chip ac-chip-clear"
        onClick={() =>
          onPatchFilters({ status: 'all', podcastId: 'all', site: 'all', q: '', page: 1 })
        }
      >
        Clear all
      </button>
    </div>
  );
}
