'use client';

import React, { useState, useCallback, useEffect, useId, useRef } from 'react';
import {
  Clock,
  Play,
  Bookmark,
  BookmarkCheck,
  Calendar,
  ChevronDown,
  Loader2,
  Copy,
  Share2,
  Flag,
  Check,
} from 'lucide-react';
import Image from 'next/image';
import sanitizeHtml from 'sanitize-html';
import { SearchHit } from '@/types';
import { PodcastConfig } from '@/types/podcast';
import { getWatchUrl, getWatchText, isChunkContextResponse, isPatreonSource } from '@/lib/chunk-utils';
import { trackFeature, trackOpen } from '@/lib/analytics';
import ChunkContextView from '@/components/ChunkContextView';
import type { ConductorChunk } from '@/lib/conductor';
import { formatRelativeDate } from '@/lib/format';
import {
  buildChunkShareUrl,
  buildReportProblemMailto,
  copyText,
  formatQuoteText,
} from '@/lib/share';

// Postgres ts_headline only inserts <mark>; allow exactly that tag and no
// attributes rather than relying on a regex to strip everything else.
function sanitizeHighlight(html: string): string {
  return sanitizeHtml(html, { allowedTags: ['mark'], allowedAttributes: {} });
}

const formatPublicationDate = (dateString?: string): string =>
  dateString ? formatRelativeDate(dateString) : '';

interface ContextData {
  chunks: ConductorChunk[];
  hasMoreBefore: boolean;
  hasMoreAfter: boolean;
}

interface SearchResultCardProps {
  hit: SearchHit;
  query?: string;
  groupKey: string;
  index: number;
  isSaved: boolean;
  onSaveToggle: (hit: SearchHit) => void;
  podcasts?: PodcastConfig[];
}

export default function SearchResultCard({
  hit,
  query = '',
  groupKey,
  index,
  isSaved,
  onSaveToggle,
  podcasts,
}: SearchResultCardProps) {
  const [isExpanded, setIsExpanded] = useState(false);
  const [contextData, setContextData] = useState<ContextData | null>(null);
  const [isLoadingContext, setIsLoadingContext] = useState(false);
  const [contextFailed, setContextFailed] = useState(false);
  const [radius, setRadius] = useState(2);
  const [copyFeedback, setCopyFeedback] = useState<{
    action: 'quote' | 'share';
    ok: boolean;
  } | null>(null);
  const noticeTimer = useRef<number | null>(null);
  const contextRegionId = useId();

  useEffect(() => () => {
    if (noticeTimer.current !== null) window.clearTimeout(noticeTimer.current);
  }, []);

  const copyNotice = copyFeedback
    ? copyFeedback.ok
      ? copyFeedback.action === 'quote'
        ? 'Quote copied to clipboard.'
        : 'Result link copied to clipboard.'
      : copyFeedback.action === 'quote'
        ? 'Could not copy the quote. Please select and copy it manually.'
        : 'Could not copy the result link.'
    : '';

  const announceCopy = (action: 'quote' | 'share', ok: boolean) => {
    setCopyFeedback({ action, ok });
    if (noticeTimer.current !== null) window.clearTimeout(noticeTimer.current);
    noticeTimer.current = window.setTimeout(() => setCopyFeedback(null), 3000);
  };

  const fetchContext = useCallback(
    async (r: number) => {
      if (!hit.id) return;
      setIsLoadingContext(true);
      setContextFailed(false);
      try {
        const res = await fetch(`/api/chunks?chunkId=${encodeURIComponent(hit.id)}&radius=${r}`);
        if (!res.ok) throw new Error('Failed');
        const raw: unknown = await res.json();
        if (!isChunkContextResponse(raw)) throw new Error('Invalid chunks response');
        const data: ContextData = {
          chunks: raw.chunks as ConductorChunk[],
          hasMoreBefore: raw.hasMoreBefore,
          hasMoreAfter: raw.hasMoreAfter,
        };
        // If loading more didn't extend the window, suppress the button in that direction
        setContextData(prev => {
          if (prev && r > 2) {
            const prevFirstId = prev.chunks[0]?.id;
            const prevLastId = prev.chunks[prev.chunks.length - 1]?.id;
            const newFirstId = data.chunks[0]?.id;
            const newLastId = data.chunks[data.chunks.length - 1]?.id;
            return {
              ...data,
              hasMoreBefore: data.hasMoreBefore && newFirstId !== prevFirstId,
              hasMoreAfter: data.hasMoreAfter && newLastId !== prevLastId,
            };
          }
          return data;
        });
      } catch {
        trackFeature('search', 'context_error');
        setContextFailed(true);
      } finally {
        setIsLoadingContext(false);
      }
    },
    [hit.id],
  );

  const handleToggleContext = (e: React.MouseEvent) => {
    e.stopPropagation();
    if (!hit.id) return;
    if (isExpanded) {
      setIsExpanded(false);
    } else {
      setIsExpanded(true);
      trackFeature('search', 'context_open');
      if (!contextData) {
        fetchContext(radius);
      }
    }
  };

  const handleLoadMore = useCallback(() => {
    const newRadius = radius + 2;
    setRadius(newRadius);
    trackFeature('search', 'context_load_more');
    fetchContext(newRadius);
  }, [radius, fetchContext]);

  const handleCopyQuote = async () => {
    const shareUrl = hit.id ? buildChunkShareUrl(hit.id) : undefined;
    const quote = formatQuoteText({
      text: hit.text,
      episodeTitle: hit.episode_title,
      podcastName: hit.podcast_name,
      startFormatted: hit.start_formatted,
      url: shareUrl,
    });
    const copied = await copyText(quote);
    announceCopy('quote', copied);
  };

  const handleShare = async () => {
    if (!hit.id) return;
    const copied = await copyText(buildChunkShareUrl(hit.id));
    announceCopy('share', copied);
  };

  const podcastConfig = podcasts?.find(p => p.id === hit.podcast_id) ?? null;
  const quoteCopied = copyFeedback?.action === 'quote' && copyFeedback.ok;
  const quoteCopyFailed = copyFeedback?.action === 'quote' && !copyFeedback.ok;
  const shareCopied = copyFeedback?.action === 'share' && copyFeedback.ok;
  const shareFailed = copyFeedback?.action === 'share' && !copyFeedback.ok;
  const reportHref = buildReportProblemMailto({
    query,
    episodeTitle: hit.episode_title,
    podcastName: hit.podcast_name,
    startFormatted: hit.start_formatted,
    chunkId: hit.id,
    pageUrl: hit.id ? buildChunkShareUrl(hit.id) : undefined,
  });

  return (
    <article
      id={hit.id ? `chunk-${hit.id}` : undefined}
      role="listitem"
      className="card-primary hover:border-orange-500/50 focus-within:ring-2 focus-within:ring-orange-500 focus-within:ring-offset-2 focus-within:ring-offset-gray-900 transition-all duration-200 group relative"
      aria-labelledby={`result-${groupKey}-${index}-title`}
      aria-describedby={`result-${groupKey}-${index}-content result-${groupKey}-${index}-meta`}
    >
      <div className="mb-4">
        {hit.title_highlighted ? (
          <h3
            id={`result-${groupKey}-${index}-title`}
            className="heading-secondary"
            dangerouslySetInnerHTML={{
              __html: sanitizeHighlight(hit.title_highlighted),
            }}
          />
        ) : (
          <h3
            id={`result-${groupKey}-${index}-title`}
            className="heading-secondary"
          >
            {hit.episode_title}
          </h3>
        )}

        <div className="flex items-center gap-3 mb-3">
          <div className="flex items-center gap-2 flex-1">
            {podcastConfig?.image ? (
              <Image
                src={podcastConfig.image}
                alt=""
                width={20}
                height={20}
                unoptimized
                className="rounded-full flex-shrink-0"
              />
            ) : null}
            <span className="text-meta font-medium">{hit.podcast_name}</span>
          </div>

          {hit.publication_date && (
            <div className="flex items-center gap-1 text-meta">
              <Calendar className="w-3 h-3" aria-hidden="true" />
              <span>{formatPublicationDate(hit.publication_date)}</span>
            </div>
          )}
        </div>

        <div className="prose max-w-none">
          {hit.text_highlighted ? (
            <p
              id={`result-${groupKey}-${index}-content`}
              className="text-body"
              dangerouslySetInnerHTML={{
                __html: sanitizeHighlight(hit.text_highlighted),
              }}
            />
          ) : (
            <p
              id={`result-${groupKey}-${index}-content`}
              className="text-body"
            >
              {hit.text}
            </p>
          )}
        </div>

      </div>

      <div className="flex flex-wrap items-center justify-between gap-3">
        <div
          id={`result-${groupKey}-${index}-meta`}
          className="flex flex-wrap items-center gap-4 text-sm text-gray-400"
        >
          {getWatchUrl(hit) && (
          <a
            href={getWatchUrl(hit)!}
            target="_blank"
            rel="noopener noreferrer"
            className={`flex items-center gap-1 transition-colors rounded-md p-1 -m-1 min-h-11 ${
              isPatreonSource(hit)
                ? 'text-orange-400 hover:text-orange-300'
                : 'text-red-400 hover:text-red-300'
            }`}
            aria-label={`${getWatchText(hit).replace('Watch on ', `Watch "${hit.episode_title}" on `)}${isPatreonSource(hit) ? '' : ` at ${hit.start_formatted}`} (opens in a new tab)`}
            onClick={e => {
              e.stopPropagation();
              trackOpen({
                podcast_id: hit.podcast_id,
                episode_id: hit.episode_id || null,
                chunk_id: hit.id || null,
                source_site: hit.site || null,
              });
            }}
          >
            <Play className="w-4 h-4" aria-hidden="true" />
            <span>{getWatchText(hit)}</span>
          </a>
          )}

          <div className="flex items-center gap-1" aria-label={`Timestamp: ${hit.start_formatted}`}>
            <Clock className="w-4 h-4" aria-hidden="true" />
            <span>{hit.start_formatted}</span>
          </div>

          <a
            href={reportHref}
            className="flex items-center gap-1 min-h-11 rounded-md p-1 -m-1 hover:text-[var(--text-primary)]"
            style={{ color: 'var(--text-muted)' }}
            aria-label={`Report a problem with “${hit.episode_title}”`}
          >
            <Flag className="w-3.5 h-3.5" aria-hidden="true" />
            <span>Report</span>
          </a>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {/* Context expand toggle */}
          {hit.id && (
            <button
              type="button"
              onClick={handleToggleContext}
              className="flex items-center gap-1.5 px-3 py-2 rounded-2xl text-sm transition-all duration-200 pill-enhanced border min-h-11"
              style={{ color: 'var(--text-secondary)', borderColor: 'var(--border-primary)' }}
              aria-label={isExpanded ? 'Hide episode context' : 'Show episode context'}
              aria-expanded={isExpanded}
              aria-controls={contextRegionId}
            >
              {isLoadingContext && !isExpanded ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin" aria-hidden="true" />
              ) : (
                <ChevronDown
                  className={`w-3.5 h-3.5 transition-transform duration-200 ${isExpanded ? 'rotate-180' : ''}`}
                  aria-hidden="true"
                />
              )}
              <span>Context</span>
            </button>
          )}

          {/* Copy quote */}
          <button
            type="button"
            onClick={handleCopyQuote}
            className={`flex items-center gap-1.5 px-3 py-2 rounded-2xl text-sm transition-all duration-200 border min-h-11 ${
              quoteCopied ? 'pill-selected' : 'pill-enhanced'
            }`}
            style={quoteCopyFailed ? { color: 'var(--error)', borderColor: 'var(--error)' } : undefined}
            aria-label={`Copy quote from “${hit.episode_title}”`}
          >
            <span className="inline-flex w-3.5 h-3.5 items-center justify-center flex-shrink-0" aria-hidden="true">
              {quoteCopied ? (
                <Check className="w-3.5 h-3.5" />
              ) : (
                <Copy className="w-3.5 h-3.5" />
              )}
            </span>
            <span className="inline-grid text-center" aria-hidden="true">
              <span className={`col-start-1 row-start-1 whitespace-nowrap ${quoteCopied || quoteCopyFailed ? 'invisible' : ''}`}>
                Copy quote
              </span>
              <span className={`col-start-1 row-start-1 whitespace-nowrap ${quoteCopied ? '' : 'invisible'}`}>
                Copied!
              </span>
              <span className={`col-start-1 row-start-1 whitespace-nowrap ${quoteCopyFailed ? '' : 'invisible'}`}>
                Copy failed
              </span>
            </span>
          </button>

          {/* Share result link */}
          {hit.id && (
            <button
              type="button"
              onClick={handleShare}
              className={`flex items-center gap-1.5 px-3 py-2 rounded-2xl text-sm transition-all duration-200 border min-h-11 ${
                shareCopied ? 'pill-selected' : 'pill-enhanced'
              }`}
              style={shareFailed ? { color: 'var(--error)', borderColor: 'var(--error)' } : undefined}
              aria-label={`Copy link to “${hit.episode_title}” at ${hit.start_formatted}`}
            >
              <span className="inline-flex w-3.5 h-3.5 items-center justify-center flex-shrink-0" aria-hidden="true">
                {shareCopied ? (
                  <Check className="w-3.5 h-3.5" />
                ) : (
                  <Share2 className="w-3.5 h-3.5" />
                )}
              </span>
              <span className="inline-grid text-center" aria-hidden="true">
                <span className={`col-start-1 row-start-1 whitespace-nowrap ${shareCopied || shareFailed ? 'invisible' : ''}`}>
                  Share
                </span>
                <span className={`col-start-1 row-start-1 whitespace-nowrap ${shareCopied ? '' : 'invisible'}`}>
                  Link copied!
                </span>
                <span className={`col-start-1 row-start-1 whitespace-nowrap ${shareFailed ? '' : 'invisible'}`}>
                  Copy failed
                </span>
              </span>
            </button>
          )}

          {/* Save button */}
          {hit.id && (
            <button
              type="button"
              onClick={e => { e.stopPropagation(); onSaveToggle(hit); }}
              className={`flex items-center gap-2 px-4 py-2.5 rounded-2xl text-sm font-medium transition-all duration-300 group/save min-h-11 ${
                isSaved ? 'pill-selected' : 'pill-enhanced'
              }`}
              aria-label={isSaved ? 'Remove from saved' : 'Save this chunk'}
              aria-pressed={isSaved}
            >
              {isSaved ? (
                <BookmarkCheck
                  className="w-4 h-4 group-hover/save:scale-110 transition-transform duration-200"
                  aria-hidden="true"
                />
              ) : (
                <Bookmark
                  className="w-4 h-4 group-hover/save:scale-110 transition-transform duration-200"
                  aria-hidden="true"
                />
              )}
              <span>{isSaved ? 'Saved' : 'Save'}</span>
            </button>
          )}
        </div>
      </div>

      <div className="sr-only" role="status" aria-live="polite" aria-atomic="true">
        {copyNotice}
      </div>

      {/* Inline context expansion */}
      {isExpanded && (
        <div id={contextRegionId}>
          {contextData && (
            <>
              <ChunkContextView
                chunks={contextData.chunks}
                matchedChunkId={hit.id}
                hasMoreBefore={contextData.hasMoreBefore}
                hasMoreAfter={contextData.hasMoreAfter}
                isLoading={isLoadingContext}
                onLoadMore={handleLoadMore}
              />
              {contextFailed && (
                <div
                  role="alert"
                  className="mt-2 flex flex-wrap items-center justify-center gap-3 text-sm"
                  style={{ color: 'var(--text-muted)' }}
                >
                  <span>Could not load more episode context.</span>
                  <button
                    type="button"
                    onClick={() => fetchContext(radius)}
                    className="btn-secondary px-3 py-1.5 text-sm"
                  >
                    Retry
                  </button>
                </div>
              )}
            </>
          )}
          {!contextData && isLoadingContext && (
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
          {!contextData && !isLoadingContext && contextFailed && (
            <div
              role="alert"
              className="mt-4 border-t flex flex-col sm:flex-row items-center justify-center gap-3 py-6 text-sm"
              style={{ borderColor: 'var(--border-primary)', color: 'var(--text-muted)' }}
            >
              <span>Could not load episode context.</span>
              <button
                type="button"
                onClick={() => fetchContext(radius)}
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
}
