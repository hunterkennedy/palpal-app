import type { EpisodeFilters, JobHistoryFilters, ViewKey } from './types';

export const VIEW_META: Record<ViewKey, { title: string; subtitle: string }> = {
  overview: { title: 'Overview', subtitle: 'Live pipeline control and recent activity' },
  analytics: { title: 'Analytics', subtitle: 'Aggregate search and podcast interest' },
  attention: { title: 'Attention', subtitle: 'Grouped failures and orphaned episodes' },
  episodes: { title: 'Episodes', subtitle: 'Search, inspect, and act on every episode' },
  jobs: { title: 'Jobs', subtitle: 'The worker queue and complete job history' },
  podcasts: { title: 'Podcasts', subtitle: 'Sources, ordering, and per-podcast controls' },
  content: { title: 'Content', subtitle: "What's New entries and search bar placeholders" },
  audit: { title: 'Audit log', subtitle: 'Admin actions, targets, and safe undo' },
  settings: { title: 'Settings', subtitle: 'Pipeline behaviour, scheduler, and danger zone' },
};

export const DEFAULT_EPISODE_FILTERS: EpisodeFilters = {
  status: 'all',
  q: '',
  podcastId: 'all',
  site: 'all',
  sort: 'newest',
  page: 1,
  pageSize: 50,
};

export const DEFAULT_HISTORY_FILTERS: JobHistoryFilters = {
  status: 'all',
  kind: 'all',
  q: '',
  page: 1,
  pageSize: 25,
};

export const KEYBOARD_VIEW_MAP: Record<string, ViewKey> = {
  o: 'overview',
  t: 'analytics',
  a: 'attention',
  e: 'episodes',
  j: 'jobs',
  p: 'podcasts',
  c: 'content',
  l: 'audit',
  s: 'settings',
};
