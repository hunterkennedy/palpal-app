'use client';

import React from 'react';
import { Edit3, FlaskConical, Plus, RefreshCw, Trash2 } from 'lucide-react';
import { useAdmin } from './AdminContext';
import type { Podcast, Source } from './types';
import type { SourceForm } from './podcastViewUtils';
import PodcastSourceFields from './PodcastSourceFields';
import { Badge, Button, Toggle, fmtDateTime, fmtNumber, fmtRelative } from './ui';

export default function PodcastSources({
  selected,
  editingSource,
  setEditingSource,
  onAddSource,
  onSaveSource,
  onStartEditSource,
  onToggleSource,
  onTestSource,
  onDeleteSource,
}: {
  selected: Podcast;
  editingSource: SourceForm | null;
  setEditingSource: (form: SourceForm | null) => void;
  onAddSource: () => void;
  onSaveSource: () => void | Promise<void>;
  onStartEditSource: (source: Source) => void;
  onToggleSource: (source: Source, enabled: boolean) => void | Promise<void>;
  onTestSource: (source: Source) => void | Promise<void>;
  onDeleteSource: (source: Source) => void;
}) {
  const admin = useAdmin();

  return (
    <>
      <div className="ac-row-between" style={{ marginBottom: 8 }}>
        <div className="ac-row" style={{ gap: 8 }}>
          <h2 style={{ fontSize: 12, textTransform: 'uppercase', letterSpacing: '0.09em', color: 'var(--ac-muted)', margin: 0 }}>
            Sources
          </h2>
          <Badge tone="gray">{selected.sources.length}</Badge>
        </div>
        <Button
          size="sm"
          variant="secondary"
          icon={<Plus size={12} />}
          onClick={onAddSource}
        >
          Add source
        </Button>
      </div>

      {selected.sources.length === 0 ? (
        <div className="ac-callout">
          No sources yet. Add a YouTube channel/playlist, Patreon collection, or RSS feed.
        </div>
      ) : (
        <div>
          {selected.sources.map((source) => {
            const editing = editingSource?.id === source.id;
            const needsRebind = Boolean(
              editing
              && editingSource
              && (source.url !== editingSource.url.trim() || source.site !== editingSource.site),
            );
            const problems = source.problems ?? 0;
            return (
              <div className="ac-source" key={source.id}>
                <div className="ac-source-head">
                  <Badge tone={source.site === 'youtube' ? 'red' : source.site === 'patreon' ? 'orange' : 'purple'}>
                    {source.site}
                  </Badge>
                  <span className="ac-source-name">{source.name}</span>
                  {!source.enabled ? <Badge tone="gray">disabled</Badge> : null}
                  {source.last_discover_status === 'failed' ? (
                    <Badge tone="red" title={source.last_discover_error ?? ''}>
                      discovery failed
                    </Badge>
                  ) : null}
                  {source.last_discover_status === 'pending' || source.last_discover_status === 'claimed' ? (
                    <Badge tone="blue">discovering</Badge>
                  ) : null}
                  {problems > 0 ? <Badge tone="red">{problems} problems</Badge> : null}
                  <div className="ac-row-end ac-row" style={{ gap: 4 }}>
                    <Button
                      size="sm"
                      variant="ghost"
                      icon={<FlaskConical size={11} />}
                      loading={admin.isPending(`test-source:${source.id}`)}
                      onClick={() => onTestSource(source)}
                      title="Scrape this source without applying any changes"
                    >
                      test
                    </Button>
                    <Button
                      size="sm"
                      variant="ghost"
                      icon={<RefreshCw size={11} />}
                      loading={admin.isPending(`discover:source:${source.id}`)}
                      onClick={() =>
                        admin.discover({ source_id: source.id, auto_queue: true })
                      }
                    >
                      discover
                    </Button>
                    <button className="ac-icon-btn" title="Edit source" onClick={() => onStartEditSource(source)}>
                      <Edit3 size={13} />
                    </button>
                    <button
                      className="ac-icon-btn is-danger"
                      title="Delete source"
                      onClick={() => onDeleteSource(source)}
                    >
                      <Trash2 size={13} />
                    </button>
                  </div>
                </div>

                <div className="ac-source-url" title={source.url}>
                  {source.url}
                </div>
                {source.last_discover_status === 'failed' && source.last_discover_error ? (
                  <div className="ac-row-sub is-error" style={{ maxWidth: '100%', marginTop: 3 }}>
                    {source.last_discover_error}
                  </div>
                ) : null}
                <div className="ac-source-stats">
                  <span>{fmtNumber(source.episode_count)} episodes</span>
                  <span>{fmtNumber(source.processed)} processed</span>
                  <span>
                    last discovery{' '}
                    {source.last_discover_at ? (
                      <span title={fmtDateTime(source.last_discover_at)}>
                        {fmtRelative(source.last_discover_at)} · {source.last_discover_status || 'unknown'}
                      </span>
                    ) : (
                      'never'
                    )}
                  </span>
                  <span className="ac-row-end">
                    enabled
                    <Toggle
                      checked={source.enabled}
                      disabled={admin.isPending(`source-toggle:${source.id}`)}
                      onChange={(enabled) => onToggleSource(source, enabled)}
                    />
                  </span>
                </div>

                {editing && editingSource ? (
                  <div className="ac-source-edit">
                    <PodcastSourceFields
                      form={editingSource}
                      onChange={setEditingSource}
                      needsRebind={needsRebind}
                    />
                    <div className="ac-row">
                      <span className="ac-tiny ac-muted">Enabled</span>
                      <Toggle
                        checked={editingSource.enabled}
                        onChange={(enabled) => setEditingSource({ ...editingSource, enabled })}
                      />
                      <div className="ac-row-end ac-row">
                        <Button size="sm" variant="ghost" onClick={() => setEditingSource(null)}>
                          Cancel
                        </Button>
                        <Button
                          size="sm"
                          variant="primary"
                          loading={
                            admin.isPending(`source-save:${editingSource.id ?? 'new'}`)
                            || admin.isPending(`source-preview:${editingSource.id ?? 'new'}`)
                          }
                          onClick={onSaveSource}
                        >
                          {editingSource.id
                            ? (needsRebind ? 'Preview rebind' : 'Save source')
                            : 'Add source'}
                        </Button>
                      </div>
                    </div>
                  </div>
                ) : null}
              </div>
            );
          })}
        </div>
      )}

      {editingSource && editingSource.id === null ? (
        <div className="ac-source" style={{ marginTop: 8 }}>
          <div className="ac-source-edit" style={{ borderTop: 'none', paddingTop: 0, marginTop: 0 }}>
            <PodcastSourceFields
              form={editingSource}
              onChange={setEditingSource}
              nameLabel="Source name"
              autoFocusName
            />
            <div className="ac-row">
              <span className="ac-tiny ac-muted">Enabled</span>
              <Toggle
                checked={editingSource.enabled}
                onChange={(enabled) => setEditingSource({ ...editingSource, enabled })}
              />
              <div className="ac-row-end ac-row">
                <Button size="sm" variant="ghost" onClick={() => setEditingSource(null)}>
                  Cancel
                </Button>
                <Button
                  size="sm"
                  variant="primary"
                  loading={admin.isPending('source-save:new')}
                  onClick={onSaveSource}
                >
                  Add source
                </Button>
              </div>
            </div>
          </div>
        </div>
      ) : null}
    </>
  );
}
