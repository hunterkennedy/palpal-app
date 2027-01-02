'use client';

import React, { useState, useEffect, useCallback } from 'react';
import { AlertTriangle, RefreshCw, ChevronDown, X, SearchX } from 'lucide-react';
import Link from 'next/link';
import Image from 'next/image';
import { SearchHit, ErrorState } from '@/types';
import { saveChunk, unsaveChunk, isChunkSaved, MAX_SAVED_CHUNKS } from '@/lib/cookies';
import { SearchResultsSkeleton } from '@/components/LoadingSkeleton';
import { PodcastConfig } from '@/types/podcast';
import { GroupByOption } from '@/components/GroupByFilter';
import SearchResultCard from '@/components/SearchResultCard';
import { trackFeature } from '@/lib/analytics';

interface SearchResultsProps {
  query: string;
  correctedQuery?: string | null;
  relaxed?: boolean;
  onSearchInstead?: (query: string) => void;
  results: SearchHit[];
  totalHits: number;
  error: ErrorState | null;
  isSearching: boolean;
  hasSearched: boolean;
  isLoadingMore?: boolean;
  hasMore?: boolean;
  onLoadMore?: () => void;
  loadMoreError?: string | null;
  onRetryLoadMore?: () => void;
  refreshSaveStatus?: boolean;
  groupBy?: GroupByOption;
  podcasts?: PodcastConfig[];
  hasActiveFilters?: boolean;
  onClearFilters?: () => void;
}


export default function SearchResults({
  query,
  correctedQuery,
  relaxed = false,
  onSearchInstead,
  results,
  totalHits,
  error,
  isSearching,
  hasSearched,
  isLoadingMore,
  hasMore,
  onLoadMore,
  loadMoreError,
  onRetryLoadMore,
  refreshSaveStatus,
  groupBy = 'none',
  podcasts,
  hasActiveFilters = false,
  onClearFilters,
}: SearchResultsProps) {
  const [savedChunkIds, setSavedChunkIds] = useState<Set<string>>(new Set());
  const [saveNotice, setSaveNotice] = useState<string | null>(null);
  const [saveAnnouncement, setSaveAnnouncement] = useState('');

  // Function to update saved state
  const updateSavedState = useCallback(() => {
    const newSavedIds = new Set<string>();
    results.forEach(result => {
      if (result.id && isChunkSaved(result.id)) {
        newSavedIds.add(result.id);
      }
    });
    setSavedChunkIds(newSavedIds);
  }, [results]);

  // Load saved chunks state on mount and when results change
  useEffect(() => {
    updateSavedState();
  }, [updateSavedState]);

  // Refresh save status when triggered from parent
  useEffect(() => {
    if (refreshSaveStatus) {
      updateSavedState();
    }
  }, [refreshSaveStatus, updateSavedState]);

  const handleSaveToggle = (hit: SearchHit) => {
    if (!hit.id) return;

    const isSaved = savedChunkIds.has(hit.id);

    if (isSaved) {
      trackFeature('save', 'unsave');
      unsaveChunk(hit.id);
      setSaveNotice(null);
      setSaveAnnouncement(`Removed “${hit.episode_title}” from saved clips.`);
      setSavedChunkIds(prev => {
        const next = new Set(prev);
        next.delete(hit.id);
        return next;
      });
    } else {
      const endSecs = Math.floor(hit.end_time);
      const endFormatted = `${String(Math.floor(endSecs / 60)).padStart(2, '0')}:${String(endSecs % 60).padStart(2, '0')}`;
      const chunkData = {
        id: hit.id,
        text: hit.text,
        episode_title: hit.episode_title,
        video_id: hit.video_id,
        start_formatted: hit.start_formatted,
        end_formatted: endFormatted,
        podcast_name: hit.podcast_name,
        source_name: hit.source_name,
        podcast_id: hit.podcast_id,
        episode_id: hit.episode_id,
        site: hit.site,
      };
      trackFeature('save', 'save');
      const result = saveChunk(chunkData);
      if (!result.stored) {
        setSaveNotice('Could not save this chunk — browser storage is unavailable or full.');
        return;
      }
      if (result.evicted) {
        setSaveNotice(
          `Saved limit reached (${MAX_SAVED_CHUNKS}). The oldest saved chunk`
          + (result.evicted.episode_title ? ` from “${result.evicted.episode_title}”` : '')
          + ' was removed to make room.',
        );
      } else {
        setSaveNotice(null);
      }
      setSaveAnnouncement(`Saved “${hit.episode_title}” at ${hit.start_formatted}.`);
      setSavedChunkIds(prev => {
        const next = new Set(prev).add(hit.id);
        return next;
      });
    }
  };

  // Group results based on groupBy option
  const groupedResults = React.useMemo(() => {
    if (groupBy === 'none') {
      return { ungrouped: results };
    }

    const groups: Record<string, SearchHit[]> = {};

    results.forEach(hit => {
      let groupKey: string;

      if (groupBy === 'episode') {
        groupKey = hit.episode_id || 'unknown';
      } else if (groupBy === 'podcast') {
        groupKey = hit.podcast_id || 'unknown';
      } else {
        groupKey = 'ungrouped';
      }

      if (!groups[groupKey]) {
        groups[groupKey] = [];
      }
      groups[groupKey].push(hit);
    });

    return groups;
  }, [results, groupBy]);

  // Get group title for display
  const getGroupTitle = (groupKey: string, hits: SearchHit[]) => {
    if (groupBy === 'episode') {
      return hits[0]?.episode_title || 'Unknown Episode';
    } else if (groupBy === 'podcast') {
      return hits[0]?.podcast_name || 'Unknown Podcast';
    }
    return '';
  };

  if (error) {
    return (
      <div className="card-primary border-red-500/30" role="alert">
        <div className="text-center">
          <div className="flex items-center justify-center mb-4">
            <AlertTriangle className="w-8 h-8 text-red-400" aria-hidden="true" />
          </div>

          <h2 className="heading-secondary text-red-400 mb-2">
            {error.title}
          </h2>

          <p className="text-body mb-6">
            {error.message}
          </p>

          {error.action && (
            <button
              type="button"
              onClick={error.action.handler}
              className="btn-primary"
            >
              <RefreshCw className="w-4 h-4" aria-hidden="true" />
              <span>{error.action.label}</span>
            </button>
          )}
        </div>
      </div>
    );
  }

  if (isSearching) {
    return (
      <div role="status" aria-live="polite">
        <span className="sr-only">Searching{query ? ` for ${query}` : ''}…</span>
        <SearchResultsSkeleton />
      </div>
    );
  }

  if (results.length === 0) {
    return (
      <div className="content-card p-5 sm:p-6">
        {hasSearched ? (
          <div className="flex flex-col sm:flex-row sm:items-start gap-4">
            <div
              className="flex-shrink-0 w-10 h-10 rounded-xl flex items-center justify-center"
              style={{
                background: 'rgba(254, 133, 0, 0.1)',
                border: '1px solid rgba(254, 133, 0, 0.35)',
                color: 'var(--accent-primary)',
              }}
              aria-hidden="true"
            >
              <SearchX className="w-5 h-5" />
            </div>
            <div className="min-w-0 flex-1" role="status" aria-live="polite">
              <h2 className="text-lg font-semibold mb-1" style={{ color: 'var(--text-primary)' }}>
                No results found for &ldquo;{query}&rdquo;
              </h2>
              <p className="text-meta mb-2">Try different keywords or broaden your filters.</p>
              <p className="text-meta">
                Search tip: use <code>&quot;exact phrase&quot;</code>, <code>-exclude</code> to remove a word,
                or <code>OR</code> to match either term.
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-2 sm:flex-shrink-0">
              {hasActiveFilters && onClearFilters && (
                <button type="button" onClick={onClearFilters} className="btn-secondary btn-sm">
                  Clear filters
                </button>
              )}
              <Link href="/about#search-tips" className="btn-ghost btn-sm">
                Search tips
              </Link>
            </div>
          </div>
        ) : (
          <p className="text-meta text-center" role="status" aria-live="polite">Press Enter to search</p>
        )}
      </div>
    );
  }

  return (
    <div
      className="space-y-6"
      role="region"
      aria-label="Search results"
    >
      <h2 className="sr-only">Search results</h2>
      <div className="sr-only" role="status" aria-live="polite" aria-atomic="true">
        {saveAnnouncement}
      </div>
      {correctedQuery ? (
        <p className="text-meta" role="status" aria-live="polite">
          Showing results for &ldquo;<em>{correctedQuery}</em>&rdquo;.{' '}
          {onSearchInstead && (
            <button
              type="button"
              onClick={() => onSearchInstead(query)}
              className="underline hover:text-orange-400 rounded"
            >
              Search instead for &ldquo;{query}&rdquo;
            </button>
          )}
        </p>
      ) : relaxed ? (
        <p className="text-meta" role="status" aria-live="polite">
          No exact matches for &ldquo;{query}&rdquo; &mdash; showing broader results using partial terms.
        </p>
      ) : null}
      <p className="text-meta" role="status" aria-live="polite">
        {totalHits >= 1000 ? '1000+' : totalHits} result{totalHits !== 1 ? 's' : ''}
        {!correctedQuery && !relaxed && <> for &ldquo;{query}&rdquo;</>}
      </p>

      {saveNotice && (
        <div
          role="status"
          aria-live="polite"
          className="flex items-start justify-between gap-3 rounded-xl border px-4 py-3 text-sm"
          style={{
            backgroundColor: 'var(--surface-secondary)',
            borderColor: 'var(--border-primary)',
            color: 'var(--text-secondary)',
          }}
        >
          <span>{saveNotice}</span>
          <button
            type="button"
            onClick={() => setSaveNotice(null)}
            className="flex-shrink-0 flex items-center justify-center min-w-11 min-h-11 rounded hover:opacity-80"
            style={{ color: 'var(--text-muted)' }}
            aria-label="Dismiss saved limit warning"
          >
            <X className="w-4 h-4" aria-hidden="true" />
          </button>
        </div>
      )}

      <div className="space-y-6">
        {Object.entries(groupedResults).map(([groupKey, hits]) => (
          <div key={groupKey} className={groupBy !== 'none' ? 'space-y-4' : ''}>
            {/* Group Header */}
            {groupBy !== 'none' && (
              <div className="sticky top-0 z-10 py-2 border-b backdrop-blur-sm"
                   style={{
                     backgroundColor: 'var(--bg-primary)',
                     borderColor: 'var(--border-primary)'
                   }}>
                <h3 className="text-lg font-semibold flex items-center gap-3"
                    style={{ color: 'var(--text-primary)' }}>
                  {groupBy === 'podcast' && (() => {
                    const podcastConfig = podcasts?.find(p => p.id === hits[0]?.podcast_id) ?? null;
                    return podcastConfig?.image ? (
                      <Image
                        src={podcastConfig.image}
                        alt=""
                        width={24}
                        height={24}
                        unoptimized
                        className="rounded-full flex-shrink-0"
                      />
                    ) : null;
                  })()}
                  <span>{getGroupTitle(groupKey, hits)}</span>
                  <span className="text-sm font-normal" style={{ color: 'var(--text-muted)' }}>
                    {hits.length} shown
                  </span>
                </h3>
              </div>
            )}

            {/* Results in this group */}
            <div
              className={`${groupBy !== 'none' ? 'ml-4 space-y-5' : 'space-y-5'}`}
              role="list"
              aria-label={groupBy !== 'none' ? `${getGroupTitle(groupKey, hits)} results` : 'Search results list'}
            >
              {hits.map((hit, index) => (
                <SearchResultCard
                  key={hit.id || `${groupKey}-${index}`}
                  hit={hit}
                  query={query}
                  groupKey={groupKey}
                  index={index}
                  isSaved={hit.id ? savedChunkIds.has(hit.id) : false}
                  onSaveToggle={handleSaveToggle}
                  podcasts={podcasts}
                />
              ))}
            </div>
          </div>
        ))}
      </div>

      {loadMoreError && (
        <div
          role="alert"
          className="flex flex-col sm:flex-row items-center justify-center gap-3 rounded-xl border px-4 py-3 text-sm"
          style={{
            backgroundColor: 'var(--surface-secondary)',
            borderColor: 'var(--error)',
            color: 'var(--text-secondary)',
          }}
        >
          <span>{loadMoreError}</span>
          <button
            type="button"
            onClick={onRetryLoadMore ?? onLoadMore}
            className="btn-secondary btn-sm"
          >
            Retry loading more
          </button>
        </div>
      )}

      {hasMore && (
        <div className="flex justify-center pt-2">
          <button
            type="button"
            onClick={onLoadMore}
            disabled={isLoadingMore}
            className="btn-secondary"
          >
            {isLoadingMore ? (
              <RefreshCw className="w-4 h-4 animate-spin" aria-hidden="true" />
            ) : (
              <ChevronDown className="w-4 h-4" aria-hidden="true" />
            )}
            <span>{isLoadingMore ? 'Loading...' : 'Load more'}</span>
          </button>
        </div>
      )}
    </div>
  );
}
