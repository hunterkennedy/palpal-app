'use client';

import React from 'react';
import type { Podcast } from './types';
import { fmtNumber } from './ui';

function MiniStat({
  label,
  value,
  tone,
  onClick,
}: {
  label: string;
  value: number;
  tone?: string;
  onClick?: () => void;
}) {
  return (
    <button
      className="ac-stat is-clickable"
      style={{ padding: '8px 10px' }}
      onClick={onClick}
    >
      <span className={`ac-stat-value ${tone === 'red' ? 'ac-danger-text' : ''}`} style={{ fontSize: 17 }}>
        {fmtNumber(value)}
      </span>
      <span className="ac-stat-label">{label}</span>
    </button>
  );
}

export default function PodcastStatGrid({
  selected,
  onOpenEpisodes,
}: {
  selected: Podcast;
  onOpenEpisodes: (podcastId: string, status: string) => void;
}) {
  const problems = (selected.failed ?? 0) + (selected.orphaned ?? 0);
  return (
    <div className="ac-grid ac-grid-5" style={{ marginBottom: 14 }}>
      <MiniStat label="total" value={selected.total} onClick={() => onOpenEpisodes(selected.id, 'all')} />
      <MiniStat label="queued" value={selected.discovered} onClick={() => onOpenEpisodes(selected.id, 'discovered')} />
      <MiniStat label="in flight" value={selected.downloading} onClick={() => onOpenEpisodes(selected.id, 'downloading')} />
      <MiniStat label="processed" value={selected.processed} onClick={() => onOpenEpisodes(selected.id, 'processed')} />
      <MiniStat
        label="problems"
        value={problems}
        tone={problems > 0 ? 'red' : undefined}
        onClick={() => onOpenEpisodes(selected.id, 'attention')}
      />
    </div>
  );
}
