"use client";

import React, { useState, useEffect, useRef, useCallback } from 'react';
import dynamic from 'next/dynamic';
import Image from 'next/image';
import { X, SlidersHorizontal, Search, ChevronDown, Check } from 'lucide-react';
import { DateRange } from './SearchFilters';
import DateRangeFilter from './DateRangeFilter';
import GroupByFilter, { GroupByOption } from './GroupByFilter';
import { PodcastConfig } from '@/types/podcast';
import { trackFeature } from '@/lib/analytics';

// Mobile-only filter sheet; split out so desktop visitors don't download it.
const FilterModal = dynamic(() => import('./FilterModal'), {
  ssr: false,
  loading: () => null,
});

interface SearchBarProps {
  searchQuery: string;
  onSearchChange: (query: string) => void;
  onSearchClear?: () => void;
  onSearchFocus?: (inputElement: HTMLInputElement) => void;
  onSearchBlur?: () => void;
  onSearch?: (query: string) => void;
  placeholder?: string;
  className?: string;
  podcasts: PodcastConfig[];
  selectedPodcasts: string[];
  onPodcastSelectionChange: (podcasts: string[]) => void;
  dateRange: DateRange;
  onDateRangeChange: (range: DateRange) => void;
  customStartDate?: string;
  customEndDate?: string;
  onCustomDateChange?: (startDate: string, endDate: string) => void;
  groupBy: GroupByOption;
  onGroupByChange: (groupBy: GroupByOption) => void;
  recentSearches?: string[];
  onSelectRecentSearch?: (query: string) => void;
  onRemoveRecentSearch?: (query: string) => void;
  onClearRecentSearches?: () => void;
  inputRef?: React.RefObject<HTMLInputElement | null>;
}

export default function SearchBar({
  searchQuery,
  onSearchChange,
  onSearchClear,
  onSearchFocus,
  onSearchBlur,
  onSearch,
  placeholder = "Search for your favorite podcast...",
  className = '',
  podcasts,
  selectedPodcasts,
  onPodcastSelectionChange,
  dateRange,
  onDateRangeChange,
  customStartDate = '',
  customEndDate = '',
  onCustomDateChange,
  groupBy,
  onGroupByChange,
  recentSearches = [],
  onSelectRecentSearch,
  onRemoveRecentSearch,
  onClearRecentSearches,
  inputRef,
}: SearchBarProps) {
  const [showFilterModal, setShowFilterModal] = useState(false);
  const [showPodcastDropdown, setShowPodcastDropdown] = useState(false);
  const podcastDropdownRef = useRef<HTMLDivElement>(null);
  const podcastTriggerRef = useRef<HTMLButtonElement>(null);
  const podcastPanelRef = useRef<HTMLDivElement>(null);

  const closePodcastDropdown = useCallback((restoreFocus: boolean) => {
    setShowPodcastDropdown(false);
    if (restoreFocus) podcastTriggerRef.current?.focus();
  }, []);

  // Close podcast dropdown on click-outside or Escape; move focus into the
  // panel when opened so keyboard users can use arrow keys immediately.
  useEffect(() => {
    if (!showPodcastDropdown) return;
    const handleClickOutside = (event: MouseEvent) => {
      if (podcastDropdownRef.current && !podcastDropdownRef.current.contains(event.target as Node)) {
        closePodcastDropdown(false);
      }
    };
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        closePodcastDropdown(true);
      }
    };
    document.addEventListener('mousedown', handleClickOutside);
    document.addEventListener('keydown', handleKeyDown);

    const frame = window.requestAnimationFrame(() => {
      const selected = podcastPanelRef.current?.querySelector<HTMLElement>('[aria-selected="true"]');
      const first = podcastPanelRef.current?.querySelector<HTMLElement>('[role="option"]');
      (selected ?? first)?.focus();
    });

    return () => {
      window.cancelAnimationFrame(frame);
      document.removeEventListener('mousedown', handleClickOutside);
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [showPodcastDropdown, closePodcastDropdown]);

  const enabledPodcasts = podcasts.filter(p => p.enabled);
  const allIds = enabledPodcasts.map(p => p.id);
  const isAllMode = selectedPodcasts.length === 0 || selectedPodcasts.length === allIds.length;
  const selectedPod = selectedPodcasts.length === 1
    ? enabledPodcasts.find(p => p.id === selectedPodcasts[0])
    : null;

  const handlePodcastSelect = (podcastId: string) => {
    if (isAllMode) {
      onPodcastSelectionChange([podcastId]);
    } else {
      const isSelected = selectedPodcasts.includes(podcastId);
      const newSelection = isSelected
        ? selectedPodcasts.filter(id => id !== podcastId)
        : [...selectedPodcasts, podcastId];
      onPodcastSelectionChange(newSelection);
    }
  };

  const handleAllSelect = () => {
    onPodcastSelectionChange([]);
    closePodcastDropdown(true);
  };

  const chipLabel = isAllMode
    ? 'All shows'
    : selectedPod
      ? selectedPod.displayName
      : `${selectedPodcasts.length} shows`;

  const handleSearchChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    onSearchChange(e.target.value);
  };

  const handleSearchSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    onSearch?.(searchQuery);
  };

  const handleClearSearch = () => {
    if (onSearchClear) {
      onSearchClear();
    } else {
      onSearchChange('');
    }
  };

  const openFilterModal = () => {
    trackFeature('filters', 'modal_open');
    setShowFilterModal(true);
  };

  const togglePodcastDropdown = () => {
    if (!showPodcastDropdown) {
      trackFeature('filters', 'podcast_dropdown_open');
    }
    setShowPodcastDropdown(v => !v);
  };

  const handlePodcastPanelKeyDown = (event: React.KeyboardEvent<HTMLDivElement>) => {
    const options = Array.from(
      podcastPanelRef.current?.querySelectorAll<HTMLElement>('[role="option"]') ?? [],
    );
    if (options.length === 0) return;
    const currentIndex = options.indexOf(document.activeElement as HTMLElement);
    let nextIndex: number | null = null;

    if (event.key === 'ArrowDown') nextIndex = (currentIndex + 1) % options.length;
    if (event.key === 'ArrowUp') nextIndex = (currentIndex - 1 + options.length) % options.length;
    if (event.key === 'Home') nextIndex = 0;
    if (event.key === 'End') nextIndex = options.length - 1;

    if (nextIndex !== null) {
      event.preventDefault();
      options[nextIndex]?.focus();
    }
  };

  const handleApplyFilters = (filters: {
    selectedPodcasts: string[];
    dateRange: DateRange;
    groupBy: GroupByOption;
    customStartDate: string;
    customEndDate: string;
  }) => {
    onPodcastSelectionChange(filters.selectedPodcasts);
    onDateRangeChange(filters.dateRange);
    onGroupByChange(filters.groupBy);
    if (filters.dateRange === 'custom') {
      handleCustomDateChange(filters.customStartDate, filters.customEndDate);
    }
    trackFeature('filters', 'applied');
  };

  const handleCustomDateChange = useCallback((startDate: string, endDate: string) => {
    onCustomDateChange?.(startDate, endDate);
  }, [onCustomDateChange]);

  const isPodcastFiltered = !isAllMode;
  const hasActiveFilters = isPodcastFiltered || dateRange !== 'all' || groupBy !== 'none';

  return (
    <div className={`relative z-50 ${className}`}>

      {/* ── Desktop filter row ── */}
      <div className="hidden md:flex items-center justify-end gap-3 mb-5 max-w-4xl mx-auto">
        <div
          className="flex items-center gap-1 px-2 py-1.5 rounded-2xl"
          style={{
            background: 'var(--surface-secondary)',
            border: '1px solid var(--border-secondary)',
          }}
        >
          <DateRangeFilter
            dateRange={dateRange}
            onDateRangeChange={onDateRangeChange}
            onCustomDateChange={handleCustomDateChange}
            customStartDate={customStartDate}
            customEndDate={customEndDate}
          />
          <div className="w-px h-4 mx-1 flex-shrink-0" style={{ background: 'rgba(255,255,255,0.1)' }} />
          <GroupByFilter
            groupBy={groupBy}
            onGroupByChange={onGroupByChange}
          />
        </div>
      </div>

      {/* ── Mobile filter button ── */}
      <div className="md:hidden mb-4 max-w-4xl mx-auto">
        <button
          type="button"
          onClick={openFilterModal}
          className="relative w-full flex items-center justify-center gap-2 py-3 rounded-2xl text-sm font-medium transition-all duration-200 min-h-11"
          style={{
            background: hasActiveFilters
              ? 'rgba(255,140,66,0.08)'
              : 'rgba(255,255,255,0.04)',
            border: `1px solid ${hasActiveFilters ? 'rgba(255,140,66,0.3)' : 'rgba(255,255,255,0.08)'}`,
            color: hasActiveFilters ? 'var(--accent-primary)' : 'var(--text-muted)',
          }}
          aria-label="Open filters"
        >
          <SlidersHorizontal className="w-4 h-4" aria-hidden="true" />
          <span>{hasActiveFilters ? 'Filters active' : 'Filters'}</span>
          {hasActiveFilters && (
            <span
              className="w-1.5 h-1.5 rounded-full absolute top-2.5 right-3"
              style={{ background: 'var(--accent-primary)' }}
              aria-hidden="true"
            />
          )}
        </button>
      </div>

      {/* ── Search capsule + podcast dropdown wrapper ── */}
      <div className="relative max-w-4xl mx-auto" ref={podcastDropdownRef}>
        <form role="search" onSubmit={handleSearchSubmit}>
          <div
            className="search-bar-enhanced flex items-center rounded-[28px] overflow-hidden"
            style={{ minHeight: '72px' }}
          >
            {/* Search icon */}
            <div className="pl-6 pr-3 flex-shrink-0 pointer-events-none">
              <Search
                className="w-5 h-5 transition-colors duration-200"
                style={{ color: searchQuery ? 'var(--accent-primary)' : 'var(--text-muted)' }}
                aria-hidden="true"
              />
            </div>

            {/* Scope chip — desktop only */}
            <button
              ref={podcastTriggerRef}
              type="button"
              onClick={togglePodcastDropdown}
              aria-haspopup="listbox"
              aria-expanded={showPodcastDropdown}
              aria-controls="podcast-scope-panel"
              aria-label={`Podcast scope: ${chipLabel}`}
              className="hidden md:flex items-center gap-1.5 flex-shrink-0 rounded-full px-3 py-1.5 text-sm font-medium transition-all duration-200 min-h-11"
              style={{
                background: !isAllMode ? 'rgba(254,133,0,0.12)' : 'var(--surface-elevated)',
                border: `1px solid ${!isAllMode ? 'rgba(254,133,0,0.35)' : 'var(--border-secondary)'}`,
                color: !isAllMode ? 'var(--accent-primary)' : 'var(--text-muted)',
              }}
            >
              {selectedPod?.image && (
                <Image
                  src={selectedPod.image}
                  alt=""
                  width={16}
                  height={16}
                  unoptimized
                  className="w-4 h-4 rounded-full object-cover flex-shrink-0"
                />
              )}
              <span className="max-w-[140px] truncate">{chipLabel}</span>
              <ChevronDown
                className="w-3 h-3 flex-shrink-0 transition-transform duration-200"
                style={{ transform: showPodcastDropdown ? 'rotate(180deg)' : 'rotate(0deg)' }}
                aria-hidden="true"
              />
            </button>

            {/* Divider between chip and input — desktop only */}
            <div
              className="hidden md:block w-px h-6 mx-3 flex-shrink-0"
              style={{ background: 'rgba(255,255,255,0.12)' }}
              aria-hidden="true"
            />

            {/* Input */}
            <input
              ref={inputRef}
              type="search"
              value={searchQuery}
              aria-label="Search transcripts"
              aria-keyshortcuts="/"
              onChange={handleSearchChange}
              onKeyDown={(e) => {
                if (e.key === 'Escape' && searchQuery) {
                  e.preventDefault();
                  handleClearSearch();
                }
              }}
              onFocus={(e) => onSearchFocus?.(e.target)}
              onBlur={onSearchBlur}
              placeholder={placeholder}
              className="flex-1 bg-transparent py-5 text-lg font-medium min-w-0"
              style={{ color: 'var(--text-primary)' }}
              enterKeyHint="search"
            />

            {/* Clear button */}
            {searchQuery && (
              <button
                type="button"
                onClick={handleClearSearch}
                className="flex-shrink-0 flex items-center justify-center min-w-11 min-h-11 mx-1 rounded-full transition-all duration-150 hover:text-[var(--text-primary)]"
                style={{ color: 'var(--text-muted)' }}
                aria-label="Clear search"
              >
                <X className="w-4 h-4" aria-hidden="true" />
              </button>
            )}

            {/* Submit */}
            <button
              type="submit"
              className="flex items-center gap-2.5 px-5 sm:px-7 self-stretch flex-shrink-0 font-semibold text-sm tracking-wide transition-all duration-200 hover:bg-[var(--surface-elevated)]"
              style={{
                background: 'var(--surface-primary)',
                color: 'var(--accent-primary)',
                borderLeft: '1px solid rgba(254, 133, 0, 0.6)',
              }}
              aria-label="Search"
            >
              <Search className="w-4 h-4 flex-shrink-0" aria-hidden="true" />
              <span className="hidden sm:inline">Search</span>
            </button>
          </div>
        </form>

        {/* ── Podcast dropdown panel ── */}
        {showPodcastDropdown && (
          <div
            ref={podcastPanelRef}
            id="podcast-scope-panel"
            role="listbox"
            aria-label="Podcast scope"
            aria-multiselectable="true"
            onKeyDown={handlePodcastPanelKeyDown}
            className="absolute top-full left-0 right-0 mt-3 rounded-2xl overflow-hidden z-50"
            style={{
              background: 'var(--surface-primary)',
              border: '1px solid var(--border-primary)',
              boxShadow: '0 12px 40px rgba(0,0,0,0.5)',
            }}
          >
            <div className="px-5 py-2 text-xs" style={{ color: 'var(--text-muted)' }}>
              Choose one or more shows. Selecting one here narrows the search to it.
            </div>

            {/* All shows */}
            <PodcastOption
              isSelected={isAllMode}
              onClick={handleAllSelect}
            >
              <div
                className="w-12 h-12 rounded-xl flex items-center justify-center flex-shrink-0"
                style={{ background: 'var(--surface-elevated)' }}
              >
                <Search className="w-5 h-5" style={{ color: 'var(--text-muted)' }} aria-hidden="true" />
              </div>
              <div>
                <div className="font-semibold text-base" style={{ color: 'var(--text-primary)' }}>
                  All shows
                </div>
                <div className="text-sm" style={{ color: 'var(--text-muted)' }}>
                  Search across everything
                </div>
              </div>
              {isAllMode && (
                <Check className="w-4 h-4 ml-auto flex-shrink-0" style={{ color: 'var(--accent-primary)' }} aria-hidden="true" />
              )}
            </PodcastOption>

            <div style={{ height: '1px', background: 'var(--border-secondary)' }} />

            <div style={{ maxHeight: '320px', overflowY: 'auto' }}>
            {enabledPodcasts.map((podcast, i) => {
              const isSelected = !isAllMode && selectedPodcasts.includes(podcast.id);
              return (
                <React.Fragment key={podcast.id}>
                  <PodcastOption
                    isSelected={isSelected}
                    onClick={() => handlePodcastSelect(podcast.id)}
                  >
                    <div
                      className="w-12 h-12 rounded-xl overflow-hidden flex-shrink-0 flex items-center justify-center"
                      style={{ background: 'var(--surface-elevated)' }}
                    >
                      {podcast.image ? (
                        <Image
                          src={podcast.image}
                          alt=""
                          width={48}
                          height={48}
                          unoptimized
                          className="w-full h-full object-cover"
                        />
                      ) : (
                        <span className="text-xl font-bold" style={{ color: 'var(--text-muted)' }}>
                          {podcast.displayName.charAt(0).toUpperCase()}
                        </span>
                      )}
                    </div>
                    <span className="font-semibold text-base" style={{ color: 'var(--text-primary)' }}>
                      {podcast.displayName}
                    </span>
                    {isSelected && (
                      <Check className="w-4 h-4 ml-auto flex-shrink-0" style={{ color: 'var(--accent-primary)' }} aria-hidden="true" />
                    )}
                  </PodcastOption>
                  {i < enabledPodcasts.length - 1 && (
                    <div style={{ height: '1px', background: 'var(--border-secondary)', opacity: 0.5 }} />
                  )}
                </React.Fragment>
              );
            })}
            </div>
          </div>
        )}
      </div>

      {/* Recent searches (local to this browser) */}
      {searchQuery === '' && recentSearches.length > 0 && (
        <div
          className="mt-3 max-w-4xl mx-auto flex flex-wrap items-center justify-center gap-2 text-sm"
          aria-label="Recent searches"
          role="group"
        >
          <span style={{ color: 'var(--text-muted)' }}>Recent:</span>
          {recentSearches.map(query => (
            <span
              key={query}
              className="inline-flex items-center rounded-full border max-w-full"
              style={{ borderColor: 'var(--border-primary)', background: 'var(--surface-secondary)' }}
            >
              <button
                type="button"
                onClick={() => onSelectRecentSearch?.(query)}
                className="pl-3 pr-1.5 py-1 min-h-11 max-w-[220px] truncate hover:text-[var(--text-primary)]"
                style={{ color: 'var(--text-secondary)' }}
                aria-label={`Search recent query: ${query}`}
              >
                {query}
              </button>
              <button
                type="button"
                onClick={() => onRemoveRecentSearch?.(query)}
                className="flex items-center justify-center min-w-11 min-h-11 pr-2 rounded-r-full hover:text-[var(--text-primary)]"
                style={{ color: 'var(--text-muted)' }}
                aria-label={`Remove recent search: ${query}`}
              >
                <X className="w-3.5 h-3.5" aria-hidden="true" />
              </button>
            </span>
          ))}
          <button
            type="button"
            onClick={onClearRecentSearches}
            className="underline underline-offset-2 px-2 min-h-11 hover:text-[var(--text-primary)]"
            style={{ color: 'var(--text-muted)' }}
          >
            Clear
          </button>
        </div>
      )}

      {/* Filter Modal (mobile) */}
      {showFilterModal ? (
        <FilterModal
          isOpen
          onClose={() => setShowFilterModal(false)}
          podcasts={podcasts}
          selectedPodcasts={selectedPodcasts}
          dateRange={dateRange}
          groupBy={groupBy}
          customStartDate={customStartDate}
          customEndDate={customEndDate}
          onApplyFilters={handleApplyFilters}
          onCustomDateChange={handleCustomDateChange}
        />
      ) : null}
    </div>
  );
}

function PodcastOption({
  isSelected,
  onClick,
  children,
}: {
  isSelected: boolean;
  onClick: () => void;
  children: React.ReactNode;
}) {
  const [hovered, setHovered] = useState(false);

  return (
    <button
      type="button"
      role="option"
      aria-selected={isSelected}
      onClick={onClick}
      onMouseEnter={() => setHovered(true)}
      onMouseLeave={() => setHovered(false)}
      className="w-full flex items-center gap-4 px-5 py-4 text-left transition-colors duration-150"
      style={{
        background: isSelected
          ? 'rgba(254,133,0,0.08)'
          : hovered
            ? 'rgba(255,255,255,0.04)'
            : 'transparent',
        borderLeft: `3px solid ${isSelected ? 'var(--accent-primary)' : 'transparent'}`,
      }}
    >
      {children}
    </button>
  );
}
