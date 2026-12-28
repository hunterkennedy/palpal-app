'use client';

import React, { useMemo, useState } from 'react';
import { ChevronRight, Plus, Search } from 'lucide-react';
import type { Podcast } from './types';
import { Badge, Button, EmptyState, Spinner, fmtNumber } from './ui';

export default function PodcastList({
  podcasts,
  selectedId,
  loading,
  onSelect,
  onNew,
}: {
  podcasts: Podcast[] | null;
  selectedId: string | null;
  loading: boolean;
  onSelect: (id: string | null) => void;
  onNew: () => void;
}) {
  const [search, setSearch] = useState('');

  const filtered = useMemo(() => {
    if (!podcasts) return [];
    const q = search.trim().toLowerCase();
    if (!q) return podcasts;
    return podcasts.filter(
      (p) => p.display_name.toLowerCase().includes(q) || p.id.toLowerCase().includes(q),
    );
  }, [podcasts, search]);

  return (
    <section className="ac-card" style={{ padding: 12 }}>
      <div className="ac-row-between" style={{ marginBottom: 10 }}>
        <h2 style={{ fontSize: 12, textTransform: 'uppercase', letterSpacing: '0.09em', color: 'var(--ac-muted)', margin: 0 }}>
          Podcasts
        </h2>
        <Button size="sm" variant="secondary" icon={<Plus size={12} />} onClick={onNew}>
          New
        </Button>
      </div>

      <div className="ac-search" style={{ maxWidth: 'none', marginBottom: 9 }}>
        <Search size={14} />
        <input
          className="ac-input"
          placeholder="Find a podcast…"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
      </div>

      {loading && !podcasts ? (
        <div style={{ padding: 24, textAlign: 'center' }}>
          <Spinner size={16} />
        </div>
      ) : filtered.length === 0 ? (
        <EmptyState title="No podcasts" detail="Create one to start adding sources." />
      ) : (
        <div className="ac-pod-list">
          {filtered.map((pod) => {
            const problems = (pod.failed ?? 0) + (pod.orphaned ?? 0);
            return (
              <button
                key={pod.id}
                className={`ac-pod-item ${pod.id === selectedId ? 'is-active' : ''} ${!pod.enabled ? 'is-disabled' : ''}`}
                onClick={() => onSelect(pod.id)}
              >
                <span className={`ac-dot ${pod.enabled ? 'online' : ''}`} />
                <span className="ac-truncate">{pod.display_name}</span>
                {pod.priority ? <Badge tone="orange" title="Queue priority">P{pod.priority}</Badge> : null}
                {problems > 0 ? <Badge tone="red">{problems}</Badge> : null}
                <span className="ac-pod-meta">{fmtNumber(pod.total)}</span>
                <ChevronRight size={12} className="ac-subtle" />
              </button>
            );
          })}
        </div>
      )}
    </section>
  );
}
