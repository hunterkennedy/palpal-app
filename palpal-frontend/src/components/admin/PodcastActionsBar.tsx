'use client';

import React from 'react';
import { RefreshCw, Trash2 } from 'lucide-react';
import { useAdmin } from './AdminContext';
import { api } from './api';
import type { Podcast } from './types';
import { Button, fmtNumber } from './ui';

export default function PodcastActionsBar({
  selected,
  onDiscover,
  onDeleted,
}: {
  selected: Podcast;
  onDiscover: (options: { podcast_id?: string; auto_queue: boolean }) => void;
  onDeleted: () => void;
}) {
  const admin = useAdmin();

  return (
    <div className="ac-row" style={{ marginBottom: 12 }}>
      <Button
        size="sm"
        variant="secondary"
        icon={<RefreshCw size={12} />}
        loading={admin.isPending(`discover:${selected.id}`)}
        onClick={() => onDiscover({ podcast_id: selected.id, auto_queue: true })}
      >
        Discover + queue
      </Button>
      <Button
        size="sm"
        variant="ghost"
        icon={<RefreshCw size={12} />}
        loading={admin.isPending(`discover-review:${selected.id}`)}
        onClick={() => onDiscover({ podcast_id: selected.id, auto_queue: false })}
      >
        Discover only
      </Button>
      <Button
        size="sm"
        variant="danger"
        icon={<Trash2 size={12} />}
        className="ac-row-end"
        onClick={() =>
          admin.confirm({
            title: `Delete ${selected.display_name}?`,
            message: (
              <>
                This permanently deletes the podcast, all {fmtNumber(selected.source_count)} of its
                sources, and every episode under them ({fmtNumber(selected.total)} episodes). Search
                chunks and stored transcripts are removed too.
              </>
            ),
            confirmLabel: 'Delete podcast',
            tone: 'danger',
            requireText: selected.id,
            onConfirm: async () => {
              await admin.run(`podcast-delete:${selected.id}`, async () => {
                await api(`/admin/podcasts/${selected.id}`, { method: 'DELETE' });
                admin.toast('Podcast deleted');
                onDeleted();
                admin.refreshAll();
              });
            },
          })
        }
      >
        Delete podcast
      </Button>
    </div>
  );
}
