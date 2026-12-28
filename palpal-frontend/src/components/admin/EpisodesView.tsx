'use client';

import React, { useCallback, useEffect, useMemo, useRef, useState, useTransition } from 'react';
import { ChevronLeft, ChevronRight } from 'lucide-react';
import { useAdmin } from './AdminContext';
import type { Episode, EpisodeFilters, EpisodePage, Podcast } from './types';
import type { SavedView } from './episodeViewUtils';
import { useEpisodeViewPrefs } from './useEpisodeViewPrefs';
import EpisodesToolbar from './EpisodesToolbar';
import BulkActionBar from './BulkActionBar';
import EpisodesTable from './EpisodesTable';
import EpisodeGlossaryModal from './EpisodeGlossaryModal';
import { Button, fmtNumber } from './ui';

export default function EpisodesView({
  data,
  filters,
  podcasts,
  loading,
  selected,
  onPatchFilters,
  onToggleSelect,
  onClearSelection,
  onOpenEpisode,
}: {
  data: EpisodePage | null;
  filters: EpisodeFilters;
  podcasts: Podcast[];
  loading: boolean;
  selected: Set<string>;
  onPatchFilters: (patch: Partial<EpisodeFilters>) => void;
  onToggleSelect: (id: string, checked: boolean) => void;
  onClearSelection: () => void;
  onOpenEpisode: (episode: Episode) => void;
}) {
  const admin = useAdmin();
  const [qInput, setQInput] = useState(filters.q);
  const [allMatching, setAllMatching] = useState(false);
  const [activeRow, setActiveRow] = useState(0);
  const searchRef = useRef<HTMLInputElement | null>(null);
  const [glossaryOpen, setGlossaryOpen] = useState(false);
  const [, startFilterTransition] = useTransition();
  const { savedViews, density, visibleColumns, updateDisplay, persistViews } =
    useEpisodeViewPrefs();

  const patchFilters = useCallback(
    (patch: Partial<EpisodeFilters>) => {
      startFilterTransition(() => onPatchFilters(patch));
    },
    [onPatchFilters, startFilterTransition],
  );

  const saveCurrentView = useCallback(
    (name: string) => {
      const view: SavedView = {
        id: `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
        name,
        filters: {
          status: filters.status,
          q: filters.q,
          podcastId: filters.podcastId,
          site: filters.site,
          sort: filters.sort,
        },
      };
      persistViews([...savedViews.filter((v) => v.name !== name), view]);
    },
    [filters, savedViews, persistViews],
  );

  useEffect(() => {
    setQInput(filters.q);
  }, [filters.q]);

  useEffect(() => {
    setAllMatching(false);
    onClearSelection();
    // Filters intentionally reset cross-page selection.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filters.status, filters.podcastId, filters.site, filters.q]);

  useEffect(() => {
    if (qInput === filters.q) return;
    const timer = window.setTimeout(() => patchFilters({ q: qInput, page: 1 }), 280);
    return () => window.clearTimeout(timer);
  }, [qInput, filters.q, patchFilters]);

  const episodes = useMemo(() => data?.episodes ?? [], [data?.episodes]);
  const total = data?.total ?? 0;
  const counts = data?.counts ?? {};
  const page = filters.page;
  const pageSize = filters.pageSize;
  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  const from = total === 0 ? 0 : (page - 1) * pageSize + 1;
  const to = Math.min(page * pageSize, total);

  const effectiveSelected = allMatching ? total : selected.size;

  const runBulk = (action: string) => {
    const ids = allMatching ? [] : [...selected];
    const filter = allMatching ? filters : undefined;
    const execute = async () => {
      await admin.bulkEpisodeAction(action, ids, { allMatching, filter });
      setAllMatching(false);
      onClearSelection();
    };

    if (action === 'delete') {
      admin.confirm({
        title: `Delete ${fmtNumber(effectiveSelected)} episode${effectiveSelected === 1 ? '' : 's'}?`,
        message: (
          <>
            This deletes the episode row, search chunks, and the stored transcript in B2. It cannot
            be undone.
            {allMatching ? (
              <>
                {' '}
                The server will resolve the current filters and delete <strong>{fmtNumber(total)}</strong>{' '}
                matching episodes.
              </>
            ) : null}
          </>
        ),
        confirmLabel: 'Delete permanently',
        tone: 'danger',
        requireText: 'DELETE',
        onConfirm: execute,
      });
    } else if (action === 'blacklist') {
      admin.confirm({
        title: `Blacklist ${fmtNumber(effectiveSelected)} episode${effectiveSelected === 1 ? '' : 's'}?`,
        message: 'Blacklisted episodes stay in the database to prevent re-discovery, but are skipped by the pipeline.',
        confirmLabel: 'Blacklist',
        tone: 'danger',
        onConfirm: execute,
      });
    } else {
      void execute();
    }
  };

  useEffect(() => {
    setActiveRow(0);
  }, [filters.page, filters.status, filters.podcastId, filters.site, filters.q]);

  useEffect(() => {
    const handler = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      if (
        target &&
        (target.tagName === 'INPUT' ||
          target.tagName === 'TEXTAREA' ||
          target.tagName === 'SELECT' ||
          target.tagName === 'BUTTON' ||
          target.tagName === 'A' ||
          target.isContentEditable)
      ) {
        return;
      }
      if (document.querySelector('.ac-drawer, .ac-modal-overlay, .ac-command-overlay')) return;

      if (event.key === '/') {
        event.preventDefault();
        searchRef.current?.focus();
        return;
      }
      if (!episodes.length) return;
      if (event.key === 'j' || event.key === 'ArrowDown') {
        event.preventDefault();
        setActiveRow((prev) => Math.min(episodes.length - 1, prev + 1));
      } else if (event.key === 'k' || event.key === 'ArrowUp') {
        event.preventDefault();
        setActiveRow((prev) => Math.max(0, prev - 1));
      } else if (event.key === 'x' || event.key === ' ') {
        event.preventDefault();
        const episode = episodes[activeRow];
        if (!episode) return;
        if (allMatching) {
          setAllMatching(false);
          onClearSelection();
          onToggleSelect(episode.id, true);
        } else {
          onToggleSelect(episode.id, !selected.has(episode.id));
        }
      } else if (event.key === 'Enter') {
        event.preventDefault();
        const episode = episodes[activeRow];
        if (episode) onOpenEpisode(episode);
      }
    };
    window.addEventListener('keydown', handler);
    return () => window.removeEventListener('keydown', handler);
  }, [
    episodes,
    activeRow,
    allMatching,
    selected,
    onClearSelection,
    onToggleSelect,
    onOpenEpisode,
  ]);

  useEffect(() => {
    const row = document.querySelector(`#ep-tbody tr[data-row-index="${activeRow}"]`);
    row?.scrollIntoView({ block: 'nearest' });
  }, [activeRow, episodes.length]);

  return (
    <div className="ac-stack">
      <div className="ac-card" style={{ paddingBottom: 12 }}>
        <EpisodesToolbar
          filters={filters}
          podcasts={podcasts}
          counts={counts}
          loading={loading}
          from={from}
          to={to}
          total={total}
          searchRef={searchRef}
          qInput={qInput}
          onQInputChange={setQInput}
          onPatchFilters={patchFilters}
          savedViews={savedViews}
          density={density}
          visibleColumns={visibleColumns}
          onUpdateDisplay={updateDisplay}
          onDeleteView={(id) => persistViews(savedViews.filter((v) => v.id !== id))}
          onSaveView={saveCurrentView}
          onOpenGlossary={() => setGlossaryOpen(true)}
        />

        <BulkActionBar
          selectedCount={selected.size}
          total={total}
          allMatching={allMatching}
          onSelectAllMatching={() => {
            onClearSelection();
            setAllMatching(true);
          }}
          onClear={() => {
            setAllMatching(false);
            onClearSelection();
          }}
          onBulk={runBulk}
        />

        <EpisodesTable
          episodes={episodes}
          loading={loading}
          selected={selected}
          allMatching={allMatching}
          activeRow={activeRow}
          visibleColumns={visibleColumns}
          density={density}
          onOpenEpisode={onOpenEpisode}
          onPatchFilters={patchFilters}
          onToggleSelect={onToggleSelect}
          onClearSelection={onClearSelection}
          onSetAllMatching={setAllMatching}
        />

        <div className="ac-pagination">
          <span>
            {fmtNumber(from)}–{fmtNumber(to)} of {fmtNumber(total)} episodes
          </span>
          <div className="ac-row">
            <Button
              size="sm"
              variant="ghost"
              disabled={page <= 1}
              icon={<ChevronLeft size={13} />}
              onClick={() => patchFilters({ page: page - 1 })}
            >
              Prev
            </Button>
            <span className="ac-tiny">
              page {page} / {totalPages}
            </span>
            <Button
              size="sm"
              variant="ghost"
              disabled={page >= totalPages}
              icon={<ChevronRight size={13} />}
              onClick={() => patchFilters({ page: page + 1 })}
            >
              Next
            </Button>
          </div>
        </div>
      </div>

      <EpisodeGlossaryModal open={glossaryOpen} onClose={() => setGlossaryOpen(false)} />
    </div>
  );
}
