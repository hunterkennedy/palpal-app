'use client';

import type { Dispatch, SetStateAction } from 'react';
import { useEffect, useState } from 'react';
import type { EpisodeFilters, JobHistoryFilters, ViewKey } from './types';
import { VIEW_META } from './adminConsoleConfig';

export function useAdminUrlState({
  view,
  setView,
  episodeFilters,
  setEpisodeFilters,
  historyFilters,
  setHistoryFilters,
  selectedPodcastId,
  setSelectedPodcastId,
}: {
  view: ViewKey;
  setView: Dispatch<SetStateAction<ViewKey>>;
  episodeFilters: EpisodeFilters;
  setEpisodeFilters: Dispatch<SetStateAction<EpisodeFilters>>;
  historyFilters: JobHistoryFilters;
  setHistoryFilters: Dispatch<SetStateAction<JobHistoryFilters>>;
  selectedPodcastId: string | null;
  setSelectedPodcastId: Dispatch<SetStateAction<string | null>>;
}) {
  const [urlReady, setUrlReady] = useState(false);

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
  }, [setView, setEpisodeFilters, setHistoryFilters, setSelectedPodcastId]);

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

  return { urlReady };
}
