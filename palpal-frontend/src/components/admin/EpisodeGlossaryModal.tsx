'use client';

import React from 'react';
import { Badge, Modal } from './ui';

export default function EpisodeGlossaryModal({
  open,
  onClose,
}: {
  open: boolean;
  onClose: () => void;
}) {
  return (
    <Modal
      open={open}
      onClose={onClose}
      title="Episode status guide"
      subtitle="How the pipeline moves an episode from discovery to search."
      width={560}
    >
      <div className="ac-glossary">
        {[
          ['discovered', 'The source listed the episode; it has not been downloaded yet.'],
          ['downloading', 'Blurb has claimed a process job and is downloading or transcribing.'],
          ['processed', 'Transcript chunks are stored and searchable.'],
          ['failed', 'The last process attempt failed. Check the job history for the error.'],
          ['orphaned', 'The episode disappeared from the source on a later discovery run.'],
          ['blacklisted', 'Kept in the database to prevent re-discovery, but skipped by the pipeline.'],
          ['attention', 'Inbox grouping for failed + orphaned episodes, not a stored status.'],
        ].map(([status, description]) => (
          <div className="ac-glossary-row" key={status}>
            <Badge>{status}</Badge>
            <span>{description}</span>
          </div>
        ))}
      </div>
    </Modal>
  );
}
