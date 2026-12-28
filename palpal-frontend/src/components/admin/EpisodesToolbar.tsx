'use client';

import React from 'react';
import { Download, HelpCircle, Search } from 'lucide-react';
import { qs } from './api';
import { STATUS_COLORS, STATUS_TABS, type SavedView } from './episodeViewUtils';
import type { EpisodeDensity } from './useEpisodeViewPrefs';
import type { EpisodeFilters, Podcast } from './types';
import SavedViewsMenu from './SavedViewsMenu';
import DisplayMenu from './DisplayMenu';
import EpisodesFilterChips from './EpisodesFilterChips';
import { Button, Spinner, fmtNumber } from './ui';

export default function EpisodesToolbar({
  filters,
  podcasts,
  counts,
  loading,
  from,
  to,
  total,
  searchRef,
  qInput,
  onQInputChange,
  onPatchFilters,
  savedViews,
  density,
  visibleColumns,
  onUpdateDisplay,
  onDeleteView,
  onSaveView,
  onOpenGlossary,
}: {
  filters: EpisodeFilters;
  podcasts: Podcast[];
  counts: Record<string, number>;
  loading: boolean;
  from: number;
  to: number;
  total: number;
  searchRef: React.RefObject<HTMLInputElement | null>;
  qInput: string;
  onQInputChange: (value: string) => void;
  onPatchFilters: (patch: Partial<EpisodeFilters>) => void;
  savedViews: SavedView[];
  density: EpisodeDensity;
  visibleColumns: Set<string>;
  onUpdateDisplay: (density: EpisodeDensity, columns: Set<string>) => void;
  onDeleteView: (id: string) => void;
  onSaveView: (name: string) => void;
  onOpenGlossary: () => void;
}) {
  return (
    <>
      <div className="ac-tabs">
        {STATUS_TABS.map((tab) => {
          const count = counts[tab.key] ?? 0;
          return (
            <button
              key={tab.key}
              className={`ac-tab ${filters.status === tab.key ? 'is-active' : ''}`}
              onClick={() => onPatchFilters({ status: tab.key, page: 1 })}
            >
              <span
                className="ac-tab-dot"
                style={{ background: STATUS_COLORS[tab.key] ?? 'var(--ac-muted)' }}
              />
              {tab.label}
              <span className="ac-tab-count">{fmtNumber(count)}</span>
            </button>
          );
        })}
      </div>

      <div className="ac-toolbar">
        <div className="ac-search">
          <Search size={14} />
          <input
            ref={searchRef}
            className="ac-input"
            placeholder="Filter by title, podcast, or source…"
            value={qInput}
            onChange={(e) => onQInputChange(e.target.value)}
          />
        </div>

        <select
          className="ac-select"
          value={filters.podcastId}
          onChange={(e) => onPatchFilters({ podcastId: e.target.value, page: 1 })}
        >
          <option value="all">All podcasts</option>
          {podcasts.map((pod) => (
            <option key={pod.id} value={pod.id}>
              {pod.display_name}
            </option>
          ))}
        </select>

        <select
          className="ac-select"
          value={filters.site}
          onChange={(e) => onPatchFilters({ site: e.target.value, page: 1 })}
        >
          <option value="all">All sources</option>
          <option value="youtube">YouTube</option>
          <option value="patreon">Patreon</option>
          <option value="rss">RSS</option>
        </select>

        <select
          className="ac-select"
          value={filters.sort}
          onChange={(e) => onPatchFilters({ sort: e.target.value, page: 1 })}
        >
          <option value="newest">Newest first</option>
          <option value="oldest">Oldest first</option>
          <option value="updated">Recently updated</option>
          <option value="status">Status</option>
          <option value="title">Title</option>
          <option value="duration">Duration</option>
        </select>

        <SavedViewsMenu
          savedViews={savedViews}
          onApply={(patch) => onPatchFilters({ ...patch, page: 1 })}
          onDelete={onDeleteView}
          onSave={onSaveView}
        />

        <DisplayMenu
          density={density}
          visibleColumns={visibleColumns}
          onChange={onUpdateDisplay}
        />

        <Button
          size="sm"
          variant="ghost"
          icon={<HelpCircle size={12} />}
          onClick={onOpenGlossary}
          title="What the episode statuses mean"
        />

        <Button
          size="sm"
          variant="ghost"
          icon={<Download size={12} />}
          onClick={() =>
            window.open(
              `/api/admin/episodes/export${qs({
                status: filters.status,
                podcast_id: filters.podcastId,
                site: filters.site,
                q: filters.q,
                sort: filters.sort,
              })}`,
              '_blank',
              'noopener,noreferrer',
            )
          }
        >
          CSV
        </Button>

        <div className="ac-row-end ac-tiny ac-subtle">
          {loading ? <Spinner /> : null}
          {fmtNumber(from)}–{fmtNumber(to)} of {fmtNumber(total)}
        </div>
      </div>

      <EpisodesFilterChips
        filters={filters}
        podcasts={podcasts}
        onPatchFilters={onPatchFilters}
      />
    </>
  );
}
