'use client';

import React from 'react';
import { Ban, Play, RefreshCw, RotateCcw, Trash2, X } from 'lucide-react';
import { Button, fmtNumber } from './ui';

export default function BulkActionBar({
  selectedCount,
  total,
  allMatching,
  onSelectAllMatching,
  onClear,
  onBulk,
}: {
  selectedCount: number;
  total: number;
  allMatching: boolean;
  onSelectAllMatching: () => void;
  onClear: () => void;
  onBulk: (action: string) => void;
}) {
  const effectiveSelected = allMatching ? total : selectedCount;
  if (effectiveSelected <= 0) return null;

  return (
    <div
      className="ac-row"
      style={{
        padding: '8px 10px',
        border: '1px solid var(--ac-accent-border)',
        background: 'var(--ac-accent-soft)',
        borderRadius: 8,
        marginBottom: 10,
      }}
    >
      <strong style={{ color: '#ffc078', fontSize: 12 }}>
        {allMatching ? `All ${fmtNumber(total)} matching` : `${fmtNumber(selectedCount)} selected`}
      </strong>

      {!allMatching && total > selectedCount ? (
        <Button size="sm" variant="ghost" onClick={onSelectAllMatching}>
          Select all {fmtNumber(total)} matching
        </Button>
      ) : null}

      <span className="ac-sep" />

      <Button size="sm" variant="warning" icon={<RotateCcw size={12} />} onClick={() => onBulk('retry')}>
        Retry
      </Button>
      <Button size="sm" variant="secondary" icon={<Play size={12} />} onClick={() => onBulk('process')}>
        Process
      </Button>
      <Button size="sm" variant="secondary" icon={<RefreshCw size={12} />} onClick={() => onBulk('retranscribe')}>
        Re-transcribe
      </Button>
      <Button size="sm" variant="secondary" icon={<Ban size={12} />} onClick={() => onBulk('blacklist')}>
        Blacklist
      </Button>
      <Button size="sm" variant="ghost" icon={<X size={12} />} onClick={() => onBulk('unblacklist')}>
        Unblacklist
      </Button>
      <Button size="sm" variant="danger" icon={<Trash2 size={12} />} onClick={() => onBulk('delete')}>
        Delete
      </Button>

      <button
        className="ac-icon-btn"
        style={{ marginLeft: 'auto' }}
        title="Clear selection"
        onClick={onClear}
      >
        <X size={14} />
      </button>
    </div>
  );
}
