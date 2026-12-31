'use client';

import React, { useState, useEffect, useCallback, useTransition, useRef } from 'react';
import Link from 'next/link';
import {
  Trash2,
  Clock,
  Play,
  BookmarkX,
  ChevronDown,
  Loader2,
  Download,
  Copy,
  Check,
  Undo2,
  X,
} from 'lucide-react';
import {
  getSavedChunks,
  unsaveChunk,
  clearSavedChunks,
  restoreSavedChunk,
  restoreSavedChunks,
  MAX_SAVED_CHUNKS,
  type SavedChunk,
} from '@/lib/cookies';
import ChunkContextView from '@/components/ChunkContextView';
import { getWatchUrl, getWatchText, isChunkContextResponse, isPatreonSource } from '@/lib/chunk-utils';
import { trackFeature, trackOpen } from '@/lib/analytics';
import type { ConductorChunk } from '@/lib/conductor';
import ConfirmDialog from '@/components/ConfirmDialog';
import { formatRelativeDate } from '@/lib/format';
import {
  buildChunkShareUrl,
  copyText,
  downloadTextFile,
  formatQuoteText,
  savedChunksToJson,
  savedChunksToMarkdown,
} from '@/lib/share';

interface ContextData {
  chunks: ConductorChunk[];
  hasMoreBefore: boolean;
  hasMoreAfter: boolean;
}

interface ChunkContextState {
  expanded: boolean;
  loading: boolean;
  data: ContextData | null;
  radius: number;
  failed: boolean;
}

type UndoState =
  | { type: 'remove'; chunk: SavedChunk }
  | { type: 'clear'; chunks: SavedChunk[] }
  | null;

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function contextPanelId(chunkId: string): string {
  return `saved-context-${chunkId.replace(/[^a-zA-Z0-9_-]/g, '')}`;
}

interface SavedPageProps {
  onSaveStatusChange?: () => void;
}

export default function SavedPage({ onSaveStatusChange }: SavedPageProps) {
  const [savedChunks, setSavedChunks] = useState<SavedChunk[]>([]);
  const [loading, setLoading] = useState(true);
  const [contextStates, setContextStates] = useState<Record<string, ChunkContextState>>({});
  const [showClearConfirm, setShowClearConfirm] = useState(false);
  const [undoState, setUndoState] = useState<UndoState>(null);
  const [announcement, setAnnouncement] = useState('');
  const [exportNotice, setExportNotice] = useState('');
  const [copyFeedback, setCopyFeedback] = useState<{ chunkId: string; ok: boolean } | null>(null);
  const copyTimer = useRef<number | null>(null);
  const [, startContextTransition] = useTransition();
  const pageHeadingRef = useRef<HTMLHeadingElement>(null);
  const chunkHeadingRefs = useRef<Record<string, HTMLHeadingElement | null>>({});
  const exportDetailsRef = useRef<HTMLDetailsElement>(null);

  useEffect(() => () => {
    if (copyTimer.current !== null) window.clearTimeout(copyTimer.current);
  }, []);

  const getContextState = (chunkId: string): ChunkContextState =>
    contextStates[chunkId] ?? { expanded: false, loading: false, data: null, radius: 2, failed: false };

  const fetchContext = useCallback(async (chunkId: string, radius: number) => {
    const defaultState: ChunkContextState = { expanded: false, loading: false, data: null, radius: 2, failed: false };
    setContextStates(prev => ({
      ...prev,
      [chunkId]: { ...(prev[chunkId] ?? defaultState), loading: true, failed: false },
    }));
    try {
      const res = await fetch(`/api/chunks?chunkId=${encodeURIComponent(chunkId)}&radius=${radius}`);
      if (!res.ok) throw new Error('Failed');
      const raw: unknown = await res.json();
      if (!isChunkContextResponse(raw)) throw new Error('Invalid chunks response');
      const data: ContextData = {
        chunks: raw.chunks as ConductorChunk[],
        hasMoreBefore: raw.hasMoreBefore,
        hasMoreAfter: raw.hasMoreAfter,
      };
      setContextStates(prev => {
        const cur = prev[chunkId];
        let next = data;
        if (cur?.data && radius > 2) {
          const prevFirstId = cur.data.chunks[0]?.id;
          const prevLastId = cur.data.chunks[cur.data.chunks.length - 1]?.id;
          next = {
            ...data,
            hasMoreBefore: data.hasMoreBefore && data.chunks[0]?.id !== prevFirstId,
            hasMoreAfter: data.hasMoreAfter && data.chunks[data.chunks.length - 1]?.id !== prevLastId,
          };
        }
        return { ...prev, [chunkId]: { ...cur, loading: false, data: next, radius, failed: false } };
      });
    } catch {
      setContextStates(prev => ({
        ...prev,
        [chunkId]: { ...(prev[chunkId] ?? defaultState), loading: false, failed: true },
      }));
    }
  }, []);

  const handleToggleContext = (chunkId: string) => {
    const cur = getContextState(chunkId);
    if (cur.expanded) {
      setContextStates(prev => ({ ...prev, [chunkId]: { ...cur, expanded: false } }));
    } else {
      trackFeature('saved_page', 'context_open');
      setContextStates(prev => ({ ...prev, [chunkId]: { ...cur, expanded: true } }));
      if (!cur.data) {
        startContextTransition(async () => {
          await fetchContext(chunkId, cur.radius);
        });
      }
    }
  };

  const handleLoadMore = (chunkId: string) => {
    const cur = getContextState(chunkId);
    const newRadius = cur.radius + 2;
    setContextStates(prev => ({ ...prev, [chunkId]: { ...cur, radius: newRadius } }));
    startContextTransition(async () => {
      await fetchContext(chunkId, newRadius);
    });
  };

  // Load saved chunks when component mounts
  useEffect(() => {
    setLoading(true);
    const chunks = getSavedChunks();
    setSavedChunks(chunks);
    setLoading(false);
    trackFeature('saved_page', 'view');
    const countAction = chunks.length === 0
      ? 'count_0'
      : chunks.length <= 10
        ? 'count_1_10'
        : chunks.length <= 50
          ? 'count_11_50'
          : 'count_51_plus';
    trackFeature('saved_page', countAction);
  }, []);

  const focusAfterRender = (chunkId?: string) => {
    window.setTimeout(() => {
      if (chunkId && chunkHeadingRefs.current[chunkId]) {
        chunkHeadingRefs.current[chunkId]?.focus();
      } else {
        pageHeadingRef.current?.focus();
      }
    }, 0);
  };

  const handleUnsaveChunk = (chunk: SavedChunk) => {
    trackFeature('save', 'unsave');
    const remaining = savedChunks.filter(item => item.id !== chunk.id);
    const removedIndex = savedChunks.findIndex(item => item.id === chunk.id);
    const nextFocus = remaining[removedIndex] ?? remaining[removedIndex - 1];

    unsaveChunk(chunk.id);
    setSavedChunks(remaining);
    setContextStates(prev => {
      const next = { ...prev };
      delete next[chunk.id];
      return next;
    });
    setUndoState({ type: 'remove', chunk });
    setAnnouncement(`Removed “${chunk.episode_title}” from saved clips. Undo available.`);
    onSaveStatusChange?.();
    focusAfterRender(nextFocus?.id);
  };

  const handleClearAll = () => {
    const previous = savedChunks;
    trackFeature('saved_page', 'clear_all');
    clearSavedChunks();
    setSavedChunks([]);
    setContextStates({});
    setUndoState({ type: 'clear', chunks: previous });
    setAnnouncement(`Cleared ${previous.length} saved clip${previous.length === 1 ? '' : 's'}. Undo available.`);
    onSaveStatusChange?.();
    setShowClearConfirm(false);
    focusAfterRender();
  };

  const handleUndo = () => {
    if (!undoState) return;
    if (undoState.type === 'remove') {
      restoreSavedChunk(undoState.chunk);
      setSavedChunks(getSavedChunks());
      setAnnouncement(`Restored “${undoState.chunk.episode_title}”.`);
      setUndoState(null);
      focusAfterRender(undoState.chunk.id);
    } else {
      restoreSavedChunks(undoState.chunks);
      const restored = getSavedChunks();
      setSavedChunks(restored);
      setAnnouncement(`Restored ${restored.length} saved clip${restored.length === 1 ? '' : 's'}.`);
      setUndoState(null);
      focusAfterRender(restored[0]?.id);
    }
    onSaveStatusChange?.();
  };

  const handleExport = (format: 'json' | 'markdown') => {
    const date = new Date().toISOString().slice(0, 10);
    if (format === 'json') {
      downloadTextFile(`palpal-saved-clips-${date}.json`, savedChunksToJson(savedChunks), 'application/json');
      setExportNotice('Downloaded saved clips as JSON.');
    } else {
      downloadTextFile(`palpal-saved-clips-${date}.md`, savedChunksToMarkdown(savedChunks), 'text/markdown');
      setExportNotice('Downloaded saved clips as Markdown.');
    }
    if (exportDetailsRef.current) exportDetailsRef.current.open = false;
  };

  const handleCopySavedQuote = async (chunk: SavedChunk) => {
    const quote = formatQuoteText({
      text: chunk.text,
      episodeTitle: chunk.episode_title,
      podcastName: chunk.podcast_name,
      startFormatted: chunk.start_formatted,
      url: buildChunkShareUrl(chunk.id),
    });
    const copied = await copyText(quote);
    setCopyFeedback({ chunkId: chunk.id, ok: copied });
    if (copyTimer.current !== null) window.clearTimeout(copyTimer.current);
    copyTimer.current = window.setTimeout(() => setCopyFeedback(null), 3000);
  };

  const copyNotice = copyFeedback
    ? copyFeedback.ok
      ? 'Quote copied to clipboard.'
      : 'Could not copy the quote. Please select and copy it manually.'
    : '';

  return (
    <div>
      {/* Page Header */}
      <div className="mb-12">
        <h1 ref={pageHeadingRef} tabIndex={-1} className="heading-primary focus:outline-none">
          Saved Chunks
        </h1>
        <div className="flex flex-wrap items-start justify-between gap-4">
          <p className="text-xl leading-relaxed">
            {savedChunks.length} saved chunk{savedChunks.length !== 1 ? 's' : ''} stored only in this browser — not synced or backed up
          </p>
          {savedChunks.length > 0 && (
            <div className="flex flex-wrap items-center gap-2">
              <details ref={exportDetailsRef} className="relative">
                <summary className="flex items-center gap-2 px-4 py-2.5 text-sm font-medium rounded-2xl border cursor-pointer list-none transition-colors hover:bg-white/5 min-h-11"
                  style={{ borderColor: 'var(--border-primary)', color: 'var(--text-secondary)' }}
                >
                  <Download className="w-4 h-4" aria-hidden="true" />
                  Export
                </summary>
                <div
                  className="absolute right-0 z-20 mt-1 w-48 rounded-xl border p-1.5 shadow-xl"
                  style={{ background: 'var(--surface-elevated)', borderColor: 'var(--border-primary)' }}
                >
                  <button
                    type="button"
                    onClick={() => handleExport('json')}
                    className="filter-option w-full text-left px-3 py-2 rounded-md text-sm min-h-11"
                  >
                    Download JSON
                  </button>
                  <button
                    type="button"
                    onClick={() => handleExport('markdown')}
                    className="filter-option w-full text-left px-3 py-2 rounded-md text-sm min-h-11"
                  >
                    Download Markdown
                  </button>
                </div>
              </details>
              <button
                type="button"
                onClick={() => setShowClearConfirm(true)}
                className="flex items-center gap-2 px-4 py-2.5 text-sm font-medium rounded-2xl transition-all duration-300 text-gray-200 hover:bg-red-500/10 hover:text-red-300 group min-h-11"
              >
                <Trash2 className="w-4 h-4" aria-hidden="true" />
                Clear All
              </button>
            </div>
          )}
        </div>
        {savedChunks.length >= MAX_SAVED_CHUNKS && (
          <p className="mt-2 text-meta" role="note">
            Saved limit reached ({MAX_SAVED_CHUNKS}). Saving another chunk will remove the oldest saved chunk.
          </p>
        )}
      </div>

      <div className="sr-only" role="status" aria-live="polite" aria-atomic="true">
        {announcement}
        {exportNotice ? ` ${exportNotice}` : ''}
        {copyNotice ? ` ${copyNotice}` : ''}
      </div>

      {/* Undo bar for removals and clear-all */}
      {undoState && (
        <div
          className="mb-6 flex flex-wrap items-center justify-between gap-3 rounded-xl border px-4 py-3 text-sm"
          role="group"
          aria-label="Undo available"
          style={{
            backgroundColor: 'var(--surface-secondary)',
            borderColor: 'var(--border-primary)',
            color: 'var(--text-secondary)',
          }}
        >
          <span>
            {undoState.type === 'remove'
              ? `Removed “${undoState.chunk.episode_title}”.`
              : `Cleared ${undoState.chunks.length} saved clip${undoState.chunks.length === 1 ? '' : 's'}.`}
          </span>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={handleUndo}
              className="btn-secondary inline-flex items-center gap-1.5 px-3 py-2 text-sm min-h-11"
            >
              <Undo2 className="w-4 h-4" aria-hidden="true" />
              Undo
            </button>
            <button
              type="button"
              onClick={() => setUndoState(null)}
              className="flex items-center justify-center min-w-11 min-h-11 rounded-full hover:bg-white/10"
              aria-label="Dismiss undo message"
            >
              <X className="w-4 h-4" aria-hidden="true" />
            </button>
          </div>
        </div>
      )}

      {/* Main Content */}
      <div className="section-container">
        {loading ? (
          <section role="status" aria-live="polite">
            <div className="card-primary text-center">
              <div className="spinner" aria-hidden="true"></div>
              <p className="text-body">Loading saved chunks...</p>
            </div>
          </section>
        ) : savedChunks.length === 0 ? (
          <section>
            <div className="card-primary text-center">
              <BookmarkX className="w-20 h-20 mx-auto mb-6" style={{ color: 'var(--text-muted)' }} aria-hidden="true" />
              <h2 className="heading-secondary">No saved chunks yet</h2>
              <p className="text-body max-w-lg mx-auto mb-6">
                Save your favorite podcast moments by clicking the &quot;Save&quot; button on search results.
                They stay only in this browser and are not synced or backed up.{' '}
                Up to {MAX_SAVED_CHUNKS} most recent saved chunks are kept.
              </p>
              <Link href="/" className="btn-primary">
                Search podcasts
              </Link>
            </div>
          </section>
        ) : (
          <section>
            <div className="space-y-6">
              {savedChunks.map((chunk, index) => {
                const ctx = getContextState(chunk.id);
                const panelId = contextPanelId(chunk.id);
                const headingId = `saved-chunk-heading-${index}`;
                return (
                <article
                  key={chunk.id}
                  className="card-primary"
                  aria-labelledby={headingId}
                >
                  {/* Chunk Header */}
                  <div className="mb-4">
                    <div className="flex items-start justify-between mb-3">
                      <h3
                        id={headingId}
                        ref={el => { chunkHeadingRefs.current[chunk.id] = el; }}
                        tabIndex={-1}
                        className="heading-secondary flex-1 mr-4 focus:outline-none"
                      >
                        {chunk.episode_title}
                      </h3>
                      <div className="text-meta font-mono">
                        #{String(index + 1).padStart(2, '0')}
                      </div>
                    </div>

                    <div className="card-secondary">
                      <p className="text-body">
                        {chunk.text}
                      </p>
                    </div>
                  </div>

                  {/* Chunk Actions */}
                  <div className="flex items-center justify-between flex-wrap gap-4">
                    <div className="flex flex-wrap gap-4">
                      {getWatchUrl(chunk) && (
                      <a
                        href={getWatchUrl(chunk)!}
                        target="_blank"
                        rel="noopener noreferrer"
                        className={`flex items-center gap-2 transition-all duration-300 rounded-md p-1 -m-1 font-medium text-sm group min-h-11 ${
                          isPatreonSource(chunk)
                            ? 'text-orange-400 hover:text-orange-300'
                            : 'text-red-400 hover:text-red-300'
                        }`}
                        aria-label={`${getWatchText(chunk).replace('Watch on ', `Watch “${chunk.episode_title}” on `)} at ${chunk.start_formatted} (opens in a new tab)`}
                        onClick={() => {
                          if (!chunk.podcast_id) return;
                          trackOpen({
                            podcast_id: chunk.podcast_id,
                            episode_id: chunk.episode_id || null,
                            chunk_id: chunk.id || null,
                            source_site: chunk.site || null,
                          });
                        }}
                      >
                        <Play className="w-4 h-4" aria-hidden="true" />
                        <span>{getWatchText(chunk)}</span>
                      </a>
                      )}

                      <div className="flex items-center gap-2 text-meta p-1 -m-1">
                        <Clock className="w-4 h-4" aria-hidden="true" />
                        <span>{chunk.start_formatted}{chunk.end_formatted ? ` - ${chunk.end_formatted}` : ''}</span>
                      </div>

                      <div className="flex items-center gap-2 text-meta p-1 -m-1">
                        <span>Saved {formatRelativeDate(chunk.savedAt)}</span>
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center gap-2">
                      {/* Context button */}
                      {(() => {
                        const hasValidId = chunk.id && UUID_RE.test(chunk.id);
                        if (!hasValidId) {
                          return (
                            <span
                              title="Context unavailable — this chunk may have been re-indexed or saved without a valid chunk ID"
                              className="flex items-center gap-1.5 px-3 py-2 rounded-2xl text-sm cursor-not-allowed select-none opacity-40"
                              style={{ color: 'var(--text-muted)', border: '1px solid var(--border-primary)' }}
                            >
                              <ChevronDown className="w-3.5 h-3.5" aria-hidden="true" />
                              <span>Context</span>
                            </span>
                          );
                        }
                        return (
                          <button
                            type="button"
                            onClick={() => handleToggleContext(chunk.id)}
                            className="flex items-center gap-1.5 px-3 py-2 rounded-2xl text-sm transition-all duration-200 pill-enhanced min-h-11"
                            style={{ color: 'var(--text-secondary)' }}
                            aria-label={ctx.expanded ? `Hide context for “${chunk.episode_title}”` : `Show context for “${chunk.episode_title}”`}
                            aria-expanded={ctx.expanded}
                            aria-controls={panelId}
                          >
                            {ctx.loading && !ctx.expanded ? (
                              <Loader2 className="w-3.5 h-3.5 animate-spin" aria-hidden="true" />
                            ) : (
                              <ChevronDown
                                className={`w-3.5 h-3.5 transition-transform duration-200 ${ctx.expanded ? 'rotate-180' : ''}`}
                                aria-hidden="true"
                              />
                            )}
                            <span>Context</span>
                          </button>
                        );
                      })()}

                      <button
                        type="button"
                        onClick={() => handleCopySavedQuote(chunk)}
                        className={`flex items-center gap-2 px-4 py-2.5 text-sm font-medium rounded-2xl transition-all duration-300 min-h-11 ${
                          copyFeedback?.chunkId === chunk.id && copyFeedback.ok
                            ? 'pill-selected'
                            : 'pill-enhanced'
                        }`}
                        style={
                          copyFeedback?.chunkId === chunk.id && !copyFeedback.ok
                            ? { color: 'var(--error)', borderColor: 'var(--error)' }
                            : undefined
                        }
                        aria-label={`Copy quote from “${chunk.episode_title}”`}
                      >
                        <span className="inline-flex w-4 h-4 items-center justify-center flex-shrink-0" aria-hidden="true">
                          {copyFeedback?.chunkId === chunk.id && copyFeedback.ok ? (
                            <Check className="w-4 h-4" />
                          ) : (
                            <Copy className="w-4 h-4" />
                          )}
                        </span>
                        <span className="inline-grid text-center" aria-hidden="true">
                          <span className={`col-start-1 row-start-1 whitespace-nowrap ${
                            copyFeedback?.chunkId === chunk.id ? 'invisible' : ''
                          }`}>
                            Copy
                          </span>
                          <span className={`col-start-1 row-start-1 whitespace-nowrap ${
                            copyFeedback?.chunkId === chunk.id && copyFeedback.ok ? '' : 'invisible'
                          }`}>
                            Copied!
                          </span>
                          <span className={`col-start-1 row-start-1 whitespace-nowrap ${
                            copyFeedback?.chunkId === chunk.id && !copyFeedback.ok ? '' : 'invisible'
                          }`}>
                            Copy failed
                          </span>
                        </span>
                      </button>

                      <button
                        type="button"
                        onClick={() => handleUnsaveChunk(chunk)}
                        className="flex items-center gap-2 px-4 py-2.5 text-sm font-medium rounded-2xl transition-all duration-300 focus:outline-none focus:ring-2 focus:ring-red-500 focus:ring-offset-2 focus:ring-offset-gray-900 text-gray-200 hover:bg-red-500/10 hover:text-red-300 group min-h-11"
                        aria-label={`Remove “${chunk.episode_title}” from saved`}
                      >
                        <BookmarkX className="w-4 h-4" aria-hidden="true" />
                        <span>Remove</span>
                      </button>
                    </div>
                  </div>

                  {/* Inline context */}
                  {ctx.expanded && (
                    <div id={panelId}>
                      {ctx.loading && !ctx.data && (
                        <div
                          role="status"
                          aria-live="polite"
                          className="mt-4 border-t flex items-center justify-center py-6"
                          style={{ borderColor: 'var(--border-primary)' }}
                        >
                          <Loader2 className="w-5 h-5 animate-spin" style={{ color: 'var(--text-muted)' }} aria-hidden="true" />
                          <span className="sr-only">Loading episode context…</span>
                        </div>
                      )}
                      {ctx.data && (
                        <>
                          <ChunkContextView
                            chunks={ctx.data.chunks}
                            matchedChunkId={chunk.id}
                            hasMoreBefore={ctx.data.hasMoreBefore}
                            hasMoreAfter={ctx.data.hasMoreAfter}
                            isLoading={ctx.loading}
                            onLoadMore={() => handleLoadMore(chunk.id)}
                          />
                          {ctx.failed && (
                            <div
                              role="alert"
                              className="mt-2 flex flex-wrap items-center justify-center gap-3 text-sm"
                              style={{ color: 'var(--text-muted)' }}
                            >
                              <span>Could not load more episode context.</span>
                              <button
                                type="button"
                                onClick={() => fetchContext(chunk.id, ctx.radius)}
                                className="btn-secondary px-3 py-1.5 text-sm"
                              >
                                Retry
                              </button>
                            </div>
                          )}
                        </>
                      )}
                      {ctx.failed && !ctx.data && (
                        <div
                          role="alert"
                          className="mt-4 border-t pt-4 flex flex-col sm:flex-row items-center justify-center gap-3 text-sm text-center"
                          style={{ borderColor: 'var(--border-primary)', color: 'var(--text-muted)' }}
                        >
                          <span>Context unavailable — this chunk may have been re-indexed since it was saved.</span>
                          <button
                            type="button"
                            onClick={() => fetchContext(chunk.id, ctx.radius)}
                            className="btn-secondary px-3 py-1.5 text-sm"
                          >
                            Retry
                          </button>
                        </div>
                      )}
                    </div>
                  )}
                </article>
                );
              })}
            </div>
          </section>
        )}
      </div>
      <ConfirmDialog
        open={showClearConfirm}
        title="Clear all saved chunks?"
        message={`This removes all ${savedChunks.length} saved clip${savedChunks.length === 1 ? '' : 's'} stored in this browser. You can undo right after clearing.`}
        confirmLabel="Clear all"
        tone="danger"
        onConfirm={handleClearAll}
        onClose={() => setShowClearConfirm(false)}
      />
    </div>
  );
}
