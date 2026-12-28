'use client';

import React from 'react';
import {
  Ban,
  Eye,
  Play,
  RefreshCw,
  RotateCcw,
  Trash2,
} from 'lucide-react';
import { useAdmin } from './AdminContext';
import type { Episode, EpisodeFilters } from './types';
import { siteBadge, stageFor } from './episodeViewUtils';
import {
  Badge,
  Button,
  EmptyState,
  ProgressBar,
  Spinner,
  fmtDuration,
  episodeUrl,
} from './ui';

export default function EpisodesTable({
  episodes,
  loading,
  selected,
  allMatching,
  activeRow,
  visibleColumns,
  density,
  onOpenEpisode,
  onPatchFilters,
  onToggleSelect,
  onClearSelection,
  onSetAllMatching,
}: {
  episodes: Episode[];
  loading: boolean;
  selected: Set<string>;
  allMatching: boolean;
  activeRow: number;
  visibleColumns: Set<string>;
  density: 'comfortable' | 'compact';
  onOpenEpisode: (episode: Episode) => void;
  onPatchFilters: (patch: Partial<EpisodeFilters>) => void;
  onToggleSelect: (id: string, checked: boolean) => void;
  onClearSelection: () => void;
  onSetAllMatching: (next: boolean) => void;
}) {
  const admin = useAdmin();
  const allOnPageSelected = episodes.length > 0 && episodes.every((ep) => selected.has(ep.id));
  const someOnPageSelected = episodes.some((ep) => selected.has(ep.id));
  const columnCount = 3 + visibleColumns.size;

  return (
    <div className="ac-table-wrap">
      <table className={`ac-table ac-episodes-table ${density === 'compact' ? 'is-compact' : ''}`}>
        <thead>
          <tr>
            <th className="is-check">
              <input
                type="checkbox"
                className="ac-check"
                checked={allMatching || allOnPageSelected}
                ref={(el) => {
                  if (el) el.indeterminate = !allMatching && someOnPageSelected && !allOnPageSelected;
                }}
                onChange={(e) => {
                  if (allMatching) {
                    onSetAllMatching(false);
                    onClearSelection();
                    if (e.target.checked) {
                      episodes.forEach((ep) => onToggleSelect(ep.id, true));
                    }
                    return;
                  }
                  if (e.target.checked) {
                    episodes.forEach((ep) => onToggleSelect(ep.id, true));
                  } else {
                    episodes.forEach((ep) => onToggleSelect(ep.id, false));
                  }
                }}
              />
            </th>
            <th>episode</th>
            {visibleColumns.has('podcast') ? <th>podcast</th> : null}
            {visibleColumns.has('status') ? <th>status</th> : null}
            {visibleColumns.has('published') ? <th>published</th> : null}
            {visibleColumns.has('length') ? <th>length</th> : null}
            <th />
          </tr>
        </thead>
        <tbody>
          {loading && episodes.length === 0 ? (
            <tr>
              <td colSpan={columnCount}>
                <div style={{ padding: 30, textAlign: 'center' }}>
                  <Spinner size={18} />
                </div>
              </td>
            </tr>
          ) : episodes.length === 0 ? (
            <tr>
              <td colSpan={columnCount}>
                <EmptyState
                  title="No episodes match"
                  detail="Try a different status, podcast, source, or search term."
                  action={
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={() =>
                        onPatchFilters({
                          status: 'all',
                          podcastId: 'all',
                          site: 'all',
                          q: '',
                          page: 1,
                        })
                      }
                    >
                      Clear filters
                    </Button>
                  }
                />
              </td>
            </tr>
          ) : (
            episodes.map((ep, rowIndex) => {
              const isSelected = allMatching || selected.has(ep.id);
              const stage = stageFor(ep);
              const url = episodeUrl(ep);
              return (
                <tr
                  key={ep.id}
                  data-row-index={rowIndex}
                  className={`${isSelected ? 'is-selected' : ''} ${ep.blacklisted ? 'is-dim' : ''} ${rowIndex === activeRow ? 'is-active-row' : ''} is-clickable`}
                  onClick={() => onOpenEpisode(ep)}
                >
                  <td className="is-check" onClick={(e) => e.stopPropagation()}>
                    <input
                      type="checkbox"
                      className="ac-check"
                      checked={isSelected}
                      onChange={(e) => {
                        if (allMatching) {
                          onSetAllMatching(false);
                          onClearSelection();
                          onToggleSelect(ep.id, e.target.checked);
                        } else {
                          onToggleSelect(ep.id, e.target.checked);
                        }
                      }}
                    />
                  </td>
                  <td>
                    {url ? (
                      <a
                        className="ac-row-title"
                        href={url}
                        target="_blank"
                        rel="noreferrer"
                        title={ep.title}
                        onClick={(e) => e.stopPropagation()}
                      >
                        {ep.title || '(untitled)'}
                      </a>
                    ) : (
                      <span className="ac-row-title" title={ep.title}>
                        {ep.title || '(untitled)'}
                      </span>
                    )}
                    {ep.error_message ? (
                      <span className="ac-row-sub is-error" title={ep.error_message}>
                        {ep.error_message}
                      </span>
                    ) : stage ? (
                      <span className="ac-row-sub">
                        {stage.label}
                        {stage.percent !== undefined ? ` · ${stage.percent.toFixed(0)}%` : ''}
                        {ep.active_job?.claimed_by_worker ? ` · ${ep.active_job.claimed_by_worker.slice(0, 8)}` : ''}
                      </span>
                    ) : (
                      <span className="ac-row-sub">
                        {ep.source_name}
                        {ep.updated_at ? ` · updated ${new Date(ep.updated_at).toLocaleDateString()}` : ''}
                      </span>
                    )}
                    {stage && stage.percent !== undefined ? (
                      <div style={{ maxWidth: 360, marginTop: 4 }} onClick={(e) => e.stopPropagation()}>
                        <ProgressBar percent={stage.percent} height={4} />
                      </div>
                    ) : null}
                  </td>
                  {visibleColumns.has('podcast') ? (
                    <td data-label="Podcast">
                      <button
                        type="button"
                        className="ac-linklike"
                        title={`Filter to ${ep.podcast_name}`}
                        onClick={(e) => {
                          e.stopPropagation();
                          onPatchFilters({ podcastId: ep.podcast_id, page: 1 });
                        }}
                      >
                        {ep.podcast_name}
                      </button>
                      <div className="ac-row" style={{ gap: 4, marginTop: 2 }}>
                        {siteBadge(ep.site)}
                      </div>
                    </td>
                  ) : null}
                  {visibleColumns.has('status') ? (
                    <td data-label="Status">
                      <Badge>{ep.status}</Badge>
                      {ep.blacklisted ? (
                        <span style={{ marginLeft: 4 }}>
                          <Badge tone="orange" title="Blacklisted">
                            ⊘
                          </Badge>
                        </span>
                      ) : null}
                    </td>
                  ) : null}
                  {visibleColumns.has('published') ? (
                    <td className="ac-cell-muted" data-label="Published">
                      {ep.publication_date ?? '—'}
                    </td>
                  ) : null}
                  {visibleColumns.has('length') ? (
                    <td className="ac-cell-muted" data-label="Length">
                      {fmtDuration(ep.duration_seconds)}
                    </td>
                  ) : null}
                  <td className="is-actions" data-label="Actions" onClick={(e) => e.stopPropagation()}>
                    <div className="ac-row-actions">
                      {ep.status === 'discovered' ? (
                        <button
                          className="ac-icon-btn"
                          title="Process now"
                          onClick={() => admin.episodeAction('process', ep.id)}
                        >
                          <Play size={13} />
                        </button>
                      ) : null}
                      {ep.status === 'failed' || ep.status === 'downloading' ? (
                        <button
                          className="ac-icon-btn"
                          title="Retry"
                          onClick={() => admin.episodeAction('retry', ep.id)}
                        >
                          <RotateCcw size={13} />
                        </button>
                      ) : null}
                      {ep.status === 'processed' ? (
                        <button
                          className="ac-icon-btn"
                          title="Re-transcribe"
                          onClick={() => admin.episodeAction('retranscribe', ep.id)}
                        >
                          <RefreshCw size={13} />
                        </button>
                      ) : null}
                      <button
                        className="ac-icon-btn"
                        title={ep.blacklisted ? 'Remove blacklist' : 'Blacklist'}
                        onClick={() => admin.episodeAction(ep.blacklisted ? 'unblacklist' : 'blacklist', ep.id)}
                      >
                        <Ban size={13} />
                      </button>
                      <button
                        className="ac-icon-btn is-danger"
                        title="Delete"
                        onClick={() =>
                          admin.confirm({
                            title: 'Delete episode?',
                            message: (
                              <>
                                Permanently delete <strong>{ep.title || '(untitled)'}</strong>, its
                                search chunks, and its stored transcript. This cannot be undone.
                              </>
                            ),
                            confirmLabel: 'Delete',
                            tone: 'danger',
                            onConfirm: async () => {
                              await admin.episodeAction('delete', ep.id);
                            },
                          })
                        }
                      >
                        <Trash2 size={13} />
                      </button>
                      <button className="ac-icon-btn" title="Details" onClick={() => onOpenEpisode(ep)}>
                        <Eye size={13} />
                      </button>
                    </div>
                  </td>
                </tr>
              );
            })
          )}
        </tbody>
      </table>
    </div>
  );
}
