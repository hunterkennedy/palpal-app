'use client';

import React from 'react';
import type { SourceForm } from './podcastViewUtils';

export default function PodcastSourceFields({
  form,
  onChange,
  nameLabel = 'Name',
  autoFocusName = false,
  needsRebind = false,
}: {
  form: SourceForm;
  onChange: (next: SourceForm) => void;
  nameLabel?: string;
  autoFocusName?: boolean;
  needsRebind?: boolean;
}) {
  return (
    <div className="ac-form-grid">
      <label className="ac-field">
        <span>{nameLabel}</span>
        <input
          className="ac-input"
          value={form.name}
          onChange={(e) => onChange({ ...form, name: e.target.value })}
          placeholder="Main channel"
          autoFocus={autoFocusName}
        />
      </label>
      <label className="ac-field">
        <span>Site</span>
        <select
          className="ac-select"
          value={form.site}
          onChange={(e) => onChange({ ...form, site: e.target.value })}
        >
          <option value="youtube">YouTube</option>
          <option value="patreon">Patreon</option>
          <option value="rss">RSS</option>
        </select>
      </label>
      <label className="ac-field is-wide">
        <span>URL</span>
        <input
          className="ac-input"
          value={form.url}
          onChange={(e) => onChange({ ...form, url: e.target.value })}
          placeholder="Channel/collection URL, or full RSS feed URL"
        />
      </label>
      {needsRebind ? (
        <div className="ac-tiny ac-subtle is-wide" style={{ gridColumn: '1 / -1' }}>
          Changing the URL or site runs a preview first. Existing episodes are
          matched by ID, then title/date; nothing is saved until you apply it.
        </div>
      ) : null}
      <label className="ac-field is-wide">
        <span>Exclude titles (comma-separated)</span>
        <input
          className="ac-input"
          value={form.exclude}
          onChange={(e) => onChange({ ...form, exclude: e.target.value })}
          placeholder="clip, short, bonus"
        />
      </label>
    </div>
  );
}
