'use client';

import React from 'react';
import { toSlug } from './podcastViewUtils';
import { Button, Modal, Toggle } from './ui';

export interface NewPodcastState {
  name: string;
  id: string;
  enabled: boolean;
}

export default function NewPodcastModal({
  open,
  onClose,
  newPod,
  setNewPod,
  pending,
  onCreate,
}: {
  open: boolean;
  onClose: () => void;
  newPod: NewPodcastState;
  setNewPod: React.Dispatch<React.SetStateAction<NewPodcastState>>;
  pending: boolean;
  onCreate: () => void | Promise<void>;
}) {
  return (
    <Modal
      open={open}
      onClose={onClose}
      title="New podcast"
      subtitle="A slug is generated from the name; it is used in URLs and cannot be changed later."
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" loading={pending} onClick={onCreate}>
            Create podcast
          </Button>
        </>
      }
    >
      <div className="ac-form-grid">
        <label className="ac-field is-wide">
          <span>Display name</span>
          <input
            className="ac-input"
            value={newPod.name}
            autoFocus
            onChange={(e) => {
              const nameValue = e.target.value;
              setNewPod((prev) => ({
                ...prev,
                name: nameValue,
                id: prev.id && prev.id !== toSlug(prev.name) ? prev.id : toSlug(nameValue),
              }));
            }}
            placeholder="My Podcast"
          />
        </label>
        <label className="ac-field is-wide">
          <span>Slug</span>
          <input
            className="ac-input ac-mono"
            value={newPod.id}
            onChange={(e) => setNewPod({ ...newPod, id: toSlug(e.target.value) })}
            placeholder="my-podcast"
          />
        </label>
        <div className="ac-row">
          <Toggle checked={newPod.enabled} onChange={(enabled) => setNewPod({ ...newPod, enabled })} />
          <span className="ac-small ac-muted">Enabled</span>
        </div>
      </div>
    </Modal>
  );
}
