'use client';

import React from 'react';
import { AlertTriangle, Download, MousePointerClick } from 'lucide-react';
import type { AnalyticsData } from './types';
import { downloadCsv, pct } from './analyticsUtils';
import { Button, EmptyState, fmtNumber, fmtRelative } from './ui';

export default function AnalyticsPodcastSections({
  data,
  days,
  onOpenPodcastEpisodes,
}: {
  data: AnalyticsData;
  days: number;
  onOpenPodcastEpisodes: (podcastId: string) => void;
}) {
  return (
    <>
      <section className="ac-card">
        <div className="ac-card-header">
          <span className="ac-card-header-icon"><MousePointerClick size={15} /></span>
          <h2>Podcast interest</h2>
          <div className="ac-card-actions">
            <Button
              size="sm"
              variant="ghost"
              icon={<Download size={12} />}
              onClick={() =>
                downloadCsv(
                  `palpal-podcasts-${days}d.csv`,
                  ['podcast_id', 'podcast', 'enabled', 'impressions', 'filtered_searches', 'opens', 'open_rate', 'last_open'],
                  data.podcasts.map((row) => [
                    row.podcast_id,
                    row.display_name,
                    row.enabled,
                    row.impressions,
                    row.filtered_searches,
                    row.opens,
                    row.open_rate,
                    row.last_open,
                  ]),
                )
              }
            >
              CSV
            </Button>
          </div>
        </div>
        <p className="ac-tiny ac-subtle" style={{ marginTop: -8, marginBottom: 12 }}>
          Impressions = appeared in the top 10 results. Opens = outbound watch link clicks.
          Open rate = opens / impressions.
        </p>
        {data.podcasts.length ? (
          <div className="ac-table-wrap">
            <table className="ac-table">
              <thead>
                <tr>
                  <th>Podcast</th>
                  <th>Impressions</th>
                  <th>Filtered searches</th>
                  <th>Opens</th>
                  <th>Open rate</th>
                  <th>Last open</th>
                </tr>
              </thead>
              <tbody>
                {data.podcasts.map((podcast) => (
                  <tr key={podcast.podcast_id}>
                    <td>
                      <span className="ac-row-title">{podcast.display_name}</span>
                      <span className="ac-row-sub">
                        {podcast.enabled ? 'enabled' : 'disabled'} · {podcast.podcast_id}
                      </span>
                    </td>
                    <td className="ac-cell-mono">{fmtNumber(podcast.impressions)}</td>
                    <td className="ac-cell-mono">{fmtNumber(podcast.filtered_searches)}</td>
                    <td className="ac-cell-mono">{fmtNumber(podcast.opens)}</td>
                    <td className="ac-cell-mono">{pct(podcast.open_rate)}</td>
                    <td className="ac-cell-muted">
                      {podcast.last_open ? fmtRelative(podcast.last_open) : 'never'}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <EmptyState title="No podcasts found" />
        )}
      </section>

      {data.review_candidates.length ? (
        <section className="ac-card">
          <div className="ac-card-header">
            <span className="ac-card-header-icon" style={{ color: 'var(--ac-yellow)' }}>
              <AlertTriangle size={15} />
            </span>
            <h2>Review candidates</h2>
          </div>
          <div className="ac-callout is-warning" style={{ marginBottom: 12 }}>
            These podcasts appeared in results but had no outbound opens in the selected range.
            Small samples can be misleading, so use this as a prompt to review, not an automatic
            removal rule.
          </div>
          <div className="ac-table-wrap">
            <table className="ac-table">
              <thead>
                <tr>
                  <th>Podcast</th>
                  <th>Impressions</th>
                  <th>Filtered searches</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {data.review_candidates.map((podcast) => (
                  <tr key={podcast.podcast_id}>
                    <td>
                      <span className="ac-row-title">{podcast.display_name}</span>
                      <span className="ac-row-sub">{podcast.podcast_id}</span>
                    </td>
                    <td className="ac-cell-mono">{fmtNumber(podcast.impressions)}</td>
                    <td className="ac-cell-mono">{fmtNumber(podcast.filtered_searches)}</td>
                    <td className="is-actions">
                      <Button
                        size="sm"
                        variant="ghost"
                        onClick={() => onOpenPodcastEpisodes(podcast.podcast_id)}
                      >
                        Episodes
                      </Button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      ) : null}
    </>
  );
}
