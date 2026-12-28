'use client';

import React from 'react';
import { BarChart3, Download } from 'lucide-react';
import type { AnalyticsData } from './types';
import { downloadCsv } from './analyticsUtils';
import { ClipRow } from './AnalyticsTables';
import { Button, EmptyState } from './ui';

export default function AnalyticsClipsSection({
  data,
  days,
  onOpenEpisode,
}: {
  data: AnalyticsData;
  days: number;
  onOpenEpisode?: (episodeId: string) => void;
}) {
  return (
    <section className="ac-card">
      <div className="ac-card-header">
        <span className="ac-card-header-icon"><BarChart3 size={15} /></span>
        <h2>Most opened clips</h2>
        <div className="ac-card-actions">
          <Button
            size="sm"
            variant="ghost"
            icon={<Download size={12} />}
            disabled={!data.top_clips.length}
            onClick={() =>
              downloadCsv(
                `palpal-clips-${days}d.csv`,
                ['episode', 'podcast', 'start', 'opens', 'last_opened', 'text'],
                data.top_clips.map((clip) => [
                  clip.episode_title,
                  clip.podcast_name,
                  clip.start_formatted,
                  clip.opens,
                  clip.last_opened,
                  clip.text,
                ]),
              )
            }
          >
            CSV
          </Button>
        </div>
      </div>
      {data.top_clips.length ? (
        <div className="ac-table-wrap">
          <table className="ac-table">
            <thead>
              <tr>
                <th>Clip</th>
                <th>Podcast</th>
                <th>Start</th>
                <th>Opens</th>
                <th>Last opened</th>
              </tr>
            </thead>
            <tbody>
              {data.top_clips.map((clip) => (
                <ClipRow
                  key={`${clip.chunk_id}-${clip.last_opened ?? ''}`}
                  clip={clip}
                  onOpenEpisode={onOpenEpisode}
                />
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <EmptyState
          title="No clip opens yet"
          detail="Outbound watch-link clicks will show up here."
        />
      )}
    </section>
  );
}
