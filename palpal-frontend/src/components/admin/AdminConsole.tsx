'use client';

import React, {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import {
  Activity,
  AlertTriangle,
  BarChart3,
  Bot,
  Command,
  History,
  LayoutDashboard,
  ListChecks,
  LogOut,
  Megaphone,
  Mic2,
  Pause,
  Play,
  RefreshCw,
  SlidersHorizontal,
} from 'lucide-react';
import { AdminContext, type AdminApi } from './AdminContext';
import { api, qs } from './api';
import type {
  ActionResult,
  AttentionData,
  AuditEntry,
  Episode,
  EpisodeFilters,
  EpisodePage,
  JobHistoryFilters,
  JobHistoryPage,
  JobsPage,
  Overview,
  Podcast,
  ViewKey,
} from './types';
import { useAdminLive, type BumpKey } from './useAdminLive';
import {
  Button,
  ConfirmDialog,
  KeyHint,
  Spinner,
  ToastViewport,
  fmtEta,
  fmtRelative,
  type ConfirmRequest,
  type ToastItem,
} from './ui';
import OverviewView from './OverviewView';
import AnalyticsView from './AnalyticsView';
import AttentionView from './AttentionView';
import EpisodesView from './EpisodesView';
import JobsView from './JobsView';
import PodcastsView from './PodcastsView';
import ContentView from './ContentView';
import AuditView from './AuditView';
import SettingsView from './SettingsView';
import EpisodeDrawer from './EpisodeDrawer';
import JobDrawer from './JobDrawer';
import CommandPalette, { type CommandItem } from './CommandPalette';

const VIEW_META: Record<ViewKey, { title: string; subtitle: string }> = {
  overview: { title: 'Overview', subtitle: 'Live pipeline control and recent activity' },
  analytics: { title: 'Analytics', subtitle: 'Aggregate search and podcast interest' },
  attention: { title: 'Attention', subtitle: 'Grouped failures and orphaned episodes' },
  episodes: { title: 'Episodes', subtitle: 'Search, inspect, and act on every episode' },
  jobs: { title: 'Jobs', subtitle: 'The worker queue and complete job history' },
  podcasts: { title: 'Podcasts', subtitle: 'Sources, ordering, and per-podcast controls' },
  content: { title: 'Content', subtitle: 'Search bar placeholders' },
  audit: { title: 'Audit log', subtitle: 'Admin actions, targets, and safe undo' },
  settings: { title: 'Settings', subtitle: 'Pipeline behaviour, scheduler, and danger zone' },
};

const DEFAULT_EPISODE_FILTERS: EpisodeFilters = {
  status: 'all',
  q: '',
  podcastId: 'all',
  site: 'all',
  sort: 'newest',
  page: 1,
  pageSize: 50,
};

const DEFAULT_HISTORY_FILTERS: JobHistoryFilters = {
  status: 'all',
  kind: 'all',
  q: '',
  page: 1,
  pageSize: 25,
};

let toastCounter = 0;

export default function AdminConsole() {
  const [view, setView] = useState<ViewKey>('overview');
  const [overview, setOverview] = useState<Overview | null>(null);
  const [podcasts, setPodcasts] = useState<Podcast[] | null>(null);
  const [episodePage, setEpisodePage] = useState<EpisodePage | null>(null);
  const [jobsPage, setJobsPage] = useState<JobsPage | null>(null);
  const [jobHistory, setJobHistory] = useState<JobHistoryPage | null>(null);
  const [placeholders, setPlaceholders] = useState<string[] | null>(null);
  const [attentionData, setAttentionData] = useState<AttentionData | null>(null);
  const [attentionLoading, setAttentionLoading] = useState(false);
  const [showIgnoredAttention, setShowIgnoredAttention] = useState(false);
  const [auditEntries, setAuditEntries] = useState<AuditEntry[] | null>(null);
  const [auditLoading, setAuditLoading] = useState(false);

  const [overviewLoading, setOverviewLoading] = useState(true);
  const [podcastsLoading, setPodcastsLoading] = useState(true);
  const [episodesLoading, setEpisodesLoading] = useState(true);
  const [jobsLoading, setJobsLoading] = useState(true);
  const [historyLoading, setHistoryLoading] = useState(true);
  const [contentLoading, setContentLoading] = useState(true);

  const [episodeFilters, setEpisodeFilters] = useState<EpisodeFilters>(DEFAULT_EPISODE_FILTERS);
  const [historyFilters, setHistoryFilters] = useState<JobHistoryFilters>(DEFAULT_HISTORY_FILTERS);
  const [selectedPodcastId, setSelectedPodcastId] = useState<string | null>(null);
  const [selectedEpisodes, setSelectedEpisodes] = useState<Set<string>>(new Set());
  const [activeJobsPage, setActiveJobsPage] = useState(1);
  const [drawerEpisodeId, setDrawerEpisodeId] = useState<string | null>(null);
  const [drawerSeed, setDrawerSeed] = useState<Episode | null>(null);
  const [drawerJobId, setDrawerJobId] = useState<string | null>(null);

  const [toasts, setToasts] = useState<ToastItem[]>([]);
  const [confirmRequest, setConfirmRequest] = useState<ConfirmRequest | null>(null);
  const [pending, setPending] = useState<Set<string>>(new Set());
  const [commandOpen, setCommandOpen] = useState(false);
  const [urlReady, setUrlReady] = useState(false);

  const pendingRef = useRef<Set<string>>(new Set());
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

  // Restore the console's view and filters from the URL so a refresh, bookmark,
  // or shared link lands on exactly the same slice of the pipeline.
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const nextView = params.get('view') as ViewKey | null;
    if (nextView && nextView in VIEW_META) setView(nextView);

    const epPatch: Partial<EpisodeFilters> = {};
    const status = params.get('status');
    if (status) epPatch.status = status;
    const q = params.get('q');
    if (q) epPatch.q = q;
    const podcast = params.get('podcast');
    if (podcast) {
      epPatch.podcastId = podcast;
    }
    const selectedPod = params.get('pod_id');
    if (selectedPod) setSelectedPodcastId(selectedPod);
    const site = params.get('site');
    if (site) epPatch.site = site;
    const sort = params.get('sort');
    if (sort) epPatch.sort = sort;
    const epPage = parseInt(params.get('ep_page') ?? '', 10);
    if (Number.isFinite(epPage) && epPage > 0) epPatch.page = epPage;
    if (Object.keys(epPatch).length) setEpisodeFilters((prev) => ({ ...prev, ...epPatch }));

    const historyPatch: Partial<JobHistoryFilters> = {};
    const jobStatus = params.get('job_status');
    if (jobStatus) historyPatch.status = jobStatus;
    const jobKind = params.get('job_kind');
    if (jobKind) historyPatch.kind = jobKind;
    const jobQ = params.get('job_q');
    if (jobQ) historyPatch.q = jobQ;
    const jobPage = parseInt(params.get('job_page') ?? '', 10);
    if (Number.isFinite(jobPage) && jobPage > 0) historyPatch.page = jobPage;
    if (Object.keys(historyPatch).length) {
      setHistoryFilters((prev) => ({ ...prev, ...historyPatch }));
    }

    setUrlReady(true);
  }, []);

  useEffect(() => {
    if (!urlReady) return;
    const params = new URLSearchParams();
    if (view !== 'overview') params.set('view', view);
    if (episodeFilters.status !== 'all') params.set('status', episodeFilters.status);
    if (episodeFilters.q) params.set('q', episodeFilters.q);
    if (episodeFilters.podcastId !== 'all') params.set('podcast', episodeFilters.podcastId);
    if (episodeFilters.site !== 'all') params.set('site', episodeFilters.site);
    if (episodeFilters.sort !== 'newest') params.set('sort', episodeFilters.sort);
    if (episodeFilters.page !== 1) params.set('ep_page', String(episodeFilters.page));
    if (historyFilters.status !== 'all') params.set('job_status', historyFilters.status);
    if (historyFilters.kind !== 'all') params.set('job_kind', historyFilters.kind);
    if (historyFilters.q) params.set('job_q', historyFilters.q);
    if (historyFilters.page !== 1) params.set('job_page', String(historyFilters.page));
    if (view === 'podcasts' && selectedPodcastId) params.set('pod_id', selectedPodcastId);

    const query = params.toString();
    window.history.replaceState(null, '', `${window.location.pathname}${query ? `?${query}` : ''}`);
  }, [urlReady, view, episodeFilters, historyFilters, selectedPodcastId]);

  const toast = useCallback((message: string, tone: ToastItem['tone'] = 'ok', options?: { detail?: string; action?: ToastItem['action'] }) => {
    const id = ++toastCounter;
    setToasts((prev) => [...prev.slice(-3), { id, message, tone, detail: options?.detail, action: options?.action }]);
    window.setTimeout(() => {
      setToasts((prev) => prev.filter((item) => item.id !== id));
    }, tone === 'error' ? 7000 : 4200);
  }, []);

  const dismissToast = useCallback((id: number) => {
    setToasts((prev) => prev.filter((item) => item.id !== id));
  }, []);

  const isPending = useCallback((key: string) => pending.has(key), [pending]);

  const run = useCallback(
    async <T,>(key: string, fn: () => Promise<T>): Promise<T | undefined> => {
      if (pendingRef.current.has(key)) return undefined;
      const started = new Set(pendingRef.current);
      started.add(key);
      pendingRef.current = started;
      setPending(started);
      try {
        return await fn();
      } catch (error) {
        const message = error instanceof Error ? error.message : String(error);
        toast('Action failed', 'error', { detail: message });
        return undefined;
      } finally {
        const finished = new Set(pendingRef.current);
        finished.delete(key);
        pendingRef.current = finished;
        setPending(finished);
      }
    },
    [toast],
  );

  const { bumpAll } = live;
  const refreshAll = useCallback(() => {
    bumpAll();
  }, [bumpAll]);

  const undoAction = useCallback(
    (auditId: number | undefined) => {
      if (!auditId) return undefined;
      return {
        label: 'Undo',
        onAction: async () => {
          await run(`undo:${auditId}`, async () => {
            await api(`/admin/audit/${auditId}/undo`, { method: 'POST' });
            toast('Action undone');
            refreshAll();
          });
        },
      };
    },
    [run, toast, refreshAll],
  );

  // On the Podcasts page, source "last discovery" rows should update when a
  // discover job finishes. Elsewhere, don't refetch the podcast list on every
  // job-progress tick.
  const podcastJobsTick = view === 'podcasts' ? live.bumps.jobs : 0;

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
  }, [view, live.bumps.overview, loadOverview]);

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
  }, [live.bumps.episodes, view, showIgnoredAttention, toast]);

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
  }, [view, live.bumps.audit, toast]);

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
  }, [live.bumps.podcasts, podcastJobsTick, view, toast]);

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
          setEpisodeFilters((prev) => ({
            ...prev,
            page: Math.max(1, Math.ceil(data.total / prev.pageSize)),
          }));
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
  }, [live.bumps.episodes, episodeFilters, view, toast]);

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
  }, [live.bumps.jobs, view, activeJobsPage, toast]);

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
          setHistoryFilters((prev) => ({
            ...prev,
            page: Math.max(1, Math.ceil(data.total / prev.pageSize)),
          }));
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
  }, [live.bumps.jobs, historyFilters, view, toast]);

  useEffect(() => {
    if (view !== 'content') return;
    const controller = new AbortController();
    setContentLoading(true);
    api<string[]>('/search-placeholders?fresh=1', { signal: controller.signal })
      .then((placeholderItems) => {
        if (!controller.signal.aborted) setPlaceholders(placeholderItems);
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
  }, [live.bumps.content, view, toast]);

  // --------------------------------------------------------------- actions
  const navigate = useCallback((next: ViewKey, options?: { episodeFilters?: Partial<EpisodeFilters>; podcastId?: string }) => {
    setView(next);
    if (options?.episodeFilters) {
      setEpisodeFilters((prev) => ({ ...prev, ...options.episodeFilters }));
    }
    if (options?.podcastId) {
      setSelectedPodcastId(options.podcastId);
    }
  }, []);

  const patchEpisodeFilters = useCallback((patch: Partial<EpisodeFilters>) => {
    setEpisodeFilters((prev) => ({ ...prev, ...patch }));
  }, []);

  const patchHistoryFilters = useCallback((patch: Partial<JobHistoryFilters>) => {
    setHistoryFilters((prev) => ({ ...prev, ...patch }));
  }, []);

  const clearSelection = useCallback(() => {
    setSelectedEpisodes(new Set());
  }, []);

  const toggleSelect = useCallback((id: string, checked: boolean) => {
    setSelectedEpisodes((prev) => {
      const next = new Set(prev);
      if (checked) next.add(id);
      else next.delete(id);
      return next;
    });
  }, []);

  const openEpisode = useCallback((episode: Episode | string) => {
    if (typeof episode === 'string') {
      setDrawerSeed(null);
      setDrawerEpisodeId(episode);
    } else {
      setDrawerSeed(episode);
      setDrawerEpisodeId(episode.id);
    }
  }, []);

  const episodeAction = useCallback(
    async (action: string, id: string): Promise<boolean> => {
      const result = await run(`episode:${action}:${id}`, async () => {
        const response = await api<{ audit_id?: number }>(`/admin/episodes/${id}/${action}`, {
          method: 'POST',
        });
        const labels: Record<string, string> = {
          process: 'Episode queued',
          retry: 'Episode queued for retry',
          retranscribe: 'Re-transcription queued',
          blacklist: 'Episode blacklisted',
          unblacklist: 'Blacklist removed',
          delete: 'Episode deleted',
        };
        toast(labels[action] ?? 'Done', 'ok', {
          action:
            action === 'blacklist' || action === 'unblacklist'
              ? undoAction(response.audit_id)
              : undefined,
        });
        refreshAll();
        return true;
      });
      return result === true;
    },
    [run, toast, refreshAll, undoAction],
  );

  const bulkEpisodeAction = useCallback(
    async (
      action: string,
      ids: string[],
      options?: { allMatching?: boolean; filter?: EpisodeFilters },
    ) => {
      await run(`bulk:${action}`, async () => {
        const filter = options?.filter;
        const body = {
          action,
          episode_ids: ids,
          all_matching: Boolean(options?.allMatching),
          filter:
            options?.allMatching && filter
              ? {
                  status: filter.status,
                  podcast_id: filter.podcastId,
                  site: filter.site,
                  q: filter.q,
                }
              : null,
        };
        const result = await api<ActionResult>('/admin/episodes/bulk-action', {
          method: 'POST',
          body: JSON.stringify(body),
        });
        const verb =
          action === 'delete'
            ? 'Deleted'
            : action === 'blacklist' || action === 'unblacklist'
              ? 'Updated'
              : 'Queued';
        toast(`${verb} ${result.queued} of ${result.total} episode(s)`, result.queued > 0 ? 'ok' : 'error', {
          detail: result.results?.find((r) => !r.ok)?.detail,
        });
        clearSelection();
        refreshAll();
      });
    },
    [run, toast, clearSelection, refreshAll],
  );

  const jobAction = useCallback(
    async (action: 'cancel' | 'prioritize' | 'retry', id: string) => {
      await run(`job:${action}:${id}`, async () => {
        const response = await api<{ audit_id?: number }>(`/admin/jobs/${id}/${action}`, {
          method: 'POST',
        });
        const labels = { cancel: 'Job cancelled', prioritize: 'Job moved to the front', retry: 'Job queued again' };
        toast(labels[action], 'ok', {
          action: action === 'cancel' || action === 'prioritize' ? undoAction(response.audit_id) : undefined,
        });
        refreshAll();
      });
    },
    [run, toast, refreshAll, undoAction],
  );

  const schedulerAction = useCallback(
    async (action: 'pause' | 'resume') => {
      await run('scheduler', async () => {
        const response = await api<{ audit_id?: number }>(`/admin/scheduler/${action}`, {
          method: 'POST',
        });
        toast(action === 'pause' ? 'Processing paused' : 'Processing resumed', 'ok', {
          action: undoAction(response.audit_id),
        });
        refreshAll();
      });
    },
    [run, toast, refreshAll, undoAction],
  );

  const discover = useCallback(
    async (options: { podcast_id?: string; source_id?: string; auto_queue: boolean }) => {
      const suffix = options.auto_queue ? 'queue' : 'review';
      const key = options.source_id
        ? `discover:source:${options.source_id}`
        : options.podcast_id
          ? options.auto_queue
            ? `discover:${options.podcast_id}`
            : `discover-review:${options.podcast_id}`
          : `discover:all:${suffix}`;
      await run(key, async () => {
        const query = qs({
          podcast_id: options.podcast_id,
          source_id: options.source_id,
          auto_queue: options.auto_queue,
        });
        await api(`/admin/discover${query}`, { method: 'POST' });
        toast(options.auto_queue ? 'Discovery queued (auto-process on)' : 'Discovery queued (review only)');
        refreshAll();
      });
    },
    [run, toast, refreshAll],
  );

  const saveSettings = useCallback(
    async (patch: Record<string, boolean | number | string>) => {
      const keys = Object.keys(patch);
      const key = `setting:${keys[0] === 'min_episode_duration_seconds' ? 'min-duration' : keys[0] === 'chunk_target_words' ? 'chunk-words' : keys[0]}`;
      await run(key, async () => {
        await api('/admin/pipeline-settings', {
          method: 'POST',
          body: JSON.stringify(patch),
        });
        toast('Setting saved');
        refreshAll();
      });
    },
    [run, toast, refreshAll],
  );

  // --------------------------------------------------------------- keyboard
  const gRef = useRef(false);
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      const typing =
        target &&
        (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.isContentEditable);

      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault();
        setCommandOpen((open) => !open);
        return;
      }
      if (typing) return;

      if (event.key === 'g') {
        gRef.current = true;
        window.setTimeout(() => {
          gRef.current = false;
        }, 700);
        return;
      }
      if (gRef.current) {
        const map: Record<string, ViewKey> = {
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
        const next = map[event.key.toLowerCase()];
        if (next) {
          event.preventDefault();
          setView(next);
          gRef.current = false;
        }
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  const commandItems: CommandItem[] = [
    { id: 'nav-overview', label: 'Go to Overview', group: 'Navigate', hint: 'g o', run: () => setView('overview') },
    { id: 'nav-analytics', label: 'Go to Analytics', group: 'Navigate', hint: 'g t', run: () => setView('analytics') },
    { id: 'nav-attention', label: 'Go to Attention', group: 'Navigate', hint: 'g a', run: () => setView('attention') },
    { id: 'nav-episodes', label: 'Go to Episodes', group: 'Navigate', hint: 'g e', run: () => setView('episodes') },
    { id: 'nav-jobs', label: 'Go to Jobs', group: 'Navigate', hint: 'g j', run: () => setView('jobs') },
    { id: 'nav-podcasts', label: 'Go to Podcasts', group: 'Navigate', hint: 'g p', run: () => setView('podcasts') },
    { id: 'nav-content', label: 'Go to Content', group: 'Navigate', hint: 'g c', run: () => setView('content') },
    { id: 'nav-audit', label: 'Go to Audit log', group: 'Navigate', hint: 'g l', run: () => setView('audit') },
    { id: 'nav-settings', label: 'Go to Settings', group: 'Navigate', hint: 'g s', run: () => setView('settings') },
    {
      id: 'discover-queue',
      label: 'Run discovery and queue new episodes',
      group: 'Actions',
      run: () => void discover({ auto_queue: true }),
    },
    {
      id: 'discover-review',
      label: 'Run discovery without queuing',
      group: 'Actions',
      run: () => void discover({ auto_queue: false }),
    },
    {
      id: 'refresh',
      label: 'Refresh everything now',
      group: 'Actions',
      run: () => refreshAll(),
    },
    {
      id: 'pause',
      label: overview?.scheduler.processing_paused ? 'Resume processing' : 'Pause processing',
      group: 'Actions',
      run: () => void schedulerAction(overview?.scheduler.processing_paused ? 'resume' : 'pause'),
    },
  ];

  const apiContext = useMemo<AdminApi>(
    () => ({
      toast,
      confirm: setConfirmRequest,
      isPending,
      run,
      navigate,
      refreshAll,
      episodeAction,
      bulkEpisodeAction,
      jobAction,
      schedulerAction,
      discover,
      saveSettings,
    }),
    [
      toast,
      isPending,
      run,
      navigate,
      refreshAll,
      episodeAction,
      bulkEpisodeAction,
      jobAction,
      schedulerAction,
      discover,
      saveSettings,
    ],
  );

  const meta = VIEW_META[view];
  const attention = overview?.counts.attention ?? 0;
  const activeJobs = overview?.jobs.active_total ?? jobsPage?.active_total ?? 0;
  const blurbOnline = overview?.blurb.connected ?? false;
  const blurbWorkers = overview?.blurb.workers ?? [];
  const primaryWorker = blurbWorkers.find((worker) => worker.online) ?? blurbWorkers[0];
  const liveLabel =
    live.liveState === 'live' ? 'live' : live.liveState === 'connecting' ? 'connecting' : 'reconnecting';

  return (
    <AdminContext.Provider value={apiContext}>
      <div className="ac-root">
        <aside className="ac-sidebar">
          <div className="ac-brand">
            <div className="ac-brand-mark">p</div>
            <div className="ac-brand-text">
              <strong>palpal</strong>
              <span>admin console</span>
            </div>
          </div>

          <nav className="ac-nav">
            <div className="ac-nav-section">Monitor</div>
            <NavItem icon={<LayoutDashboard size={15} />} label="Overview" active={view === 'overview'} onClick={() => setView('overview')} />
            <NavItem icon={<BarChart3 size={15} />} label="Analytics" active={view === 'analytics'} onClick={() => setView('analytics')} />
            <NavItem
              icon={<AlertTriangle size={15} />}
              label="Attention"
              active={view === 'attention'}
              badge={attention > 0 ? attention : undefined}
              onClick={() => setView('attention')}
            />
            <NavItem
              icon={<Mic2 size={15} />}
              label="Episodes"
              active={view === 'episodes'}
              count={attention > 0 ? undefined : overview?.counts.total}
              badge={attention > 0 ? attention : undefined}
              onClick={() => setView('episodes')}
            />
            <NavItem
              icon={<ListChecks size={15} />}
              label="Jobs"
              active={view === 'jobs'}
              count={activeJobs || undefined}
              onClick={() => setView('jobs')}
            />
            <div className="ac-nav-section">Manage</div>
            <NavItem icon={<Activity size={15} />} label="Podcasts" active={view === 'podcasts'} onClick={() => setView('podcasts')} />
            <NavItem icon={<Megaphone size={15} />} label="Content" active={view === 'content'} onClick={() => setView('content')} />
            <div className="ac-nav-section">System</div>
            <NavItem icon={<SlidersHorizontal size={15} />} label="Settings" active={view === 'settings'} onClick={() => setView('settings')} />
            <NavItem icon={<History size={15} />} label="Audit log" active={view === 'audit'} onClick={() => setView('audit')} />
          </nav>

          <div className="ac-sidebar-footer">
            <div className="ac-worker-pill">
              <span className={`ac-dot ${blurbOnline ? 'online' : 'offline'}`} />
              <span>{primaryWorker ? `blurb ${primaryWorker.worker_id.slice(0, 6)}` : 'no blurb worker'}</span>
            </div>
            {primaryWorker ? (
              <div className="ac-tiny ac-subtle ac-truncate" title={primaryWorker.detail ?? ''}>
                {primaryWorker.online ? primaryWorker.stage || primaryWorker.state || 'idle' : 'offline'}
                {' · '}
                {primaryWorker.online ? 'connected' : 'stale'}
              </div>
            ) : null}
            <div className={`ac-live-row ${live.liveState}`}>
              <span className={`ac-dot ${live.liveState === 'live' ? 'online' : live.liveState === 'reconnecting' ? 'warn' : ''}`} />
              {liveLabel}
            </div>
            <form action="/admin/logout" method="post" style={{ margin: 0 }}>
              <button
                type="submit"
                className="ac-nav-item"
                style={{ padding: '7px 10px', width: '100%', background: 'none', border: 0, cursor: 'pointer' }}
              >
                <LogOut size={14} /> Log out
              </button>
            </form>
          </div>
        </aside>

        <main className="ac-main">
          <div className="ac-sticky-header">
          <header className="ac-topbar">
            <div className="ac-topbar-title">
              <h1>{meta.title}</h1>
              <p>{meta.subtitle}</p>
            </div>
            <div className="ac-topbar-actions">
              <button className="ac-btn ac-btn-secondary ac-btn-sm" onClick={() => setCommandOpen(true)}>
                <Command size={13} />
                <span className="ac-small">Jump</span>
                <KeyHint>⌘K</KeyHint>
              </button>
              <Button
                size="sm"
                variant="ghost"
                icon={overviewLoading ? <Spinner /> : <RefreshCw size={13} />}
                onClick={refreshAll}
              >
                Refresh
              </Button>
            </div>
          </header>

          <div className="ac-statusbar">
            <button
              type="button"
              className={`ac-status-pill ${overview?.scheduler.processing_paused ? 'is-warn' : 'is-ok'}`}
              onClick={() =>
                void schedulerAction(overview?.scheduler.processing_paused ? 'resume' : 'pause')
              }
              disabled={!overview || isPending('scheduler')}
              title={overview?.scheduler.processing_paused ? 'Click to resume processing' : 'Click to pause processing'}
            >
              {overview?.scheduler.processing_paused ? <Pause size={12} /> : <Play size={12} />}
              {overview?.scheduler.processing_paused ? 'Processing paused' : 'Processing running'}
            </button>
            <button
              type="button"
              className={`ac-status-pill ${blurbOnline ? 'is-ok' : 'is-bad'}`}
              onClick={() => setView('overview')}
            >
              <Bot size={12} />
              {blurbOnline
                ? `Blurb online${primaryWorker?.stage ? ` · ${primaryWorker.stage}` : ''}`
                : 'Blurb offline'}
            </button>
            <button type="button" className="ac-status-pill" onClick={() => setView('jobs')}>
              <ListChecks size={12} />
              {activeJobs} active {activeJobs === 1 ? 'job' : 'jobs'}
              {overview?.throughput.queue_eta_seconds
                ? ` · ETA ${fmtEta(overview.throughput.queue_eta_seconds)}`
                : ''}
            </button>
            <button
              type="button"
              className={`ac-status-pill ${attention > 0 ? 'is-bad' : ''}`}
              onClick={() => setView('attention')}
            >
              <AlertTriangle size={12} />
              {attention > 0 ? `${attention} need attention` : 'No episode failures'}
            </button>
            <div className="ac-statusbar-end">
              <span className={`ac-live-row ${live.liveState}`}>
                <span
                  className={`ac-dot ${live.liveState === 'live' ? 'online' : live.liveState === 'reconnecting' ? 'warn' : ''}`}
                />
                {liveLabel}
              </span>
              <span className="ac-tiny ac-subtle">
                {live.lastEventAt
                  ? `updated ${fmtRelative(new Date(live.lastEventAt).toISOString())}`
                  : overview?.generated_at
                    ? `updated ${fmtRelative(overview.generated_at)}`
                    : 'waiting for updates'}
              </span>
            </div>
          </div>
          </div>

          <div className="ac-content">
            {view === 'overview' ? (
              <OverviewView
                overview={overview}
                loading={overviewLoading}
                onOpenJobs={() => setView('jobs')}
                onOpenJob={setDrawerJobId}
              />
            ) : null}

            {view === 'analytics' ? (
              <AnalyticsView onOpenEpisode={(episodeId) => openEpisode(episodeId)} />
            ) : null}

            {view === 'attention' ? (
              <AttentionView
                data={attentionData}
                loading={attentionLoading}
                includeIgnored={showIgnoredAttention}
                onToggleIgnored={setShowIgnoredAttention}
                onOpenEpisode={(episode) => openEpisode(episode.id)}
                onOpenEpisodes={() => setView('episodes')}
              />
            ) : null}

            {view === 'episodes' ? (
              <EpisodesView
                data={episodePage}
                filters={episodeFilters}
                podcasts={podcasts ?? []}
                loading={episodesLoading}
                selected={selectedEpisodes}
                onPatchFilters={patchEpisodeFilters}
                onToggleSelect={toggleSelect}
                onClearSelection={clearSelection}
                onOpenEpisode={openEpisode}
              />
            ) : null}

            {view === 'jobs' ? (
              <JobsView
                active={jobsPage}
                history={jobHistory}
                historyFilters={historyFilters}
                onPatchHistoryFilters={patchHistoryFilters}
                loadingActive={jobsLoading}
                loadingHistory={historyLoading}
                onOpenEpisode={openEpisode}
                onOpenJob={setDrawerJobId}
                onOpenEpisodePage={() => setView('episodes')}
                onActivePage={(delta) => setActiveJobsPage((previous) => Math.max(1, previous + delta))}
              />
            ) : null}

            {view === 'podcasts' ? (
              <PodcastsView
                podcasts={podcasts}
                selectedId={selectedPodcastId}
                onSelect={setSelectedPodcastId}
                loading={podcastsLoading}
                onOpenEpisodes={(podcastId, status) =>
                  navigate('episodes', {
                    episodeFilters: { podcastId, status, site: 'all', q: '', page: 1 },
                  })
                }
                onOpenJob={setDrawerJobId}
              />
            ) : null}

            {view === 'content' ? (
              <ContentView placeholders={placeholders} loading={contentLoading} />
            ) : null}

            {view === 'audit' ? <AuditView entries={auditEntries} loading={auditLoading} /> : null}

            {view === 'settings' ? <SettingsView overview={overview} loading={overviewLoading} /> : null}

            <div className="ac-shortcuts-hint">
              <span><KeyHint>⌘K</KeyHint> jump</span>
              <span><KeyHint>g</KeyHint> then <KeyHint>o</KeyHint><KeyHint>t</KeyHint><KeyHint>a</KeyHint><KeyHint>e</KeyHint><KeyHint>j</KeyHint><KeyHint>p</KeyHint><KeyHint>c</KeyHint><KeyHint>l</KeyHint><KeyHint>s</KeyHint></span>
              {view === 'episodes' ? (
                <span>
                  <KeyHint>j</KeyHint>/<KeyHint>k</KeyHint> rows · <KeyHint>x</KeyHint> select ·{' '}
                  <KeyHint>↵</KeyHint> open · <KeyHint>/</KeyHint> search
                </span>
              ) : null}
              <span className="ac-subtle">Filters and the current page are kept in the URL</span>
            </div>
          </div>
        </main>

        <EpisodeDrawer
          episodeId={drawerEpisodeId}
          seed={drawerSeed}
          refreshKey={live.bumps.episodes}
          onClose={() => {
            setDrawerEpisodeId(null);
            setDrawerSeed(null);
          }}
          onOpenJob={(jobId) => {
            setDrawerEpisodeId(null);
            setDrawerSeed(null);
            setDrawerJobId(jobId);
          }}
        />

        <JobDrawer
          jobId={drawerJobId}
          refreshKey={live.bumps.jobs}
          onClose={() => setDrawerJobId(null)}
          onOpenEpisode={(episodeId) => {
            setDrawerJobId(null);
            openEpisode(episodeId);
          }}
        />

        <CommandPalette
          open={commandOpen}
          items={commandItems}
          onClose={() => setCommandOpen(false)}
          onOpenEpisode={(episodeId) => openEpisode(episodeId)}
          onOpenPodcast={(podcastId) => {
            setSelectedPodcastId(podcastId);
            setView('podcasts');
          }}
          onOpenJob={setDrawerJobId}
        />
        <ConfirmDialog request={confirmRequest} onClose={() => setConfirmRequest(null)} />
        <ToastViewport toasts={toasts} dismiss={dismissToast} />
      </div>
    </AdminContext.Provider>
  );
}

function NavItem({
  icon,
  label,
  active,
  count,
  badge,
  onClick,
}: {
  icon: React.ReactNode;
  label: string;
  active: boolean;
  count?: number;
  badge?: number;
  onClick: () => void;
}) {
  return (
    <button className={`ac-nav-item ${active ? 'is-active' : ''}`} onClick={onClick}>
      {icon}
      <span>{label}</span>
      {badge ? <span className="ac-nav-badge">{badge > 99 ? '99+' : badge}</span> : null}
      {!badge && count ? <span className="ac-nav-count">{count.toLocaleString()}</span> : null}
    </button>
  );
}
