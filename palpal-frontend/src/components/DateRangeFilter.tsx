"use client";

import React, { useState, useRef, useEffect, useId } from 'react';
import { ChevronDown, Calendar } from 'lucide-react';
import { DateRange } from './SearchFilters';
import { validateCustomDateRange } from '@/lib/dateRange';

interface DateRangeFilterProps {
  dateRange: DateRange;
  onDateRangeChange: (range: DateRange) => void;
  onCustomDateChange?: (startDate: string, endDate: string) => void;
  customStartDate?: string;
  customEndDate?: string;
  className?: string;
}

export default function DateRangeFilter({
  dateRange,
  onDateRangeChange,
  onCustomDateChange,
  customStartDate = '',
  customEndDate = '',
  className = ''
}: DateRangeFilterProps) {
  const [isOpen, setIsOpen] = useState(false);
  const [showCustomInputs, setShowCustomInputs] = useState(dateRange === 'custom');
  const [draftStartDate, setDraftStartDate] = useState(customStartDate);
  const [draftEndDate, setDraftEndDate] = useState(customEndDate);
  const [dateError, setDateError] = useState<string | null>(null);
  const dropdownRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const startInputRef = useRef<HTMLInputElement>(null);
  const startId = useId();
  const endId = useId();
  const errorId = useId();
  const panelId = useId();

  const closeMenu = (restoreFocus: boolean) => {
    setIsOpen(false);
    setDateError(null);
    if (restoreFocus) triggerRef.current?.focus();
  };

  useEffect(() => {
    if (!isOpen) return;

    const handleClickOutside = (event: MouseEvent) => {
      if (dropdownRef.current && !dropdownRef.current.contains(event.target as Node)) {
        closeMenu(false);
      }
    };

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        closeMenu(true);
      }
    };
    document.addEventListener('mousedown', handleClickOutside);
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('mousedown', handleClickOutside);
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [isOpen]);

  // Keep the draft values in sync when the applied range changes from outside.
  useEffect(() => {
    setDraftStartDate(customStartDate);
    setDraftEndDate(customEndDate);
  }, [customStartDate, customEndDate]);

  useEffect(() => {
    if (!isOpen) setShowCustomInputs(dateRange === 'custom');
  }, [dateRange, isOpen]);

  const dateOptions = [
    { value: 'all' as DateRange, label: 'All time' },
    { value: 'last_week' as DateRange, label: 'Last week' },
    { value: 'last_month' as DateRange, label: 'Last month' },
    { value: 'last_3_months' as DateRange, label: 'Last 3 months' },
    { value: 'last_year' as DateRange, label: 'Last year' },
    { value: 'custom' as DateRange, label: 'Custom' }
  ];

  const currentRange = dateOptions.find(opt => opt.value === dateRange);

  const toggleMenu = () => {
    if (!isOpen) {
      setDraftStartDate(customStartDate);
      setDraftEndDate(customEndDate);
      setDateError(null);
      setShowCustomInputs(dateRange === 'custom');
      setIsOpen(true);
    } else {
      closeMenu(false);
    }
  };

  const handleCustomRangeClick = () => {
    setShowCustomInputs(true);
    setDateError(null);
    window.setTimeout(() => startInputRef.current?.focus(), 0);
  };

  const applyCustomRange = () => {
    const error = validateCustomDateRange(draftStartDate, draftEndDate);
    if (error) {
      setDateError(error);
      return;
    }
    onCustomDateChange?.(draftStartDate, draftEndDate);
    onDateRangeChange('custom');
    closeMenu(true);
  };

  return (
    <div className={`relative ${className}`} ref={dropdownRef}>
      <button
        ref={triggerRef}
        type="button"
        aria-label={`Date range: ${currentRange?.label ?? 'All time'}`}
        aria-expanded={isOpen}
        aria-controls={panelId}
        onClick={toggleMenu}
        className={`filter-trigger flex items-center gap-2 px-3.5 py-2 rounded-xl min-w-[11rem] h-10 ${dateRange !== 'all' ? 'is-active' : ''}`}
      >
        <div className="flex items-center justify-start w-4 h-4 flex-shrink-0">
          <Calendar className="w-4 h-4" aria-hidden="true" />
        </div>

        <span className="text-sm font-medium whitespace-nowrap flex-1 text-left">{currentRange?.label}</span>

        <ChevronDown
          className={`w-4 h-4 transition-transform duration-200 flex-shrink-0 ${isOpen ? 'rotate-180' : ''}`}
          aria-hidden="true"
        />
      </button>

      {isOpen && (
        <div id={panelId} className="filter-dropdown absolute top-full mt-1 left-0 w-64 rounded-xl z-[99999]">
          <div className="p-1.5" role="group" aria-label="Date range options">
            {dateOptions.map((option) => (
              <button
                key={option.value}
                type="button"
                onClick={() => {
                  if (option.value === 'custom') {
                    handleCustomRangeClick();
                  } else {
                    onDateRangeChange(option.value);
                    closeMenu(true);
                  }
                }}
                aria-pressed={option.value === 'custom' ? dateRange === 'custom' && showCustomInputs : dateRange === option.value}
                className={`w-full flex items-center gap-3 px-3 py-2.5 rounded-lg text-sm ${
                  dateRange === option.value ? 'filter-option-selected' : 'filter-option'
                }`}
              >
                <Calendar className="w-4 h-4" aria-hidden="true" />
                <span>{option.label}</span>
              </button>
            ))}

            {/* Custom Date Range Inputs */}
            {showCustomInputs && (
              <div className="mt-2 pt-2 space-y-2" style={{ borderTop: '1px solid var(--border-primary)' }}>
                <div>
                  <label htmlFor={startId} className="block text-xs mb-1" style={{ color: 'var(--text-muted)' }}>
                    Start Date
                  </label>
                  <input
                    ref={startInputRef}
                    id={startId}
                    type="date"
                    value={draftStartDate}
                    max={draftEndDate || undefined}
                    aria-invalid={Boolean(dateError)}
                    aria-describedby={dateError ? errorId : undefined}
                    onChange={(e) => {
                      setDraftStartDate(e.target.value);
                      setDateError(null);
                    }}
                    className="w-full px-3 py-2 rounded-md text-sm transition-colors"
                    style={{ background: 'var(--surface-primary)', border: '1px solid var(--border-primary)', color: 'var(--text-primary)' }}
                  />
                </div>
                <div>
                  <label htmlFor={endId} className="block text-xs mb-1" style={{ color: 'var(--text-muted)' }}>
                    End Date
                  </label>
                  <input
                    id={endId}
                    type="date"
                    value={draftEndDate}
                    min={draftStartDate || undefined}
                    aria-invalid={Boolean(dateError)}
                    aria-describedby={dateError ? errorId : undefined}
                    onChange={(e) => {
                      setDraftEndDate(e.target.value);
                      setDateError(null);
                    }}
                    className="w-full px-3 py-2 rounded-md text-sm transition-colors"
                    style={{ background: 'var(--surface-primary)', border: '1px solid var(--border-primary)', color: 'var(--text-primary)' }}
                  />
                </div>
                {dateError && (
                  <p id={errorId} role="alert" className="text-xs" style={{ color: 'var(--error)' }}>
                    {dateError}
                  </p>
                )}
                <button
                  type="button"
                  onClick={applyCustomRange}
                  className="btn-primary w-full px-3 py-2 text-sm"
                >
                  Apply custom range
                </button>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
