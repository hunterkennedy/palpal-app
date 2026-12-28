'use client';

import { useState, useEffect, useCallback, useMemo, useRef, useTransition } from 'react';
import { useRouter, useSearchParams } from 'next/navigation';
import Image from 'next/image';
import SearchResults from '@/components/SearchResults';
import SearchBar from '@/components/SearchBar';
import Navbar from '@/components/Navbar';
import Footer from '@/components/Footer';
import { DateRange } from '@/components/SearchFilters';
import { GroupByOption } from '@/components/GroupByFilter';
import { SearchHit, ErrorState } from '@/types';
import { loadUserPreferences, saveUserPreferences } from '@/lib/cookies';
import { trackFeature, trackSearch } from '@/lib/analytics';
import { PodcastConfig } from '@/types/podcast';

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
  const [friendlyPlaceholders, setFriendlyPlaceholders] = useState<string[]>(["search..."]);
  const [isSearchFocused, setIsSearchFocused] = useState(false);

  const requestIdRef = useRef(0);
  const lastSnapshotRef = useRef<SearchSnapshot | null>(null);
  const submittedQueryRef = useRef('');
  const pageViewTracked = useRef(false);

  useEffect(() => {
    if (pageViewTracked.current) return;
    pageViewTracked.current = true;
    trackFeature('page', 'search');
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    fetch('/api/podcasts', { signal: controller.signal })
      .then(async (r) => {
        if (!r.ok) throw new Error(`podcasts request failed: ${r.status}`);
        const data: unknown = await r.json();
        return Array.isArray(data) ? data : [];
      })
      .then((data) => setPodcasts(data as PodcastConfig[]))
      .catch((err) => {
        if (err instanceof Error && err.name === 'AbortError') return;
        console.error('Failed to load podcasts:', err);
      });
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
  }) => {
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
      const isDefault = sorted.length === enabledPodcastIds.length &&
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

    // Update URL without triggering a Next.js re-render
    const newURL = url.pathname + (url.search ? url.search : '');
    window.history.replaceState(null, '', newURL);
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
        // Scroll so search bar is about 80px from top (leaving some space)
        window.scrollTo({
          top: offsetTop - 80,
          behavior: 'smooth'
        });
      }, 100); // Small delay to ensure focus is complete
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


  // Load user preferences from cookies and URL parameters on mount
  useEffect(() => {
    if (podcasts.length === 0) return;

    const savedPreferences = loadUserPreferences();

    // Set default to all enabled podcasts
    const initialEnabledIds = podcasts.filter(p => p.enabled).map(p => p.id);
    let initialPodcasts = initialEnabledIds;

    if (savedPreferences) {
      if (savedPreferences.selectedPodcasts) {
        initialPodcasts = savedPreferences.selectedPodcasts;
      }
    }

    setSelectedPodcasts(initialPodcasts);

    // Restore state from URL parameters (URL takes precedence over cookies)
    const urlQuery = searchParams?.get('q');
    const urlPodcasts = searchParams?.get('podcasts');
    const urlDateRange = searchParams?.get('dateRange') as DateRange;
    const urlGroupBy = searchParams?.get('groupBy') as GroupByOption;
    const urlStartDate = searchParams?.get('startDate');
    const urlEndDate = searchParams?.get('endDate');

    if (urlQuery) {
      setSearchQuery(urlQuery);
    }

    if (urlPodcasts) {
      const podcastList = urlPodcasts.split(',').filter(Boolean);
      // Validate that the podcasts exist
      const validPodcasts = podcastList.filter(id => podcasts.some(p => p.id === id));
      if (validPodcasts.length > 0) {
        setSelectedPodcasts(validPodcasts);
      }
    }

    if (urlDateRange && ['all', 'last_week', 'last_month', 'last_3_months', 'last_year', 'custom'].includes(urlDateRange)) {
      setDateRange(urlDateRange);
    }

    if (urlGroupBy && ['none', 'podcast', 'episode'].includes(urlGroupBy)) {
      setGroupBy(urlGroupBy);
    }

    if (urlStartDate) setCustomStartDate(urlStartDate);
    if (urlEndDate) setCustomEndDate(urlEndDate);

    setPreferencesLoaded(true);
  }, [searchParams, podcasts]);


  // Save preferences to cookies when they change (but only after initial load)
  useEffect(() => {
    if (preferencesLoaded) {
      saveUserPreferences({ selectedPodcasts });
    }
  }, [selectedPodcasts, preferencesLoaded]);

  // Sync all filter state to the URL in one effect to avoid multiple history entries
  useEffect(() => {
    if (preferencesLoaded) {
      updateURL({
        query: searchQuery,
        podcasts: selectedPodcasts,
        dateRange,
        groupBy,
        customStartDate,
        customEndDate,
      });
    }
  }, [
    searchQuery, selectedPodcasts, dateRange, groupBy,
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
      setIsSearching(false);
      return;
    }

    const requestId = ++requestIdRef.current;
    if (append) {
      setIsLoadingMore(true);
    } else {
      setIsSearching(true);
      setSearchError(null);
    }

    try {
      const enabledSelected = snapshot.selectedPodcasts.filter(
        id => snapshot.enabledPodcastIds.includes(id)
      );
      const isAll = enabledSelected.length === 0 ||
        enabledSelected.length === snapshot.enabledPodcastIds.length;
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

      // Add custom date parameters if date range is custom
      if (snapshot.dateRange === 'custom') {
        if (snapshot.customStartDate) requestParams.set('startDate', snapshot.customStartDate);
        if (snapshot.customEndDate) requestParams.set('endDate', snapshot.customEndDate);
      }

      const response = await fetch(`/api/search?${requestParams.toString()}`);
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
      } else {
        setSearchResults(hits);
        setCurrentPage(1);
        setTotalHits(total);
        setSubmittedQuery(query);
        submittedQueryRef.current = query;
        setCorrectedQuery(results.correctedQuery ?? null);
        setIsRelaxed(Boolean(results.relaxed));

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
        // Keep the results already on screen; just surface the failure in logs.
        return;
      }
      setSearchError(state);
      setSearchResults([]);
      setTotalHits(0);
      setCorrectedQuery(null);
      setIsRelaxed(false);
    } finally {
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

  // Search only on explicit submit (Enter key or form submit)
  const handleImmediateSearch = (query: string) => {
    const trimmed = query.trim();
    if (!trimmed) {
      handleSearchClear();
      return;
    }
    const snapshot = buildSnapshot({ query: trimmed });
    lastSnapshotRef.current = snapshot;
    startSearchTransition(async () => {
      setHasSearched(true);
      setCurrentPage(1);
      setSearchError(null);
      await performSearch(snapshot, 1, false);
    });
  };

  const handlePodcastSelectionChange = useCallback((next: string[]) => {
    setSelectedPodcasts(next);
  }, []);

  const handleDateRangeChange = useCallback((next: DateRange) => {
    setDateRange(next);
  }, []);

  const handleCustomDateChange = useCallback((startDate: string, endDate: string) => {
    setCustomStartDate(startDate);
    setCustomEndDate(endDate);
  }, []);

  const handleGroupByChange = useCallback((next: GroupByOption) => {
    setGroupBy(next);
  }, []);

  // Any filter change after a search immediately re-runs the current query.
  // React batches the state updates from modal apply, so this fires once with
  // the final filter values.
  const filterSignature = `${selectedPodcasts.join(',')}|${dateRange}|${customStartDate}|${customEndDate}`;
  const prevFilterSignatureRef = useRef<string | null>(null);
  useEffect(() => {
    if (!preferencesLoaded) return;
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
    setCorrectedQuery(null);
    setIsRelaxed(false);
    setIsSearching(false);
    setIsLoadingMore(false);
  }, []);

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
    setCorrectedQuery(null);
    setIsRelaxed(false);
    setIsSearching(false);
    setIsLoadingMore(false);

    // Clear URL parameters
    router.replace('/', { scroll: false });
  };

  const showResults = Boolean(searchQuery.trim() || submittedQuery);

  return (
    <div className="page-container">
      {/* Navigation Header */}
      <Navbar currentPage="search" />

      {/* Main Content */}
      <div className="content-container">
        <header className="text-center mb-8">
          <div className="mb-6 flex justify-center">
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
                className="h-20 sm:h-24 md:h-28 drop-shadow-2xl"
                style={{ width: 'auto', height: 'auto' }}
              />
            </button>
          </div>
          {!searchQuery && (
            <p className="text-lg max-w-xl mx-auto font-medium leading-relaxed mb-8">
              Search every word of your favorite podcasts
            </p>
          )}
        </header>

        <div className="max-w-4xl mx-auto">
          {/* Search Bar with integrated filters and podcast selector */}
          <SearchBar
            searchQuery={searchQuery}
            onSearchChange={handleSearchChange}
            onSearchClear={handleSearchClear}
            onSearchFocus={handleSearchFocus}
            onSearchBlur={handleSearchBlur}
            onSearch={handleImmediateSearch}
            placeholder={getSearchPlaceholder()}
            className="mb-6"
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
          />

          <div className={`transition-opacity duration-200 ${!showResults ? 'hidden' : ''}`}>
            <SearchResults
              key="search-results"
              query={submittedQuery || searchQuery || ''}
              correctedQuery={correctedQuery}
              relaxed={isRelaxed}
              onSearchInstead={(query) => {
                setSearchQuery(query);
                handleImmediateSearch(query);
              }}
              results={searchResults}
              totalHits={totalHits}
              error={searchError}
              isSearching={isSearching}
              hasSearched={hasSearched}
              isLoadingMore={isLoadingMore}
              hasMore={searchResults.length < totalHits && totalHits > 0}
              onLoadMore={handleLoadMore}
              groupBy={groupBy}
              podcasts={podcasts}
            />
          </div>

          {/* Mobile: Spacer to ensure scrollable content when search is focused */}
          {isSearchFocused && (
            <div className="md:hidden" style={{ height: '100vh' }}></div>
          )}
        </div>
      </div>

      <Footer />
    </div>
  );
}
