'use client';

import React, { useEffect, useMemo, useState } from 'react';
import { Plus } from 'lucide-react';
import { useAdmin } from './AdminContext';
import { api } from './api';
import type { Podcast, Source } from './types';
import { EMPTY_SOURCE, toSlug, type SourceForm } from './podcastViewUtils';
import PodcastList from './PodcastList';
import PodcastDetailHeader from './PodcastDetailHeader';
import PodcastStatGrid from './PodcastStatGrid';
import PodcastActionsBar from './PodcastActionsBar';
import PodcastSources from './PodcastSources';
import NewPodcastModal, { type NewPodcastState } from './NewPodcastModal';
import { Button, EmptyState, fmtNumber } from './ui';

export default function PodcastsView({
  podcasts,
  selectedId,
  onSelect,
  loading,
  onOpenEpisodes,
  onOpenJob,
}: {
  podcasts: Podcast[] | null;
  selectedId: string | null;
  onSelect: (id: string | null) => void;
  loading: boolean;
  onOpenEpisodes: (podcastId: string, status: string) => void;
  onOpenJob: (jobId: string) => void;
}) {
  const admin = useAdmin();
  const [name, setName] = useState('');
  const [nameDirty, setNameDirty] = useState(false);
  const [priority, setPriority] = useState('0');
  const [priorityDirty, setPriorityDirty] = useState(false);
  const [editingSource, setEditingSource] = useState<SourceForm | null>(null);
  const [creating, setCreating] = useState(false);
  const [newPod, setNewPod] = useState<NewPodcastState>({ name: '', id: '', enabled: true });

  const selected = useMemo(
    () => podcasts?.find((p) => p.id === selectedId) ?? null,
    [podcasts, selectedId],
  );

  useEffect(() => {
    if (!selectedId && podcasts?.length) {
      onSelect(podcasts[0].id);
    }
  }, [selectedId, podcasts, onSelect]);

  const selectedIdValue = selected?.id;
  const selectedNameValue = selected?.display_name;
  const selectedPriorityValue = selected?.priority ?? 0;

  useEffect(() => {
    if (!selectedIdValue) return;
    setName(selectedNameValue ?? '');
    setNameDirty(false);
    setPriority(String(selectedPriorityValue));
    setPriorityDirty(false);
    setEditingSource(null);
  }, [selectedIdValue, selectedNameValue, selectedPriorityValue]);

  const index = podcasts?.findIndex((p) => p.id === selectedId) ?? -1;

  async function patchPodcast(patch: Record<string, unknown>, key: string) {
    if (!selected) return;
    await admin.run(key, async () => {
      await api(`/admin/podcasts/${selected.id}`, {
        method: 'PUT',
        body: JSON.stringify({
          display_name: selected.display_name,
          enabled: selected.enabled,
          display_order: selected.display_order,
          priority: selected.priority ?? 0,
          ...patch,
        }),
      });
      admin.toast('Podcast saved');
      admin.refreshAll();
    });
  }

  async function move(delta: number) {
    if (!podcasts || !selected || index < 0) return;
    const next = [...podcasts];
    const target = index + delta;
    if (target < 0 || target >= next.length) return;
    [next[index], next[target]] = [next[target], next[index]];
    await admin.run('podcast-order', async () => {
      await api('/admin/podcasts/order', {
        method: 'PUT',
        body: JSON.stringify({ ids: next.map((p) => p.id) }),
      });
      admin.toast('Order saved');
      admin.refreshAll();
    });
  }

  function startEditSource(source: Source) {
    setEditingSource({
      id: source.id,
      name: source.name,
      site: source.site,
      url: source.url,
      exclude: (source.filters?.title_exclude ?? []).join(', '),
      enabled: source.enabled,
    });
  }

  async function saveSource() {
    if (!selected || !editingSource) return;
    const form = editingSource;
    if (!form.name.trim() || !form.url.trim()) {
      admin.toast('Source name and URL are required', 'error');
      return;
    }
    const filters: Record<string, unknown> = {};
    const exclude = form.exclude
      .split(',')
      .map((s) => s.trim())
      .filter(Boolean);
    if (exclude.length) filters.title_exclude = exclude;

    const body = {
      name: form.name.trim(),
      site: form.site,
      url: form.url.trim(),
      enabled: form.enabled,
      filters,
    };

    // Changing the adapter/URL can change episode IDs. Preview the match
    // against existing episodes first; the apply button lives in the job
    // drawer because the scrape runs asynchronously on blurb.
    if (form.id) {
      const original = selected.sources.find((source) => source.id === form.id);
      const urlChanged = original != null && original.url !== body.url;
      const siteChanged = original != null && original.site !== body.site;
      if (original && (urlChanged || siteChanged)) {
        await admin.run(`source-preview:${form.id}`, async () => {
          const result = await api<{ job_id: string }>(`/admin/sources/${form.id}/preview-url`, {
            method: 'POST',
            body: JSON.stringify(body),
          });
          admin.toast('Rebind preview queued', 'ok', {
            detail: 'Review the match counts in the job drawer, then apply it there.',
          });
          setEditingSource(null);
          onOpenJob(result.job_id);
        });
        return;
      }
    }

    await admin.run(`source-save:${form.id ?? 'new'}`, async () => {
      if (form.id) {
        await api(`/admin/sources/${form.id}`, { method: 'PUT', body: JSON.stringify(body) });
      } else {
        await api(`/admin/podcasts/${selected.id}/sources`, {
          method: 'POST',
          body: JSON.stringify(body),
        });
      }
      admin.toast(form.id ? 'Source updated' : 'Source added');
      setEditingSource(null);
      admin.refreshAll();
    });
  }

  async function toggleSource(source: Source, enabled: boolean) {
    await admin.run(`source-toggle:${source.id}`, async () => {
      await api(`/admin/sources/${source.id}`, {
        method: 'PUT',
        body: JSON.stringify({
          name: source.name,
          site: source.site,
          url: source.url,
          enabled,
          filters: source.filters ?? {},
        }),
      });
      admin.toast(enabled ? 'Source enabled' : 'Source disabled');
      admin.refreshAll();
    });
  }

  async function testSource(source: Source) {
    await admin.run(`test-source:${source.id}`, async () => {
      const result = await api<{ job_id: string }>(`/admin/sources/${source.id}/test`, {
        method: 'POST',
      });
      admin.toast('Dry-run discovery queued', 'ok', {
        detail: `Job ${result.job_id.slice(0, 8)} — no changes will be applied`,
      });
      onOpenJob(result.job_id);
      admin.refreshAll();
    });
  }

  function deleteSource(source: Source) {
    admin.confirm({
      title: `Delete source "${source.name}"?`,
      message: `This deletes the source and all ${fmtNumber(source.episode_count)} episodes discovered from it.`,
      confirmLabel: 'Delete source',
      tone: 'danger',
      onConfirm: async () => {
        await admin.run(`source-delete:${source.id}`, async () => {
          await api(`/admin/sources/${source.id}`, { method: 'DELETE' });
          admin.toast('Source deleted');
          if (editingSource?.id === source.id) setEditingSource(null);
          admin.refreshAll();
        });
      },
    });
  }

  async function createPodcast() {
    const nameValue = newPod.name.trim();
    if (!nameValue) {
      admin.toast('Podcast name is required', 'error');
      return;
    }
    const id = (newPod.id || toSlug(nameValue)).trim();
    await admin.run('podcast-create', async () => {
      await api('/admin/podcasts', {
        method: 'POST',
        body: JSON.stringify({
          id,
          display_name: nameValue,
          enabled: newPod.enabled,
          display_order: podcasts?.length ?? 0,
        }),
      });
      admin.toast('Podcast created');
      setCreating(false);
      setNewPod({ name: '', id: '', enabled: true });
      admin.refreshAll();
      onSelect(id);
    });
  }

  return (
    <div className="ac-split">
      <PodcastList
        podcasts={podcasts}
        selectedId={selectedId}
        loading={loading}
        onSelect={onSelect}
        onNew={() => setCreating(true)}
      />

      <section className="ac-card">
        {!selected ? (
          <EmptyState
            title="Select a podcast"
            detail="Edit metadata, manage sources, or reorder podcasts from here."
            action={
              <Button variant="secondary" size="sm" icon={<Plus size={12} />} onClick={() => setCreating(true)}>
                New podcast
              </Button>
            }
          />
        ) : (
          <>
            <PodcastDetailHeader
              selected={selected}
              name={name}
              setName={setName}
              nameDirty={nameDirty}
              setNameDirty={setNameDirty}
              priority={priority}
              setPriority={setPriority}
              priorityDirty={priorityDirty}
              setPriorityDirty={setPriorityDirty}
              index={index}
              podcastsCount={podcasts?.length ?? 0}
              onPatch={patchPodcast}
              onMove={move}
            />

            <PodcastStatGrid selected={selected} onOpenEpisodes={onOpenEpisodes} />

            <PodcastActionsBar
              selected={selected}
              onDiscover={(options) => {
                void admin.discover(options);
              }}
              onDeleted={() => onSelect(null)}
            />

            <PodcastSources
              selected={selected}
              editingSource={editingSource}
              setEditingSource={setEditingSource}
              onAddSource={() => setEditingSource({ ...EMPTY_SOURCE })}
              onSaveSource={saveSource}
              onStartEditSource={startEditSource}
              onToggleSource={toggleSource}
              onTestSource={testSource}
              onDeleteSource={deleteSource}
            />
          </>
        )}
      </section>

      <NewPodcastModal
        open={creating}
        onClose={() => setCreating(false)}
        newPod={newPod}
        setNewPod={setNewPod}
        pending={admin.isPending('podcast-create')}
        onCreate={createPodcast}
      />
    </div>
  );
}
