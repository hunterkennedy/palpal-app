'use client';

import React from 'react';
import { ArrowDown, ArrowUp, ExternalLink, X } from 'lucide-react';
import { useAdmin } from './AdminContext';
import type { Podcast } from './types';
import { Button, Toggle, fmtNumber } from './ui';

export default function PodcastDetailHeader({
  selected,
  name,
  setName,
  nameDirty,
  setNameDirty,
  priority,
  setPriority,
  priorityDirty,
  setPriorityDirty,
  index,
  podcastsCount,
  onPatch,
  onMove,
}: {
  selected: Podcast;
  name: string;
  setName: (value: string) => void;
  nameDirty: boolean;
  setNameDirty: (dirty: boolean) => void;
  priority: string;
  setPriority: (value: string) => void;
  priorityDirty: boolean;
  setPriorityDirty: (dirty: boolean) => void;
  index: number;
  podcastsCount: number;
  onPatch: (patch: Record<string, unknown>, key: string) => Promise<void>;
  onMove: (delta: number) => Promise<void> | void;
}) {
  const admin = useAdmin();
  const hasNext = index >= 0 && index < podcastsCount - 1;

  return (
    <div className="ac-card-header" style={{ marginBottom: 12 }}>
      <div style={{ minWidth: 0 }}>
        <div className="ac-row" style={{ gap: 8 }}>
          <input
            className="ac-input"
            value={name}
            style={{ fontSize: 14, fontWeight: 600, minWidth: 220 }}
            onChange={(e) => {
              setName(e.target.value);
              setNameDirty(e.target.value !== selected.display_name);
            }}
          />
          {nameDirty ? (
            <Button
              size="sm"
              variant="primary"
              loading={admin.isPending(`podcast-save:${selected.id}`)}
              onClick={async () => {
                await onPatch({ display_name: name.trim() || selected.display_name }, `podcast-save:${selected.id}`);
                setNameDirty(false);
              }}
            >
              Save
            </Button>
          ) : null}
          {nameDirty ? (
            <button
              className="ac-icon-btn"
              title="Discard"
              onClick={() => {
                setName(selected.display_name);
                setNameDirty(false);
              }}
            >
              <X size={13} />
            </button>
          ) : null}
        </div>
        <div className="ac-tiny ac-subtle" style={{ marginTop: 4 }}>
          slug <span className="ac-mono">{selected.id}</span> · {fmtNumber(selected.source_count)} source(s)
        </div>
      </div>
      <div className="ac-card-actions">
        <a
          className="ac-btn ac-btn-secondary ac-btn-sm"
          href={`/?podcasts=${encodeURIComponent(selected.id)}`}
          target="_blank"
          rel="noreferrer"
          title="Open this podcast in the public app"
        >
          <ExternalLink size={12} /> Public
        </a>
        <label className="ac-priority-control" title="Higher priority podcasts are dispatched first">
          <span>queue priority</span>
          <input
            className="ac-input is-small"
            type="number"
            min={0}
            step={1}
            value={priority}
            onChange={(e) => {
              setPriority(e.target.value);
              setPriorityDirty((parseInt(e.target.value, 10) || 0) !== (selected.priority ?? 0));
            }}
            style={{ width: 62 }}
          />
          {priorityDirty ? (
            <Button
              size="sm"
              variant="primary"
              loading={admin.isPending(`podcast-priority:${selected.id}`)}
              onClick={async () => {
                await onPatch(
                  { priority: Math.max(0, parseInt(priority, 10) || 0) },
                  `podcast-priority:${selected.id}`,
                );
                setPriorityDirty(false);
              }}
            >
              Save
            </Button>
          ) : null}
        </label>
        <Toggle
          checked={selected.enabled}
          label="Enabled"
          disabled={admin.isPending(`podcast-toggle:${selected.id}`)}
          onChange={(enabled) => onPatch({ enabled }, `podcast-toggle:${selected.id}`)}
        />
        <Button
          size="sm"
          variant="secondary"
          icon={<ArrowUp size={12} />}
          disabled={index <= 0}
          loading={admin.isPending('podcast-order')}
          onClick={() => onMove(-1)}
          title="Move up"
        />
        <Button
          size="sm"
          variant="secondary"
          icon={<ArrowDown size={12} />}
          disabled={!hasNext}
          loading={admin.isPending('podcast-order')}
          onClick={() => onMove(1)}
          title="Move down"
        />
      </div>
    </div>
  );
}
