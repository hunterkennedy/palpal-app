'use client';

import { useState, useEffect, useCallback, useMemo, useRef, useTransition } from 'react';
import { useRouter, useSearchParams } from 'next/navigation';
import Image from 'next/image';
import SearchResults from '@/components/SearchResults';
import SearchBar from '@/components/SearchBar';
import Navbar from '@/components/Navbar';
import Footer from '@/components/Footer';
import SharedChunkPanel from '@/components/SharedChunkPanel';
import KeyboardShortcutsDialog from '@/components/KeyboardShortcutsDialog';
import { DateRange } from '@/components/SearchFilters';
import { GroupByOption } from '@/components/GroupByFilter';
import { SearchHit, ErrorState } from '@/types';
import { loadUserPreferences, saveUserPreferences } from '@/lib/cookies';
import { trackFeature, trackSearch } from '@/lib/analytics';
import { PodcastConfig } from '@/types/podcast';
import { validateCustomDateRange, isValidCustomDateRange } from '@/lib/dateRange';
import {
  addRecentSearch,
  clearRecentSearches,
  getRecentSearches,
  removeRecentSearch,
} from '@/lib/recentSearches';

// SearchHit interface moved to @/types

interface SearchRequestError extends Error {
  status?: number;
}

interface SearchSnapshot {
  query: string;
  selectedPodcasts: string[];
  enabledPodcastIds: string[];
  dateRange: DateRange;
  customStartDate: string;
  customEndDate: string;
  groupBy: GroupByOption;
}

const DATE_RANGES: DateRange[] = ['all', 'last_week', 'last_month', 'last_3_months', 'last_year', 'custom'];
const GROUP_BY_OPTIONS: GroupByOption[] = ['none', 'podcast', 'episode'];
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

interface ParsedSearchUrl {
  query: string;
  selectedPodcasts: string[] | null;
  dateRange: DateRange;
  customStartDate: string;
  customEndDate: string;
  groupBy: GroupByOption;
  chunk: string | null;
}

function parseSearchUrl(search: string): ParsedSearchUrl {
  const params = new URLSearchParams(search);
  const query = params.get('q')?.trim() ?? '';
  const dateRangeParam = params.get('dateRange');
  let dateRange: DateRange = DATE_RANGES.includes(dateRangeParam as DateRange)
    ? (dateRangeParam as DateRange)
    : 'all';
  const groupByParam = params.get('groupBy');
  const groupBy: GroupByOption = GROUP_BY_OPTIONS.includes(groupByParam as GroupByOption)
    ? (groupByParam as GroupByOption)
    : 'none';

  let customStartDate = '';
  let customEndDate = '';
  if (dateRange === 'custom') {
    customStartDate = params.get('startDate') ?? '';
    customEndDate = params.get('endDate') ?? '';
    if (validateCustomDateRange(customStartDate, customEndDate)) {
      dateRange = 'all';
      customStartDate = '';
      customEndDate = '';
    }
  }

  const podcastParam = params.get('podcasts');
  const podcastList = podcastParam
    ? Array.from(new Set(podcastParam.split(',').map(id => id.trim()).filter(Boolean)))
    : null;
  const chunkParam = params.get('chunk');

  return {
    query,
    selectedPodcasts: podcastList && podcastList.length > 0 ? podcastList : null,
    dateRange,
    customStartDate,
    customEndDate,
    groupBy,
    chunk: chunkParam && UUID_RE.test(chunkParam) ? chunkParam : null,
  };
}

const getErrorState = (
  error: unknown,
  retry: () => void
): { state: ErrorState; featureAction: 'error_rate_limit' | 'error_server' | 'error_network' } => {
  const status = (error as SearchRequestError | undefined)?.status;

  if (status === 429) {
    return {
      featureAction: 'error_rate_limit',
      state: {
        type: 'rate_limit',
        title: 'Too Many Requests',
        message: 'Please wait a moment before searching again.',
        action: { label: 'Try Again', handler: retry },
      },
    };
  }

  if (status && status >= 500) {
    return {
      featureAction: 'error_server',
      state: {
        type: 'server_error',
        title: 'Service Temporarily Unavailable',
        message: 'Our search service is having issues. Please try again in a few minutes.',
        action: { label: 'Retry', handler: retry },
      },
    };
  }

  if (status === 400) {
    return {
      featureAction: 'error_server',
      state: {
        type: 'invalid_input',
        title: 'Invalid Search',
        message: 'Please check your search terms and try again.',
      },
    };
  }

  return {
    featureAction: 'error_network',
    state: {
      type: 'connection',
      title: 'Connection Problem',
      message: 'Could not reach the search service. Check your connection and try again.',
      action: { label: 'Retry', handler: retry },
    },
  };
};

export default function SearchPage() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const [, startSearchTransition] = useTransition();

  const [searchQuery, setSearchQuery] = useState('');
  const [submittedQuery, setSubmittedQuery] = useState('');
  const [hasSearched, setHasSearched] = useState(false);
  const [isSearching, setIsSearching] = useState(false);
  const [isLoadingMore, setIsLoadingMore] = useState(false);
  const [searchResults, setSearchResults] = useState<SearchHit[]>([]);
  const [totalHits, setTotalHits] = useState(0);
  const [currentPage, setCurrentPage] = useState(1);
  const [correctedQuery, setCorrectedQuery] = useState<string | null>(null);
  const [isRelaxed, setIsRelaxed] = useState(false);
  const [searchError, setSearchError] = useState<ErrorState | null>(null);
  const [loadMoreError, setLoadMoreError] = useState<string | null>(null);
  const [retryNonce, setRetryNonce] = useState(0);
  const [preferencesLoaded, setPreferencesLoaded] = useState(false);
  const [selectedPodcasts, setSelectedPodcasts] = useState<string[]>([]);
  const [placeholderIndex, setPlaceholderIndex] = useState(0);

  // Filter states
  const [dateRange, setDateRange] = useState<DateRange>('all');
  const [groupBy, setGroupBy] = useState<GroupByOption>('none');

  // Custom date range state
  const [customStartDate, setCustomStartDate] = useState<string>('');
  const [customEndDate, setCustomEndDate] = useState<string>('');

  const [podcasts, setPodcasts] = useState<PodcastConfig[]>([]);
  const [podcastsError, setPodcastsError] = useState<string | null>(null);
  const [podcastsRetryNonce, setPodcastsRetryNonce] = useState(0);
  const [friendlyPlaceholders, setFriendlyPlaceholders] = useState<string[]>(["search..."]);
  const [isSearchFocused, setIsSearchFocused] = useState(false);
  const [recentSearches, setRecentSearches] = useState<string[]>([]);
  const [shortcutsOpen, setShortcutsOpen] = useState(false);

  const initialChunkParam = searchParams?.get('chunk') ?? '';
  const [sharedChunkId, setSharedChunkId] = useState<string | null>(
    UUID_RE.test(initialChunkParam) ? initialChunkParam : null,
  );

  const requestIdRef = useRef(0);
  const lastSnapshotRef = useRef<SearchSnapshot | null>(null);
  const submittedQueryRef = useRef('');
  const pageViewTracked = useRef(false);
  const searchInputRef = useRef<HTMLInputElement>(null);
  const pendingInitialSearchRef = useRef<SearchSnapshot | null>(null);
  const historyModeRef = useRef<'replace' | 'push'>('replace');
  const skipFilterRerunRef = useRef(false);

  useEffect(() => {
    if (pageViewTracked.current) return;
    pageViewTracked.current = true;
    trackFeature('page', 'search');
  }, []);

  useEffect(() => {
    setRecentSearches(getRecentSearches());
  }, []);

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), 10000);
    setPodcastsError(null);

    fetch('/api/podcasts', { signal: controller.signal })
      .then(async (r) => {
        if (!r.ok) throw new Error(`podcasts request failed: ${r.status}`);
        const data: unknown = await r.json();
        return Array.isArray(data) ? data : [];
      })
      .then((data) => {
        if (cancelled) return;
        setPodcasts(data as PodcastConfig[]);
        setPodcastsError(null);
      })
      .catch((err) => {
        if (cancelled) return;
        console.error('Failed to load podcasts:', err);
        setPodcastsError('Could not load podcast filters.');
      })
      .finally(() => window.clearTimeout(timeout));

    return () => {
      cancelled = true;
      window.clearTimeout(timeout);
      controller.abort();
    };
  }, [podcastsRetryNonce]);

  useEffect(() => {
    const controller = new AbortController();
    fetch('/api/search-placeholders', { signal: controller.signal })
      .then(async (r) => {
        if (!r.ok) return [];
        const data: unknown = await r.json();
        return Array.isArray(data) ? data.filter((x): x is string => typeof x === 'string') : [];
      })
      .then((data) => { if (data.length) setFriendlyPlaceholders(data); })
      .catch((err) => {
        if (err instanceof Error && err.name === 'AbortError') return;
      });
    return () => controller.abort();
  }, []);

  const enabledPodcastIds = useMemo(
    () => podcasts.filter(p => p.enabled).map(p => p.id).sort(),
    [podcasts]
  );

  // Function to update URL with current search state
  const updateURL = useCallback((params: {
    query?: string;
    podcasts?: string[];
    dateRange?: DateRange;
    groupBy?: GroupByOption;
    customStartDate?: string;
    customEndDate?: string;
    clearChunk?: boolean;
  }, mode: 'replace' | 'push' = 'replace') => {
    const url = new URL(window.location.href);

    // Update query parameter
    if (params.query !== undefined) {
      if (params.query.trim()) {
        url.searchParams.set('q', params.query.trim());
      } else {
        url.searchParams.delete('q');
      }
    }

    // Update podcasts parameter — omit from URL when all enabled podcasts are selected (default)
    if (params.podcasts !== undefined) {
      const sorted = [...params.podcasts].sort();
      const isDefault = enabledPodcastIds.length > 0 &&
        sorted.length === enabledPodcastIds.length &&
        sorted.every((id, i) => id === enabledPodcastIds[i]);
      if (params.podcasts.length > 0 && !isDefault) {
        url.searchParams.set('podcasts', params.podcasts.join(','));
      } else {
        url.searchParams.delete('podcasts');
      }
    }

    // Update date range parameter
    if (params.dateRange !== undefined && params.dateRange !== 'all') {
      url.searchParams.set('dateRange', params.dateRange);
    } else if (params.dateRange !== undefined) {
      url.searchParams.delete('dateRange');
      url.searchParams.delete('startDate');
      url.searchParams.delete('endDate');
    }

    // Update group by parameter
    if (params.groupBy !== undefined && params.groupBy !== 'none') {
      url.searchParams.set('groupBy', params.groupBy);
    } else if (params.groupBy !== undefined) {
      url.searchParams.delete('groupBy');
    }

    // Custom date bounds only matter for custom range
    if (params.customStartDate !== undefined) {
      if (params.dateRange === 'custom' && params.customStartDate) {
        url.searchParams.set('startDate', params.customStartDate);
      } else if (params.dateRange === 'custom') {
        url.searchParams.delete('startDate');
      }
    }
    if (params.customEndDate !== undefined) {
      if (params.dateRange === 'custom' && params.customEndDate) {
        url.searchParams.set('endDate', params.customEndDate);
      } else if (params.dateRange === 'custom') {
        url.searchParams.delete('endDate');
      }
    }

    if (params.clearChunk) {
      url.searchParams.delete('chunk');
    }

    const newURL = url.pathname + (url.search ? url.search : '');
    if (mode === 'push') {
      window.history.pushState(null, '', newURL);
    } else {
      window.history.replaceState(null, '', newURL);
    }
  }, [enabledPodcastIds]);

  // Rotate placeholder text every 5.5 seconds (paused when reduced motion is requested)
  useEffect(() => {
    if (friendlyPlaceholders.length <= 1) return;
    if (typeof window !== 'undefined' && window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      return;
    }
    const interval = setInterval(() => {
      setPlaceholderIndex((prev) => (prev + 1) % friendlyPlaceholders.length);
    }, 5500);
    return () => clearInterval(interval);
  }, [friendlyPlaceholders.length]);

  // Mobile search focus handlers
  const handleSearchFocus = (inputElement: HTMLInputElement) => {
    setIsSearchFocused(true);

    // On mobile, scroll the search bar to near the top of the viewport
    if (window.innerWidth < 768) {
      setTimeout(() => {
        const rect = inputElement.getBoundingClientRect();
        const offsetTop = window.scrollY + rect.top;
        const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
        window.scrollTo({
          top: offsetTop - 80,
          behavior: reduceMotion ? 'auto' : 'smooth',
        });
      }, 100);
    }
  };

  const handleSearchBlur = () => {
    // Delay to allow for submit to process first
    setTimeout(() => {
      setIsSearchFocused(false);
    }, 150);
  };

  const getSearchPlaceholder = () => {
    const enabledSelected = selectedPodcasts.filter(id => enabledPodcastIds.includes(id));
    const isAll = enabledSelected.length === 0 || enabledSelected.length === enabledPodcastIds.length;
    if (isAll) {
      return friendlyPlaceholders[placeholderIndex];
    } else if (enabledSelected.length === 1) {
      const podcast = podcasts.find(p => p.id === enabledSelected[0]);
      return `Search ${podcast?.displayName}...`;
    } else {
      return `Search ${enabledSelected.length} selected podcasts...`;
    }
  };

  // Restore initial state from localStorage/URL immediately (independent of
  // whether /api/podcasts succeeds) so shared ?q= links always run.
  useEffect(() => {
    const savedPreferences = loadUserPreferences();
    const parsed = parseSearchUrl(window.location.search);
    const initialPodcasts = parsed.selectedPodcasts ?? savedPreferences?.selectedPodcasts ?? [];

    setSelectedPodcasts(initialPodcasts);
    setSearchQuery(parsed.query);
    setDateRange(parsed.dateRange);
    setGroupBy(parsed.groupBy);
    setCustomStartDate(parsed.customStartDate);
    setCustomEndDate(parsed.customEndDate);
    setSharedChunkId(parsed.chunk);

    if (parsed.query) {
      setSubmittedQuery(parsed.query);
      submittedQueryRef.current = parsed.query;
      pendingInitialSearchRef.current = {
        query: parsed.query,
        selectedPodcasts: initialPodcasts,
        enabledPodcastIds: [],
        dateRange: parsed.dateRange,
        customStartDate: parsed.customStartDate,
        customEndDate: parsed.customEndDate,
        groupBy: parsed.groupBy,
      };
    }

    setPreferencesLoaded(true);
  }, []);

  // Save preferences to localStorage when they change (but only after initial load)
  useEffect(() => {
    if (preferencesLoaded) {
      saveUserPreferences({ selectedPodcasts });
    }
  }, [selectedPodcasts, preferencesLoaded]);

  // Sync the active (submitted) search and filters to the URL. Typing a draft
  // does not touch history; explicit submissions/filter changes push an entry
  // so Back/Forward can step through searches.
  useEffect(() => {
    if (preferencesLoaded) {
      const mode = historyModeRef.current;
      historyModeRef.current = 'replace';
      updateURL({
        query: submittedQuery,
        podcasts: selectedPodcasts,
        dateRange,
        groupBy,
        customStartDate,
        customEndDate,
      }, mode);
    }
  }, [
    submittedQuery, selectedPodcasts, dateRange, groupBy,
    customStartDate, customEndDate, preferencesLoaded, updateURL,
  ]);

  // Reusable search function. Always operates on an explicit snapshot so
  // "Load more", retries, and filter changes stay tied to the right query.
  const performSearch = useCallback(async (
    snapshot: SearchSnapshot,
    pageNum: number = 1,
    append: boolean = false
  ) => {
    const query = snapshot.query.trim();
    if (!query) {
      setSearchResults([]);
      setTotalHits(0);
      setCurrentPage(1);
      setCorrectedQuery(null);
      setIsRelaxed(false);
      setSearchError(null);
      setLoadMoreError(null);
      setIsSearching(false);
      return;
    }

    const requestId = ++requestIdRef.current;
    if (append) {
      setIsLoadingMore(true);
      setLoadMoreError(null);
    } else {
      setIsSearching(true);
      setSearchError(null);
      setLoadMoreError(null);
    }

    const controller = new AbortController();
    const timeoutId = window.setTimeout(() => controller.abort(), 15000);

    try {
      const hasKnownEnabled = snapshot.enabledPodcastIds.length > 0;
      const enabledSelected = hasKnownEnabled
        ? snapshot.selectedPodcasts.filter(id => snapshot.enabledPodcastIds.includes(id))
        : snapshot.selectedPodcasts;
      const isAll = enabledSelected.length === 0 ||
        (hasKnownEnabled && enabledSelected.length === snapshot.enabledPodcastIds.length);
      const podcast_scope: 'all' | 'single' | 'multi' = isAll
        ? 'all'
        : enabledSelected.length === 1
          ? 'single'
          : 'multi';
      const podcastParam = isAll ? undefined : enabledSelected.join(',');
      const podcast_filter = podcast_scope === 'all' ? null : enabledSelected.join(',');

      // Build query parameters for filtering
      const requestParams = new URLSearchParams({
        q: query,
        limit: '20',
        dateRange: snapshot.dateRange,
        page: String(pageNum),
      });

      if (podcastParam) requestParams.set('podcast_id', podcastParam);

      // Add custom date parameters only when the range is complete and valid.
      if (
        snapshot.dateRange === 'custom' &&
        isValidCustomDateRange(snapshot.customStartDate, snapshot.customEndDate)
      ) {
        requestParams.set('startDate', snapshot.customStartDate);
        requestParams.set('endDate', snapshot.customEndDate);
      }

      const response = await fetch(`/api/search?${requestParams.toString()}`, {
        signal: controller.signal,
      });
      if (!response.ok) {
        const error = new Error('Search request failed') as SearchRequestError;
        error.status = response.status;
        throw error;
      }
      const rawResults: unknown = await response.json();
      if (requestId !== requestIdRef.current) return;
      if (
        !rawResults ||
        typeof rawResults !== 'object' ||
        !Array.isArray((rawResults as { hits?: unknown }).hits) ||
        !(rawResults as { hits: unknown[] }).hits.every(
          (hit) => hit !== null && typeof hit === 'object',
        )
      ) {
        throw new Error('Invalid search response');
      }
      const results = rawResults as {
        hits: SearchHit[];
        estimatedTotalHits?: unknown;
        correctedQuery?: string | null;
        relaxed?: unknown;
      };

      const hits = results.hits;
      const total = Number(results.estimatedTotalHits) || 0;
      if (append) {
        setSearchResults(prev => [...prev, ...hits]);
        setCurrentPage(pageNum);
        setTotalHits(total);
        setLoadMoreError(null);
      } else {
        setSearchResults(hits);
        setCurrentPage(1);
        setTotalHits(total);
        setSubmittedQuery(query);
        submittedQueryRef.current = query;
        setCorrectedQuery(results.correctedQuery ?? null);
        setIsRelaxed(Boolean(results.relaxed));
        setLoadMoreError(null);

        // Count intentional searches only, not "load more" pagination.
        const topPodcastIds = Array.from(
          new Set(hits.map(hit => hit.podcast_id).filter(Boolean))
        ).slice(0, 10);
        trackSearch({
          query,
          result_count: total,
          podcast_filter,
          top_podcast_ids: topPodcastIds,
          corrected: Boolean(results.correctedQuery),
          podcast_scope,
          date_range: snapshot.dateRange,
          group_by: snapshot.groupBy,
        });
      }
    } catch (err) {
      if (requestId !== requestIdRef.current) return;
      const { state, featureAction } = getErrorState(err, () => {
        setRetryNonce((n) => n + 1);
      });
      trackFeature('search', featureAction);
      console.error('Search error:', err);
      if (append) {
        // Keep the results already on screen and let the user retry.
        setLoadMoreError(state.message);
        return;
      }
      setSearchError(state);
      setSearchResults([]);
      setTotalHits(0);
      setCorrectedQuery(null);
      setIsRelaxed(false);
    } finally {
      window.clearTimeout(timeoutId);
      if (requestId === requestIdRef.current) {
        setIsSearching(false);
        setIsLoadingMore(false);
      }
    }
  }, []);

  useEffect(() => {
    if (retryNonce === 0) return;
    const snapshot = lastSnapshotRef.current;
    if (!snapshot) return;
    startSearchTransition(async () => {
      await performSearch(snapshot, 1, false);
    });
  }, [retryNonce, performSearch, startSearchTransition]);

  // Run a query restored from a shared/bookmarked ?q= URL.
  useEffect(() => {
    if (!preferencesLoaded) return;
    const pending = pendingInitialSearchRef.current;
    if (!pending) return;
    pendingInitialSearchRef.current = null;
    lastSnapshotRef.current = pending;
    startSearchTransition(async () => {
      setHasSearched(true);
      setCurrentPage(1);
      setSearchError(null);
      await performSearch(pending, 1, false);
    });
  }, [preferencesLoaded, performSearch, startSearchTransition]);

  const buildSnapshot = useCallback((overrides: Partial<SearchSnapshot> = {}): SearchSnapshot => ({
    query: overrides.query ?? searchQuery,
    selectedPodcasts: overrides.selectedPodcasts ?? selectedPodcasts,
    enabledPodcastIds: overrides.enabledPodcastIds ?? enabledPodcastIds,
    dateRange: overrides.dateRange ?? dateRange,
    customStartDate: overrides.customStartDate ?? customStartDate,
    customEndDate: overrides.customEndDate ?? customEndDate,
    groupBy: overrides.groupBy ?? groupBy,
  }), [
    searchQuery, selectedPodcasts, enabledPodcastIds,
    dateRange, customStartDate, customEndDate, groupBy,
  ]);

  // Keep results in sync with browser Back/Forward navigation.
  useEffect(() => {
    const handlePopState = () => {
      const parsed = parseSearchUrl(window.location.search);
      const nextPodcasts = parsed.selectedPodcasts ?? enabledPodcastIds;
      skipFilterRerunRef.current = true;
      setSearchQuery(parsed.query);
      setSelectedPodcasts(nextPodcasts);
      setDateRange(parsed.dateRange);
      setGroupBy(parsed.groupBy);
      setCustomStartDate(parsed.customStartDate);
      setCustomEndDate(parsed.customEndDate);
      setSharedChunkId(parsed.chunk);
      setLoadMoreError(null);
      historyModeRef.current = 'replace';

      if (parsed.query) {
        setSubmittedQuery(parsed.query);
        submittedQueryRef.current = parsed.query;
        const snapshot: SearchSnapshot = {
          query: parsed.query,
          selectedPodcasts: nextPodcasts,
          enabledPodcastIds,
          dateRange: parsed.dateRange,
          customStartDate: parsed.customStartDate,
          customEndDate: parsed.customEndDate,
          groupBy: parsed.groupBy,
        };
        lastSnapshotRef.current = snapshot;
        startSearchTransition(async () => {
          setHasSearched(true);
          setCurrentPage(1);
          setSearchError(null);
          await performSearch(snapshot, 1, false);
        });
      } else {
        requestIdRef.current += 1;
        setSubmittedQuery('');
        submittedQueryRef.current = '';
        lastSnapshotRef.current = null;
        setHasSearched(false);
        setSearchResults([]);
        setTotalHits(0);
        setCurrentPage(1);
        setSearchError(null);
        setCorrectedQuery(null);
        setIsRelaxed(false);
        setIsSearching(false);
        setIsLoadingMore(false);
      }
    };

    window.addEventListener('popstate', handlePopState);
    return () => window.removeEventListener('popstate', handlePopState);
  }, [enabledPodcastIds, performSearch, startSearchTransition]);

  // Search only on explicit submit (Enter key or form submit)
  const handleImmediateSearch = (query: string) => {
    const trimmed = query.trim();
    if (!trimmed) {
      handleSearchClear();
      return;
    }
    setSearchQuery(trimmed);
    setSharedChunkId(null);
    const snapshot = buildSnapshot({ query: trimmed });
    lastSnapshotRef.current = snapshot;
    historyModeRef.current = 'replace';
    updateURL({
      query: trimmed,
      podcasts: snapshot.selectedPodcasts,
      dateRange: snapshot.dateRange,
      groupBy: snapshot.groupBy,
      customStartDate: snapshot.customStartDate,
      customEndDate: snapshot.customEndDate,
      clearChunk: true,
    }, 'push');
    setRecentSearches(addRecentSearch(trimmed));
    setLoadMoreError(null);
    startSearchTransition(async () => {
      setHasSearched(true);
      setCurrentPage(1);
      setSearchError(null);
      await performSearch(snapshot, 1, false);
    });
  };

  const handlePodcastSelectionChange = useCallback((next: string[]) => {
    historyModeRef.current = 'push';
    setSelectedPodcasts(next);
  }, []);

  const handleDateRangeChange = useCallback((next: DateRange) => {
    historyModeRef.current = 'push';
    setDateRange(next);
  }, []);

  const handleCustomDateChange = useCallback((startDate: string, endDate: string) => {
    historyModeRef.current = 'push';
    setCustomStartDate(startDate);
    setCustomEndDate(endDate);
  }, []);

  const handleGroupByChange = useCallback((next: GroupByOption) => {
    historyModeRef.current = 'push';
    setGroupBy(next);
  }, []);

  const handleClearFilters = useCallback(() => {
    historyModeRef.current = 'push';
    setSelectedPodcasts(enabledPodcastIds);
    setDateRange('all');
    setGroupBy('none');
    setCustomStartDate('');
    setCustomEndDate('');
  }, [enabledPodcastIds]);

  // Any filter change after a search immediately re-runs the current query.
  // React batches the state updates from modal apply, so this fires once with
  // the final filter values.
  const filterSignature = `${selectedPodcasts.join(',')}|${dateRange}|${customStartDate}|${customEndDate}`;
  const prevFilterSignatureRef = useRef<string | null>(null);
  useEffect(() => {
    if (!preferencesLoaded) return;
    if (skipFilterRerunRef.current) {
      skipFilterRerunRef.current = false;
      prevFilterSignatureRef.current = filterSignature;
      return;
    }
    if (prevFilterSignatureRef.current === null) {
      prevFilterSignatureRef.current = filterSignature;
      return;
    }
    if (prevFilterSignatureRef.current === filterSignature) return;
    prevFilterSignatureRef.current = filterSignature;
    if (!submittedQueryRef.current || !lastSnapshotRef.current) return;
    const snapshot = buildSnapshot({ query: submittedQueryRef.current });
    lastSnapshotRef.current = snapshot;
    startSearchTransition(async () => {
      setHasSearched(true);
      setSearchError(null);
      await performSearch(snapshot, 1, false);
    });
  }, [filterSignature, preferencesLoaded, buildSnapshot, performSearch, startSearchTransition]);

  const handleLoadMore = useCallback(() => {
    const snapshot = lastSnapshotRef.current;
    if (!snapshot) return;
    trackFeature('search', 'load_more');
    startSearchTransition(async () => {
      await performSearch(snapshot, currentPage + 1, true);
    });
  }, [currentPage, performSearch, startSearchTransition]);

  const handleSearchClear = useCallback(() => {
    requestIdRef.current += 1;
    trackFeature('search', 'clear');
    setSearchQuery('');
    setSubmittedQuery('');
    submittedQueryRef.current = '';
    lastSnapshotRef.current = null;
    setHasSearched(false);
    setSearchResults([]);
    setTotalHits(0);
    setCurrentPage(1);
    setSearchError(null);
    setLoadMoreError(null);
    setCorrectedQuery(null);
    setIsRelaxed(false);
    setIsSearching(false);
    setIsLoadingMore(false);
    setSharedChunkId(null);
    updateURL({ query: '', clearChunk: true });
  }, [updateURL]);

  const handleSearchChange = useCallback((value: string) => {
    if (!value && submittedQueryRef.current) {
      handleSearchClear();
      return;
    }
    setSearchQuery(value);
  }, [handleSearchClear]);

  // Handle logo click to reset everything
  const handleLogoReset = () => {
    requestIdRef.current += 1;
    // Reset search query
    setSearchQuery('');
    setSubmittedQuery('');
    submittedQueryRef.current = '';
    lastSnapshotRef.current = null;
    setHasSearched(false);

    // Reset filters to defaults
    setDateRange('all');
    setGroupBy('none');
    setCustomStartDate('');
    setCustomEndDate('');

    // Reset selected podcasts to all enabled podcasts
    const allIds = podcasts.filter(p => p.enabled).map(p => p.id);
    setSelectedPodcasts(allIds);

    // Clear search results
    setSearchResults([]);
    setTotalHits(0);
    setCurrentPage(1);
    setSearchError(null);
    setLoadMoreError(null);
    setCorrectedQuery(null);
    setIsRelaxed(false);
    setIsSearching(false);
    setIsLoadingMore(false);
    setSharedChunkId(null);

    // Clear URL parameters
    router.replace('/', { scroll: false });
  };

  // Public keyboard shortcuts
  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.metaKey || event.ctrlKey || event.altKey) return;
      const target = event.target as HTMLElement | null;
      const isTyping = Boolean(
        target && (
          target.tagName === 'INPUT' ||
          target.tagName === 'TEXTAREA' ||
          target.tagName === 'SELECT' ||
          target.isContentEditable ||
          target.closest('[role="dialog"]')
        ),
      );
      if (event.key === '/' && !isTyping) {
        event.preventDefault();
        searchInputRef.current?.focus();
        searchInputRef.current?.select();
      } else if (event.key === '?' && !isTyping) {
        event.preventDefault();
        setShortcutsOpen(true);
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, []);

  const showResults = Boolean(searchQuery.trim() || submittedQuery);
  const compactHeader = showResults;
  const isPodcastScoped = selectedPodcasts.length > 0 && selectedPodcasts.length !== enabledPodcastIds.length;
  const hasActiveFilters = isPodcastScoped || dateRange !== 'all' || groupBy !== 'none';

  const renderLogo = (sizeClasses: string) => (
    <button
      type="button"
      onClick={handleLogoReset}
      className="relative group cursor-pointer rounded-2xl focus:outline-none focus-visible:ring-2 focus-visible:ring-orange-500 focus-visible:ring-offset-4 focus-visible:ring-offset-[var(--bg-page)]"
      aria-label="Reset search and go home"
    >
      <Image
        src="/title.png"
        alt="palpal"
        width={160}
        height={160}
        priority
        className={`${sizeClasses} w-auto drop-shadow-2xl`}
      />
    </button>
  );

  const searchBarElement = (
    <SearchBar
      searchQuery={searchQuery}
      onSearchChange={handleSearchChange}
      onSearchClear={handleSearchClear}
      onSearchFocus={handleSearchFocus}
      onSearchBlur={handleSearchBlur}
      onSearch={handleImmediateSearch}
      placeholder={getSearchPlaceholder()}
      className={compactHeader ? 'mb-0' : 'mb-6'}
      podcasts={podcasts}
      selectedPodcasts={selectedPodcasts}
      onPodcastSelectionChange={handlePodcastSelectionChange}
      dateRange={dateRange}
      onDateRangeChange={handleDateRangeChange}
      customStartDate={customStartDate}
      customEndDate={customEndDate}
      onCustomDateChange={handleCustomDateChange}
      groupBy={groupBy}
      onGroupByChange={handleGroupByChange}
      recentSearches={recentSearches}
      onSelectRecentSearch={handleImmediateSearch}
      onRemoveRecentSearch={(query) => setRecentSearches(removeRecentSearch(query))}
      onClearRecentSearches={() => setRecentSearches(clearRecentSearches())}
      inputRef={searchInputRef}
    />
  );

  return (
    <div className="page-container">
      {/* Navigation Header */}
      <Navbar currentPage="search" />

      {/* Main Content */}
      <main
        id="main-content"
        tabIndex={-1}
        className={`content-container search-page-content ${compactHeader ? 'search-content-compact' : 'search-content-home'}`}
      >
        <h1 className="sr-only">Search podcast transcripts</h1>

        {!compactHeader && (
          <header className="text-center mb-6">
            <div className="flex justify-center mb-4">
              {renderLogo('h-24 sm:h-32 md:h-36')}
            </div>
            {!searchQuery && (
              <p className="text-lg max-w-xl mx-auto font-medium leading-relaxed mb-4">
                Search every word of your favorite podcasts
              </p>
            )}
          </header>
        )}

        <div className="w-full max-w-6xl mx-auto">
          {sharedChunkId && !hasSearched && (
            <SharedChunkPanel chunkId={sharedChunkId} />
          )}

          {podcastsError && (
            <div
              role="alert"
              className="mb-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border px-4 py-3 text-sm"
              style={{
                backgroundColor: 'var(--surface-secondary)',
                borderColor: 'var(--border-primary)',
                color: 'var(--text-secondary)',
              }}
            >
              <span>{podcastsError} Search still works across all shows.</span>
              <button
                type="button"
                onClick={() => setPodcastsRetryNonce(n => n + 1)}
                className="btn-secondary px-3 py-1.5 text-sm"
              >
                Retry podcast filters
              </button>
            </div>
          )}

          {/* Keep the search bar mounted in the same tree position so switching
              to/from compact results mode never steals focus from the input. */}
          <div className={compactHeader ? 'flex flex-col md:flex-row md:items-center gap-3 md:gap-6 mb-5' : ''}>
            <div className={compactHeader ? 'flex justify-center md:justify-start md:flex-shrink-0' : 'hidden'}>
              {compactHeader ? renderLogo('h-16 md:h-20 lg:h-24') : null}
            </div>
            <div className={compactHeader ? 'flex-1 min-w-0' : ''}>
              {searchBarElement}
            </div>
          </div>

          <div className={`transition-opacity duration-200 ${!showResults ? 'hidden' : ''}`}>
            <SearchResults
              key="search-results"
              query={submittedQuery || searchQuery || ''}
              correctedQuery={correctedQuery}
              relaxed={isRelaxed}
              onSearchInstead={handleImmediateSearch}
              results={searchResults}
              totalHits={totalHits}
              error={searchError}
              isSearching={isSearching}
              hasSearched={hasSearched}
              isLoadingMore={isLoadingMore}
              hasMore={searchResults.length < totalHits && totalHits > 0}
              onLoadMore={handleLoadMore}
              loadMoreError={loadMoreError}
              onRetryLoadMore={handleLoadMore}
              groupBy={groupBy}
              podcasts={podcasts}
              hasActiveFilters={hasActiveFilters}
              onClearFilters={handleClearFilters}
            />
          </div>

          {/* Mobile: Spacer to ensure scrollable content when search is focused */}
          {isSearchFocused && (
            <div className="md:hidden" style={{ height: '100vh' }}></div>
          )}
        </div>
      </main>

      <Footer />

      <KeyboardShortcutsDialog open={shortcutsOpen} onClose={() => setShortcutsOpen(false)} />
    </div>
  );
}
