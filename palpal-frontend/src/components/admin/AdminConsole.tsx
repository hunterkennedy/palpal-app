'use client';

import React, {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  useTransition,
} from 'react';
import dynamic from 'next/dynamic';
import { AdminContext, type AdminApi } from './AdminContext';
import type {
  Episode,
  EpisodeFilters,
  JobHistoryFilters,
  ViewKey,
} from './types';
import {
  DEFAULT_EPISODE_FILTERS,
  DEFAULT_HISTORY_FILTERS,
  KEYBOARD_VIEW_MAP,
  VIEW_META,
} from './adminConsoleConfig';
import { useToasts } from './useToasts';
import { useAdminUrlState } from './useAdminUrlState';
import { useAdminConsoleData } from './useAdminConsoleData';
import { useAdminActions } from './useAdminActions';
import AdminSidebar from './AdminSidebar';
import AdminHeader from './AdminHeader';
import {
  ConfirmDialog,
  KeyHint,
  Spinner,
  ToastViewport,
} from './ui';
import type { CommandItem } from './CommandPalette';

function ViewLoadingFallback() {
  return (
    <div className="ac-card" style={{ padding: 40, textAlign: 'center' }}>
      <Spinner size={20} />
    </div>
  );
}

function DrawerLoadingFallback() {
  return (
    <div className="ac-drawer-overlay">
      <aside className="ac-drawer" style={{ display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
        <Spinner size={18} />
      </aside>
    </div>
  );
}

function CommandLoadingFallback() {
  return (
    <div className="ac-command-overlay">
      <div className="ac-command" style={{ padding: 24, textAlign: 'center' }}>
        <Spinner size={18} />
      </div>
    </div>
  );
}

const OverviewView = dynamic(() => import('./OverviewView'), {
  loading: () => <ViewLoadingFallback />,
});
const AnalyticsView = dynamic(() => import('./AnalyticsView'), {
  loading: () => <ViewLoadingFallback />,
});
const AttentionView = dynamic(() => import('./AttentionView'), {
  loading: () => <ViewLoadingFallback />,
});
const EpisodesView = dynamic(() => import('./EpisodesView'), {
  loading: () => <ViewLoadingFallback />,
});
const JobsView = dynamic(() => import('./JobsView'), {
  loading: () => <ViewLoadingFallback />,
});
const PodcastsView = dynamic(() => import('./PodcastsView'), {
  loading: () => <ViewLoadingFallback />,
});
const ContentView = dynamic(() => import('./ContentView'), {
  loading: () => <ViewLoadingFallback />,
});
const AuditView = dynamic(() => import('./AuditView'), {
  loading: () => <ViewLoadingFallback />,
});
const SettingsView = dynamic(() => import('./SettingsView'), {
  loading: () => <ViewLoadingFallback />,
});
const EpisodeDrawer = dynamic(() => import('./EpisodeDrawer'), {
  loading: () => <DrawerLoadingFallback />,
});
const JobDrawer = dynamic(() => import('./JobDrawer'), {
  loading: () => <DrawerLoadingFallback />,
});
const CommandPalette = dynamic(() => import('./CommandPalette'), {
  loading: () => <CommandLoadingFallback />,
});

export default function AdminConsole() {
  const [view, setView] = useState<ViewKey>('overview');
  const [episodeFilters, setEpisodeFilters] = useState<EpisodeFilters>(DEFAULT_EPISODE_FILTERS);
  const [historyFilters, setHistoryFilters] = useState<JobHistoryFilters>(DEFAULT_HISTORY_FILTERS);
  const [selectedPodcastId, setSelectedPodcastId] = useState<string | null>(null);
  const [selectedEpisodes, setSelectedEpisodes] = useState<Set<string>>(new Set());
  const [activeJobsPage, setActiveJobsPage] = useState(1);
  const [drawerEpisodeId, setDrawerEpisodeId] = useState<string | null>(null);
  const [drawerSeed, setDrawerSeed] = useState<Episode | null>(null);
  const [drawerJobId, setDrawerJobId] = useState<string | null>(null);
  const [showIgnoredAttention, setShowIgnoredAttention] = useState(false);
  const [commandOpen, setCommandOpen] = useState(false);

  const { toasts, toast, dismissToast } = useToasts();

  const patchEpisodeFilters = useCallback((patch: Partial<EpisodeFilters>) => {
    setEpisodeFilters((prev) => ({ ...prev, ...patch }));
  }, []);

  const patchHistoryFilters = useCallback((patch: Partial<JobHistoryFilters>) => {
    setHistoryFilters((prev) => ({ ...prev, ...patch }));
  }, []);

  useAdminUrlState({
    view,
    setView,
    episodeFilters,
    setEpisodeFilters,
    historyFilters,
    setHistoryFilters,
    selectedPodcastId,
    setSelectedPodcastId,
  });

  const {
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
  } = useAdminConsoleData({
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
  });

  const { bumpAll } = live;
  const [refreshPending, startRefreshTransition] = useTransition();
  const refreshAll = useCallback(() => {
    startRefreshTransition(() => {
      bumpAll();
    });
  }, [bumpAll, startRefreshTransition]);

  const {
    confirmRequest,
    confirm,
    isPending,
    run,
    episodeAction,
    bulkEpisodeAction,
    jobAction,
    schedulerAction,
    discover,
    saveSettings,
  } = useAdminActions({ toast, refreshAll });

  const navigate = useCallback((next: ViewKey, options?: { episodeFilters?: Partial<EpisodeFilters>; podcastId?: string }) => {
    setView(next);
    if (options?.episodeFilters) {
      setEpisodeFilters((prev) => ({ ...prev, ...options.episodeFilters }));
    }
    if (options?.podcastId) {
      setSelectedPodcastId(options.podcastId);
    }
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
        const next = KEYBOARD_VIEW_MAP[event.key.toLowerCase()];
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
      confirm,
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
      confirm,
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
        <AdminSidebar
          view={view}
          onSelectView={setView}
          attention={attention}
          totalEpisodes={overview?.counts.total}
          activeJobs={activeJobs}
          blurbOnline={blurbOnline}
          primaryWorker={primaryWorker}
          liveState={live.liveState}
          liveLabel={liveLabel}
        />

        <main className="ac-main">
          <AdminHeader
            meta={meta}
            overview={overview}
            overviewLoading={overviewLoading}
            refreshing={refreshPending}
            attention={attention}
            activeJobs={activeJobs}
            blurbOnline={blurbOnline}
            primaryWorker={primaryWorker}
            liveState={live.liveState}
            liveLabel={liveLabel}
            lastEventAt={live.lastEventAt}
            schedulerPending={isPending('scheduler')}
            onOpenCommand={() => setCommandOpen(true)}
            onRefresh={refreshAll}
            onOpenView={setView}
            onSchedulerAction={(action) => {
              void schedulerAction(action);
            }}
          />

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
              <ContentView entries={updates} placeholders={placeholders} loading={contentLoading} />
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

        {drawerEpisodeId ? (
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
        ) : null}

        {drawerJobId ? (
          <JobDrawer
            jobId={drawerJobId}
            refreshKey={live.bumps.jobs}
            onClose={() => setDrawerJobId(null)}
            onOpenEpisode={(episodeId) => {
              setDrawerJobId(null);
              openEpisode(episodeId);
            }}
          />
        ) : null}

        {commandOpen ? (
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
        ) : null}
        <ConfirmDialog request={confirmRequest} onClose={() => confirm(null)} />
        <ToastViewport toasts={toasts} dismiss={dismissToast} />
      </div>
    </AdminContext.Provider>
  );
}
