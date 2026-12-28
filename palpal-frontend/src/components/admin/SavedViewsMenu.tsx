'use client';

import React, { useState } from 'react';
import { Bookmark, Trash2 } from 'lucide-react';
import type { EpisodeFilters } from './types';
import type { SavedView } from './episodeViewUtils';
import { Button } from './ui';

export default function SavedViewsMenu({
  savedViews,
  onApply,
  onDelete,
  onSave,
}: {
  savedViews: SavedView[];
  onApply: (filters: Partial<EpisodeFilters>) => void;
  onDelete: (id: string) => void;
  onSave: (name: string) => void;
}) {
  const [viewsOpen, setViewsOpen] = useState(false);
  const [viewName, setViewName] = useState('');

  const saveCurrentView = () => {
    const name = viewName.trim();
    if (!name) return;
    onSave(name);
    setViewName('');
  };

  return (
    <div className="ac-menu-wrap">
      <Button
        size="sm"
        variant={viewsOpen ? 'secondary' : 'ghost'}
        icon={<Bookmark size={12} />}
        onClick={() => setViewsOpen((open) => !open)}
      >
        Views
      </Button>
      {viewsOpen ? (
        <div className="ac-menu-panel" style={{ right: 0, left: 'auto', width: 280 }}>
          <div className="ac-menu-heading">Saved views</div>
          {savedViews.length === 0 ? (
            <div className="ac-menu-empty">No saved views yet.</div>
          ) : (
            savedViews.map((view) => (
              <div className="ac-menu-row" key={view.id}>
                <button
                  type="button"
                  className="ac-menu-item"
                  onClick={() => {
                    onApply(view.filters);
                    setViewsOpen(false);
                  }}
                >
                  <span className="ac-truncate">{view.name}</span>
                  <span className="ac-tiny ac-subtle">
                    {view.filters.status ?? 'all'}
                    {view.filters.podcastId && view.filters.podcastId !== 'all' ? ' · filtered' : ''}
                  </span>
                </button>
                <button
                  type="button"
                  className="ac-icon-btn is-danger"
                  title="Delete view"
                  onClick={() => onDelete(view.id)}
                >
                  <Trash2 size={12} />
                </button>
              </div>
            ))
          )}
          <div className="ac-menu-divider" />
          <div className="ac-row" style={{ gap: 5 }}>
            <input
              className="ac-input is-small"
              placeholder="Name current view…"
              value={viewName}
              onChange={(e) => setViewName(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') saveCurrentView();
              }}
              style={{ flex: 1 }}
            />
            <Button
              size="sm"
              variant="primary"
              disabled={!viewName.trim()}
              onClick={saveCurrentView}
            >
              Save
            </Button>
          </div>
        </div>
      ) : null}
    </div>
  );
}
