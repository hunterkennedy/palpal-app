'use client';

import React from 'react';
import type {
  AnalyticsClip,
  AnalyticsFeatureUsage,
  AnalyticsSearchOption,
} from './types';
import { pct } from './analyticsUtils';
import { EmptyState, fmtNumber, fmtRelative } from './ui';

export function SearchOptionUsage({
  rows,
  totalSearches,
}: {
  rows: AnalyticsSearchOption[];
  totalSearches: number;
}) {
  const dimensions: Array<{ key: string; label: string }> = [
    { key: 'podcast_scope', label: 'Podcast scope' },
    { key: 'date_range', label: 'Date range' },
    { key: 'group_by', label: 'Grouping' },
  ];
  if (!rows.length) {
    return (
      <EmptyState
        title="No search filter data yet"
        detail="Filter usage is recorded with new searches after this update."
      />
    );
  }
  return (
    <div className="ac-grid ac-grid-3" style={{ alignItems: 'start' }}>
      {dimensions.map((dimension) => {
        const values = rows
          .filter((row) => row.dimension === dimension.key)
          .sort((a, b) => b.searches - a.searches);
        return (
          <div key={dimension.key}>
            <div className="ac-tiny ac-subtle" style={{ marginBottom: 8, textTransform: 'uppercase', letterSpacing: '0.08em' }}>
              {dimension.label}
            </div>
            {values.length ? (
              <div className="ac-table-wrap">
                <table className="ac-table">
                  <thead>
                    <tr>
                      <th>Option</th>
                      <th>Searches</th>
                      <th>Share</th>
                    </tr>
                  </thead>
                  <tbody>
                    {values.map((row) => (
                      <tr key={`${row.dimension}:${row.value}`}>
                        <td><span className="ac-row-title">{row.value}</span></td>
                        <td className="ac-cell-mono">{fmtNumber(row.searches)}</td>
                        <td className="ac-cell-mono">
                          {totalSearches ? pct(row.searches / totalSearches) : '0%'}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <div className="ac-tiny ac-muted">No data</div>
            )}
          </div>
        );
      })}
    </div>
  );
}

export function FeatureUsageTable({
  rows,
  totalSearches,
}: {
  rows: AnalyticsFeatureUsage[];
  totalSearches: number;
}) {
  if (!rows.length) {
    return (
      <EmptyState
        title="No feature usage recorded yet"
        detail="Feature events will appear here as visitors use the app."
      />
    );
  }
  return (
    <div className="ac-table-wrap">
      <table className="ac-table">
        <thead>
          <tr>
            <th>Feature</th>
            <th>Action</th>
            <th>Events</th>
            <th>Per 100 searches</th>
            <th>Visitor-days</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={`${row.feature}:${row.action}`}>
              <td><span className="ac-row-title">{row.feature}</span></td>
              <td><span className="ac-cell-mono">{row.action}</span></td>
              <td className="ac-cell-mono">{fmtNumber(row.events)}</td>
              <td className="ac-cell-mono">
                {totalSearches ? ((row.events / totalSearches) * 100).toFixed(1) : '—'}
              </td>
              <td className="ac-cell-mono">{fmtNumber(row.unique_visitor_days)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function ClipRow({
  clip,
  onOpenEpisode,
}: {
  clip: AnalyticsClip;
  onOpenEpisode?: (episodeId: string) => void;
}) {
  const content = (
    <>
      <span className="ac-row-title">{clip.episode_title || 'Episode removed'}</span>
      {clip.text ? <span className="ac-row-sub">{clip.text}</span> : null}
    </>
  );

  return (
    <tr>
      <td>
        {onOpenEpisode && clip.episode_id ? (
          <button
            type="button"
            className="ac-link-button"
            onClick={() => onOpenEpisode(clip.episode_id as string)}
          >
            {content}
          </button>
        ) : (
          content
        )}
      </td>
      <td>{clip.podcast_name}</td>
      <td className="ac-cell-mono">{clip.start_formatted || '—'}</td>
      <td className="ac-cell-mono">{fmtNumber(clip.opens)}</td>
      <td className="ac-cell-muted">
        {clip.last_opened ? fmtRelative(clip.last_opened) : '—'}
      </td>
    </tr>
  );
}
