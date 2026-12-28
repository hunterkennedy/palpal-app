'use client';

import React, { useState } from 'react';
import { SlidersHorizontal } from 'lucide-react';
import type { EpisodeDensity } from './useEpisodeViewPrefs';
import { Button } from './ui';

const COLUMN_OPTIONS: Array<[string, string]> = [
  ['podcast', 'Podcast'],
  ['status', 'Status'],
  ['published', 'Published'],
  ['length', 'Length'],
];

export default function DisplayMenu({
  density,
  visibleColumns,
  onChange,
}: {
  density: EpisodeDensity;
  visibleColumns: Set<string>;
  onChange: (density: EpisodeDensity, columns: Set<string>) => void;
}) {
  const [displayOpen, setDisplayOpen] = useState(false);

  return (
    <div className="ac-menu-wrap">
      <Button
        size="sm"
        variant={displayOpen ? 'secondary' : 'ghost'}
        icon={<SlidersHorizontal size={12} />}
        onClick={() => setDisplayOpen((open) => !open)}
      >
        Display
      </Button>
      {displayOpen ? (
        <div className="ac-menu-panel" style={{ right: 0, left: 'auto', width: 230 }}>
          <div className="ac-menu-heading">Density</div>
          <div className="ac-row" style={{ padding: '0 5px 6px' }}>
            <Button
              size="sm"
              variant={density === 'comfortable' ? 'primary' : 'ghost'}
              onClick={() => onChange('comfortable', visibleColumns)}
            >
              Comfortable
            </Button>
            <Button
              size="sm"
              variant={density === 'compact' ? 'primary' : 'ghost'}
              onClick={() => onChange('compact', visibleColumns)}
            >
              Compact
            </Button>
          </div>
          <div className="ac-menu-divider" />
          <div className="ac-menu-heading">Columns</div>
          {COLUMN_OPTIONS.map(([key, label]) => (
            <label className="ac-menu-check" key={key}>
              <input
                type="checkbox"
                className="ac-check"
                checked={visibleColumns.has(key)}
                onChange={(e) => {
                  const next = new Set(visibleColumns);
                  if (e.target.checked) next.add(key);
                  else next.delete(key);
                  onChange(density, next);
                }}
              />
              {label}
            </label>
          ))}
        </div>
      ) : null}
    </div>
  );
}
