import { Badge, titleCase } from './ui';
import type { Episode, EpisodeFilters } from './types';

export const STATUS_COLORS: Record<string, string> = {
  all: 'var(--ac-muted)',
  attention: 'var(--ac-red)',
  discovered: 'var(--ac-blue)',
  downloading: 'var(--ac-yellow)',
  processed: 'var(--ac-green)',
  failed: 'var(--ac-red)',
  orphaned: '#94a3b8',
  blacklisted: 'var(--ac-accent)',
};

export const STATUS_TABS: Array<{ key: string; label: string }> = [
  { key: 'all', label: 'All' },
  { key: 'attention', label: 'Attention' },
  { key: 'discovered', label: 'Discovered' },
  { key: 'downloading', label: 'In flight' },
  { key: 'processed', label: 'Processed' },
  { key: 'failed', label: 'Failed' },
  { key: 'orphaned', label: 'Orphaned' },
  { key: 'blacklisted', label: 'Blacklisted' },
];

export interface SavedView {
  id: string;
  name: string;
  filters: Partial<EpisodeFilters>;
}

export function siteBadge(site: string) {
  if (site === 'patreon') return <Badge tone="orange">patreon</Badge>;
  if (site === 'rss') return <Badge tone="purple">rss</Badge>;
  return <Badge tone="red">yt</Badge>;
}

export function stageFor(episode: Episode): { label: string; percent?: number } | null {
  const job = episode.active_job;
  if (!job) return null;
  const progress = job.progress ?? {};
  const stage = progress.stage || (job.status === 'pending' ? 'queued' : 'working');
  return {
    label: stage === 'downloading' ? 'Downloading' : titleCase(stage),
    percent: progress.percent,
  };
}
