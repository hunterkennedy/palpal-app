'use client';

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { api, qs } from './api';
import type {
  AttentionData,
  AuditEntry,
  EpisodePage,
  EpisodeFilters,
  JobHistoryFilters,
  JobHistoryPage,
  JobsPage,
  Overview,
  Podcast,
  ViewKey,
  WhatsNewEntry,
} from './types';
import { useAdminLive, type BumpKey } from './useAdminLive';
import type { ToastFn } from './useToasts';

export function useAdminConsoleData({
  view,
  episodeFilters,
  historyFilters,
  showIgnoredAttention,
  activeJobsPage,
  setActiveJobsPage,
  patchEpisodeFilters,
  patchHistoryFilters,
  drawerEpisodeId,
  drawerJobId,
  toast,
}: {
  view: ViewKey;
  episodeFilters: EpisodeFilters;
  historyFilters: JobHistoryFilters;
  showIgnoredAttention: boolean;
  activeJobsPage: number;
  setActiveJobsPage: React.Dispatch<React.SetStateAction<number>>;
  patchEpisodeFilters: (patch: Partial<EpisodeFilters>) => void;
  patchHistoryFilters: (patch: Partial<JobHistoryFilters>) => void;
  drawerEpisodeId: string | null;
  drawerJobId: string | null;
  toast: ToastFn;
}) {
  const [overview, setOverview] = useState<Overview | null>(null);
  const [podcasts, setPodcasts] = useState<Podcast[] | null>(null);
  const [episodePage, setEpisodePage] = useState<EpisodePage | null>(null);
  const [jobsPage, setJobsPage] = useState<JobsPage | null>(null);
  const [jobHistory, setJobHistory] = useState<JobHistoryPage | null>(null);
  const [updates, setUpdates] = useState<WhatsNewEntry[] | null>(null);
  const [placeholders, setPlaceholders] = useState<string[] | null>(null);
  const [attentionData, setAttentionData] = useState<AttentionData | null>(null);
  const [attentionLoading, setAttentionLoading] = useState(false);
  const [auditEntries, setAuditEntries] = useState<AuditEntry[] | null>(null);
  const [auditLoading, setAuditLoading] = useState(false);

  const [overviewLoading, setOverviewLoading] = useState(true);
  const [podcastsLoading, setPodcastsLoading] = useState(true);
  const [episodesLoading, setEpisodesLoading] = useState(true);
  const [jobsLoading, setJobsLoading] = useState(true);
  const [historyLoading, setHistoryLoading] = useState(true);
  const [contentLoading, setContentLoading] = useState(true);

  const overviewLoadedRef = useRef(false);
  const overviewAbortRef = useRef<AbortController | null>(null);

  // Only bump data keys that the active view (or an open drawer) consumes.
  // Other views fetch fresh data when navigated to, so this keeps SSE updates
  // targeted instead of refetching everything on every table change.
  const liveScope = useMemo<BumpKey[]>(() => {
    const keys = new Set<BumpKey>();
    switch (view) {
      case 'overview':
      case 'settings':
        keys.add('overview');
        if (view === 'settings') keys.add('settings');
        break;
      case 'attention':
        keys.add('episodes');
        break;
      case 'episodes':
        keys.add('episodes');
        keys.add('podcasts');
        break;
      case 'jobs':
        keys.add('jobs');
        break;
      case 'podcasts':
        keys.add('podcasts');
        keys.add('jobs');
        break;
      case 'content':
        keys.add('content');
        break;
      case 'audit':
        keys.add('audit');
        break;
      case 'analytics':
        break;
    }
    if (!overview) keys.add('overview');
    if (drawerEpisodeId) keys.add('episodes');
    if (drawerJobId) keys.add('jobs');
    return Array.from(keys);
  }, [view, overview, drawerEpisodeId, drawerJobId]);

  const live = useAdminLive(liveScope);
  const { bumps } = live;

  // On the Podcasts page, source "last discovery" rows should update when a
  // discover job finishes. Elsewhere, don't refetch the podcast list on every
  // job-progress tick.
  const podcastJobsTick = view === 'podcasts' ? bumps.jobs : 0;

  // ------------------------------------------------------------------ data
  const loadOverview = useCallback(() => {
    overviewAbortRef.current?.abort();
    const controller = new AbortController();
    overviewAbortRef.current = controller;
    setOverviewLoading(true);
    api<Overview>('/admin/overview', { signal: controller.signal })
      .then((data) => {
        if (controller.signal.aborted) return;
        overviewLoadedRef.current = true;
        setOverview(data);
      })
      .catch((error: Error) => {
        if (controller.signal.aborted) return;
        toast('Could not load overview', 'error', { detail: error.message });
      })
      .finally(() => {
        if (controller.signal.aborted) return;
        if (overviewAbortRef.current === controller) overviewAbortRef.current = null;
        setOverviewLoading(false);
      });
  }, [toast]);

  useEffect(() => {
    return () => {
      overviewAbortRef.current?.abort();
    };
  }, []);

  useEffect(() => {
    const relevant = view === 'overview' || view === 'settings';
    if (!relevant && overviewLoadedRef.current) return;
    // Keep an in-flight initial load running if the URL switches to another
    // view; otherwise every deep link would cancel and duplicate it.
    if (!relevant && overviewAbortRef.current) return;
    loadOverview();
  }, [view, bumps.overview, loadOverview]);

  useEffect(() => {
    if (view !== 'attention') return;
    const controller = new AbortController();
    setAttentionLoading(true);
    api<AttentionData>(
      `/admin/attention${showIgnoredAttention ? '?include_ignored=true' : ''}`,
      { signal: controller.signal },
    )
      .then((data) => {
        if (!controller.signal.aborted) setAttentionData(data);
      })
      .catch((error: Error) => {
        if (!controller.signal.aborted) {
          toast('Could not load attention inbox', 'error', { detail: error.message });
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setAttentionLoading(false);
      });
    return () => {
      controller.abort();
    };
  }, [bumps.episodes, view, showIgnoredAttention, toast]);

  useEffect(() => {
    if (view !== 'audit') return;
    const controller = new AbortController();
    setAuditLoading(true);
    api<AuditEntry[]>('/admin/audit?limit=200', { signal: controller.signal })
      .then((data) => {
        if (!controller.signal.aborted) setAuditEntries(data);
      })
      .catch((error: Error) => {
        if (!controller.signal.aborted) {
          toast('Could not load audit log', 'error', { detail: error.message });
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setAuditLoading(false);
      });
    return () => {
      controller.abort();
    };
  }, [view, bumps.audit, toast]);

  useEffect(() => {
    if (view !== 'episodes' && view !== 'podcasts') return;
    const controller = new AbortController();
    setPodcastsLoading(true);
    api<Podcast[]>('/admin/podcasts', { signal: controller.signal })
      .then((data) => {
        if (!controller.signal.aborted) setPodcasts(data);
      })
      .catch((error: Error) => {
        if (!controller.signal.aborted) {
          toast('Could not load podcasts', 'error', { detail: error.message });
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setPodcastsLoading(false);
      });
    return () => {
      controller.abort();
    };
  }, [bumps.podcasts, podcastJobsTick, view, toast]);

  useEffect(() => {
    if (view !== 'episodes') return;
    const controller = new AbortController();
    setEpisodesLoading(true);
    const query = qs({
      status: episodeFilters.status,
      podcast_id: episodeFilters.podcastId,
      site: episodeFilters.site,
      q: episodeFilters.q,
      sort: episodeFilters.sort,
      page: episodeFilters.page,
      page_size: episodeFilters.pageSize,
    });
    api<EpisodePage>(`/admin/episodes${query}`, { signal: controller.signal })
      .then((data) => {
        if (controller.signal.aborted) return;
        if (data.episodes.length === 0 && data.total > 0 && episodeFilters.page > 1) {
          patchEpisodeFilters({
            page: Math.max(1, Math.ceil(data.total / episodeFilters.pageSize)),
          });
          return;
        }
        setEpisodePage(data);
      })
      .catch((error: Error) => {
        if (!controller.signal.aborted) {
          toast('Could not load episodes', 'error', { detail: error.message });
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setEpisodesLoading(false);
      });
    return () => {
      controller.abort();
    };
  }, [bumps.episodes, episodeFilters, view, toast, patchEpisodeFilters]);

  useEffect(() => {
    if (view !== 'jobs') return;
    const controller = new AbortController();
    setJobsLoading(true);
    api<JobsPage>(`/admin/jobs?page=${activeJobsPage}&page_size=100`, {
      signal: controller.signal,
    })
      .then((data) => {
        if (controller.signal.aborted) return;
        if (data.active.length === 0 && data.active_total > 0 && activeJobsPage > 1) {
          setActiveJobsPage(Math.max(1, Math.ceil(data.active_total / data.page_size)));
          return;
        }
        setJobsPage(data);
      })
      .catch((error: Error) => {
        if (!controller.signal.aborted) {
          toast('Could not load job queue', 'error', { detail: error.message });
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setJobsLoading(false);
      });
    return () => {
      controller.abort();
    };
  }, [bumps.jobs, view, activeJobsPage, setActiveJobsPage, toast]);

  useEffect(() => {
    if (view !== 'jobs') return;
    const controller = new AbortController();
    setHistoryLoading(true);
    const query = qs({
      status: historyFilters.status,
      kind: historyFilters.kind,
      q: historyFilters.q,
      page: historyFilters.page,
      page_size: historyFilters.pageSize,
    });
    api<JobHistoryPage>(`/admin/jobs/history${query}`, { signal: controller.signal })
      .then((data) => {
        if (controller.signal.aborted) return;
        if (data.jobs.length === 0 && data.total > 0 && historyFilters.page > 1) {
          patchHistoryFilters({
            page: Math.max(1, Math.ceil(data.total / historyFilters.pageSize)),
          });
          return;
        }
        setJobHistory(data);
      })
      .catch((error: Error) => {
        if (!controller.signal.aborted) {
          toast('Could not load job history', 'error', { detail: error.message });
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setHistoryLoading(false);
      });
    return () => {
      controller.abort();
    };
  }, [bumps.jobs, historyFilters, view, toast, patchHistoryFilters]);

  useEffect(() => {
    if (view !== 'content') return;
    const controller = new AbortController();
    setContentLoading(true);
    Promise.all([
      api<WhatsNewEntry[]>('/whats-new?fresh=1', { signal: controller.signal }),
      api<string[]>('/search-placeholders?fresh=1', { signal: controller.signal }),
    ])
      .then(([entries, placeholderItems]) => {
        if (!controller.signal.aborted) {
          setUpdates(entries);
          setPlaceholders(placeholderItems);
        }
      })
      .catch((error: Error) => {
        if (!controller.signal.aborted) {
          toast('Could not load content', 'error', { detail: error.message });
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setContentLoading(false);
      });
    return () => {
      controller.abort();
    };
  }, [bumps.content, view, toast]);

  return {
    overview,
    overviewLoading,
    podcasts,
    podcastsLoading,
    episodePage,
    episodesLoading,
    jobsPage,
    jobsLoading,
    jobHistory,
    historyLoading,
    updates,
    placeholders,
    contentLoading,
    attentionData,
    attentionLoading,
    auditEntries,
    auditLoading,
    live,
  };
}
