'use client';

import React, { useState, useEffect, useRef } from 'react';
import ReactDOM from 'react-dom';
import { X, Check, RotateCcw } from 'lucide-react';
import { DateRange } from './SearchFilters';
import { GroupByOption } from './GroupByFilter';
import { PodcastConfig } from '@/types/podcast';
import { useFocusTrap } from '@/hooks/useFocusTrap';
import { validateCustomDateRange } from '@/lib/dateRange';

interface FilterModalProps {
  isOpen: boolean;
  onClose: () => void;
  // Current filter values
  podcasts: PodcastConfig[];
  selectedPodcasts: string[];
  dateRange: DateRange;
  groupBy: GroupByOption;
  customStartDate?: string;
  customEndDate?: string;
  // Change handlers
  onApplyFilters: (filters: {
    selectedPodcasts: string[];
    dateRange: DateRange;
    groupBy: GroupByOption;
    customStartDate: string;
    customEndDate: string;
  }) => void;
  onCustomDateChange?: (startDate: string, endDate: string) => void;
}

export default function FilterModal({
  isOpen,
  onClose,
  podcasts,
  selectedPodcasts,
  dateRange,
  groupBy,
  customStartDate = '',
  customEndDate = '',
  onApplyFilters
}: FilterModalProps) {
  // Local state for the modal (allows cancel functionality)
  const [localSelectedPodcasts, setLocalSelectedPodcasts] = useState<string[]>(selectedPodcasts);
  const [localDateRange, setLocalDateRange] = useState<DateRange>(dateRange);
  const [localGroupBy, setLocalGroupBy] = useState<GroupByOption>(groupBy);

  // Custom date range state (kept local so Cancel discards edits)
  const [showCustomDateInputs, setShowCustomDateInputs] = useState(false);
  const [localCustomStartDate, setLocalCustomStartDate] = useState(customStartDate);
  const [localCustomEndDate, setLocalCustomEndDate] = useState(customEndDate);
  const [customDateError, setCustomDateError] = useState<string | null>(null);
  const titleId = React.useId();
  const startDateId = React.useId();
  const endDateId = React.useId();
  const dateErrorId = React.useId();
  const startDateRef = useRef<HTMLInputElement>(null);
  const dialogRef = useFocusTrap<HTMLDivElement>(isOpen, onClose);

  // Update local state when props change / modal opens
  useEffect(() => {
    if (!isOpen) return;
    setLocalSelectedPodcasts(selectedPodcasts);
    setLocalDateRange(dateRange);
    setLocalGroupBy(groupBy);
    setLocalCustomStartDate(customStartDate);
    setLocalCustomEndDate(customEndDate);
    setShowCustomDateInputs(dateRange === 'custom');
    setCustomDateError(null);
  }, [isOpen, selectedPodcasts, dateRange, groupBy, customStartDate, customEndDate]);

  const handleApply = () => {
    if (localDateRange === 'custom') {
      const error = validateCustomDateRange(localCustomStartDate, localCustomEndDate);
      if (error) {
        setCustomDateError(error);
        startDateRef.current?.focus();
        return;
      }
    }
    onApplyFilters({
      selectedPodcasts: localSelectedPodcasts,
      dateRange: localDateRange,
      groupBy: localGroupBy,
      customStartDate: localCustomStartDate,
      customEndDate: localCustomEndDate
    });
    onClose();
  };

  const handleReset = () => {
    const enabledPodcastIds = podcasts.filter(p => p.enabled).map(p => p.id);
    setLocalSelectedPodcasts(enabledPodcastIds);
    setLocalDateRange('all');
    setLocalGroupBy('none');
    setShowCustomDateInputs(false);
    setLocalCustomStartDate('');
    setLocalCustomEndDate('');
    setCustomDateError(null);
  };

  const togglePodcast = (podcastId: string) => {
    setLocalSelectedPodcasts(prev =>
      prev.includes(podcastId)
        ? prev.filter(id => id !== podcastId)
        : [...prev, podcastId]
    );
  };

  const selectAllPodcasts = () => {
    const enabledPodcastIds = podcasts.filter(p => p.enabled).map(p => p.id);
    setLocalSelectedPodcasts(enabledPodcastIds);
  };

  const handleDateRangeChange = (range: DateRange) => {
    setLocalDateRange(range);
    setCustomDateError(null);
    if (range === 'custom') {
      setShowCustomDateInputs(true);
    } else {
      setShowCustomDateInputs(false);
    }
  };



  if (!isOpen) return null;

  const enabledPodcasts = podcasts.filter(p => p.enabled);

  return ReactDOM.createPortal(
    <div className="fixed inset-0 z-[9999]">
      {/* Backdrop */}
      <div
        className="absolute inset-0"
        style={{ background: 'rgba(0, 0, 0, 0.6)' }}
        onClick={onClose}
      />

      {/* Modal - positioned at bottom */}
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        className="absolute bottom-0 left-0 right-0 w-full max-h-[85vh] rounded-t-2xl flex flex-col"
        style={{
          background: 'var(--surface-elevated)',
          borderColor: 'rgba(255, 140, 66, 0.3)',
          borderWidth: '1px 1px 0 1px',
          borderStyle: 'solid',
          transform: 'translateY(0)',
          animation: 'slideUp 0.3s ease-out'
        }}
      >
        {/* Header */}
        <div className="modal-header">
          <h2 id={titleId} className="modal-title">Filters</h2>
          <button
            type="button"
            onClick={onClose}
            className="modal-close-btn min-w-11 min-h-11 flex items-center justify-center"
            aria-label="Close filters"
          >
            <X className="w-5 h-5" />
          </button>
        </div>

        {/* Content */}
        <div className="modal-content-scroll">
          <div className="modal-body">
            {/* Podcasts Section */}
            <div className="modal-item">
              <div className="flex items-center justify-between mb-3">
                <h3 className="modal-item-title">Podcasts</h3>
                <button
                  onClick={selectAllPodcasts}
                  className="text-sm nav-link-accent"
                >
                  Select All
                </button>
              </div>
              <div className="space-y-2">
                {enabledPodcasts.map(podcast => (
                  <label
                    key={podcast.id}
                    className="flex items-center gap-3 p-2 rounded-lg hover:bg-white/5 cursor-pointer transition-colors"
                  >
                    <input
                      type="checkbox"
                      checked={localSelectedPodcasts.includes(podcast.id)}
                      onChange={() => togglePodcast(podcast.id)}
                      className="accent-checkbox w-4 h-4 rounded border-gray-600 bg-gray-700"
                    />
                    <span className="text-sm leading-relaxed">{podcast.displayName}</span>
                  </label>
                ))}
              </div>
            </div>

            {/* Date Range Section */}
            <div className="modal-item">
              <h3 className="modal-item-title mb-3">Date Range</h3>
              <div className="space-y-2">
                {[
                  { value: 'all' as DateRange, label: 'All Time' },
                  { value: 'last_week' as DateRange, label: 'Last Week' },
                  { value: 'last_month' as DateRange, label: 'Last Month' },
                  { value: 'last_3_months' as DateRange, label: 'Last 3 Months' },
                  { value: 'last_year' as DateRange, label: 'Last Year' },
                  { value: 'custom' as DateRange, label: 'Custom Range' }
                ].map(option => (
                  <label
                    key={option.value}
                    className="flex items-center gap-3 p-2 rounded-lg hover:bg-white/5 cursor-pointer transition-colors"
                  >
                    <input
                      type="radio"
                      name="dateRange"
                      checked={localDateRange === option.value}
                      onChange={() => handleDateRangeChange(option.value)}
                      className="accent-checkbox w-4 h-4"
                    />
                    <span className="text-sm leading-relaxed">{option.label}</span>
                  </label>
                ))}
              </div>

              {/* Custom Date Inputs */}
              {(showCustomDateInputs || localDateRange === 'custom') && (
                <div className="mt-4 pt-4 border-t" style={{ borderColor: 'rgba(255, 255, 255, 0.1)' }}>
                  <div className="space-y-3">
                    <div>
                      <label htmlFor={startDateId} className="block text-xs mb-1" style={{ color: 'var(--text-muted)' }}>Start Date</label>
                      <input
                        ref={startDateRef}
                        id={startDateId}
                        type="date"
                        value={localCustomStartDate}
                        max={localCustomEndDate || undefined}
                        aria-invalid={Boolean(customDateError)}
                        aria-describedby={customDateError ? dateErrorId : undefined}
                        onChange={(e) => { setLocalCustomStartDate(e.target.value); setCustomDateError(null); }}
                        className="w-full px-3 py-2 rounded-lg border text-sm transition-colors"
                        style={{
                          background: 'rgba(255, 255, 255, 0.05)',
                          borderColor: customDateError ? 'var(--error)' : 'rgba(255, 255, 255, 0.2)',
                          color: 'var(--text-secondary)'
                        }}
                      />
                    </div>
                    <div>
                      <label htmlFor={endDateId} className="block text-xs mb-1" style={{ color: 'var(--text-muted)' }}>End Date</label>
                      <input
                        id={endDateId}
                        type="date"
                        value={localCustomEndDate}
                        min={localCustomStartDate || undefined}
                        aria-invalid={Boolean(customDateError)}
                        aria-describedby={customDateError ? dateErrorId : undefined}
                        onChange={(e) => { setLocalCustomEndDate(e.target.value); setCustomDateError(null); }}
                        className="w-full px-3 py-2 rounded-lg border text-sm transition-colors"
                        style={{
                          background: 'rgba(255, 255, 255, 0.05)',
                          borderColor: customDateError ? 'var(--error)' : 'rgba(255, 255, 255, 0.2)',
                          color: 'var(--text-secondary)'
                        }}
                      />
                    </div>
                    {customDateError && (
                      <p id={dateErrorId} role="alert" className="text-xs" style={{ color: 'var(--error)' }}>
                        {customDateError}
                      </p>
                    )}
                  </div>
                </div>
              )}
            </div>

            {/* Group By Section */}
            <div className="modal-item">
              <h3 className="modal-item-title mb-3">Group By</h3>
              <div className="space-y-2">
                {[
                  { value: 'none' as GroupByOption, label: 'None' },
                  { value: 'podcast' as GroupByOption, label: 'Podcast' },
                  { value: 'episode' as GroupByOption, label: 'Episode' }
                ].map(option => (
                  <label
                    key={option.value}
                    className="flex items-center gap-3 p-2 rounded-lg hover:bg-white/5 cursor-pointer transition-colors"
                  >
                    <input
                      type="radio"
                      name="groupBy"
                      checked={localGroupBy === option.value}
                      onChange={() => setLocalGroupBy(option.value)}
                      className="accent-checkbox w-4 h-4"
                    />
                    <span className="text-sm leading-relaxed">{option.label}</span>
                  </label>
                ))}
              </div>
            </div>
          </div>
        </div>

        {/* Footer */}
        <div className="p-4 border-t" style={{ borderColor: 'rgba(255, 255, 255, 0.1)' }}>
          <div className="flex gap-3">
            <button
              onClick={handleReset}
              className="btn-secondary flex items-center gap-2 px-4 py-3"
              style={{ display: 'inline-flex', alignItems: 'center' }}
            >
              <RotateCcw className="w-4 h-4" />
              Reset
            </button>
            <button
              onClick={handleApply}
              className="btn-primary flex-1 flex items-center justify-center gap-2 px-4 py-3"
              style={{ display: 'inline-flex', alignItems: 'center' }}
            >
              <Check className="w-4 h-4" />
              Apply Filters
            </button>
          </div>
        </div>
      </div>
    </div>,
    document.body
  );
}