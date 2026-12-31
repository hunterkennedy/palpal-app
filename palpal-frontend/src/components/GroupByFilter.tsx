"use client";

import React, { useState, useRef, useEffect, useId } from 'react';
import { ChevronDown, Layers, Grid, Minus } from 'lucide-react';

export type GroupByOption = 'none' | 'episode' | 'podcast';

interface GroupByFilterProps {
  groupBy: GroupByOption;
  onGroupByChange: (groupBy: GroupByOption) => void;
  className?: string;
}

export default function GroupByFilter({
  groupBy,
  onGroupByChange,
  className = ''
}: GroupByFilterProps) {
  const [isOpen, setIsOpen] = useState(false);
  const dropdownRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const panelId = useId();

  const closeMenu = (restoreFocus: boolean) => {
    setIsOpen(false);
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

  const groupByOptions = [
    { value: 'none' as GroupByOption, label: 'No grouping', icon: Minus },
    { value: 'episode' as GroupByOption, label: 'By episode', icon: Layers },
    { value: 'podcast' as GroupByOption, label: 'By podcast', icon: Grid }
  ];

  const currentGroupBy = groupByOptions.find(opt => opt.value === groupBy);
  const CurrentIcon = currentGroupBy?.icon || Layers;

  return (
    <div className={`relative ${className}`} ref={dropdownRef}>
      <button
        ref={triggerRef}
        type="button"
        aria-label={`Group results: ${currentGroupBy?.label ?? 'No grouping'}`}
        aria-expanded={isOpen}
        aria-controls={panelId}
        onClick={() => setIsOpen(open => !open)}
        className={`filter-trigger flex items-center gap-2 px-3.5 py-2 rounded-xl min-w-[11rem] h-10 ${groupBy !== 'none' ? 'is-active' : ''}`}
      >
        <div className="flex items-center justify-start w-4 h-4 flex-shrink-0">
          <CurrentIcon className="w-4 h-4" aria-hidden="true" />
        </div>

        <span className="text-sm font-medium whitespace-nowrap flex-1 text-left">{currentGroupBy?.label}</span>

        <ChevronDown
          className={`w-4 h-4 transition-transform duration-200 flex-shrink-0 ${isOpen ? 'rotate-180' : ''}`}
          aria-hidden="true"
        />
      </button>

      {isOpen && (
        <div id={panelId} className="filter-dropdown absolute top-full mt-1 left-0 w-52 rounded-xl z-[99999]">
          <div className="p-1.5" role="group" aria-label="Grouping options">
            {groupByOptions.map((option) => (
              <button
                key={option.value}
                type="button"
                aria-pressed={groupBy === option.value}
                onClick={() => {
                  onGroupByChange(option.value);
                  closeMenu(true);
                }}
                className={`w-full flex items-center gap-3 px-3 py-2.5 rounded-lg text-sm ${
                  groupBy === option.value ? 'filter-option-selected' : 'filter-option'
                }`}
              >
                <option.icon className="w-4 h-4" aria-hidden="true" />
                <span>{option.label}</span>
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
