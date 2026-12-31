'use client';

import React from 'react';
import { Clock, ChevronUp, ChevronDown, Loader2, Play } from 'lucide-react';
import type { ConductorChunk } from '@/lib/conductor';
import { getWatchUrl, isPatreonSource } from '@/lib/chunk-utils';
import { trackOpen } from '@/lib/analytics';

interface ChunkContextViewProps {
  chunks: ConductorChunk[];
  matchedChunkId: string;
  hasMoreBefore: boolean;
  hasMoreAfter: boolean;
  isLoading: boolean;
  onLoadMore: () => void;
}

export default function ChunkContextView({
  chunks,
  matchedChunkId,
  hasMoreBefore,
  hasMoreAfter,
  isLoading,
  onLoadMore,
}: ChunkContextViewProps) {
  return (
    <div
      className="mt-4 border-t pt-4"
      style={{ borderColor: 'var(--border-primary)' }}
      onClick={e => e.stopPropagation()}
    >
      {isLoading && (
        <span className="sr-only" role="status" aria-live="polite">
          Loading episode context…
        </span>
      )}

      {hasMoreBefore && (
        <button
          type="button"
          onClick={() => onLoadMore()}
          disabled={isLoading}
          className="w-full flex items-center justify-center gap-2 py-2 mb-3 min-h-11 text-sm rounded-lg transition-colors disabled:opacity-50 hover:opacity-80"
          style={{ color: 'var(--text-muted)' }}
        >
          {isLoading ? (
            <Loader2 className="w-3.5 h-3.5 animate-spin" aria-hidden="true" />
          ) : (
            <ChevronUp className="w-3.5 h-3.5" aria-hidden="true" />
          )}
          <span>Earlier in episode</span>
        </button>
      )}

      <div className="space-y-1.5">
        {chunks.map(chunk => {
          const isMatched = chunk.id === matchedChunkId;
          return (
            <div
              key={chunk.id}
              className={`rounded-lg px-4 py-3 text-sm leading-relaxed ${isMatched ? 'border-l-2' : ''}`}
              style={
                isMatched
                  ? {
                      backgroundColor: 'rgba(254, 133, 0, 0.08)',
                      borderLeftColor: 'var(--accent-primary)',
                      color: 'var(--text-secondary)',
                    }
                  : {
                      backgroundColor: 'rgba(255, 255, 255, 0.03)',
                      color: 'var(--text-secondary)',
                    }
              }
            >
              <div className="flex items-start justify-between gap-3">
                <p className="flex-1">{chunk.text}</p>
                {getWatchUrl(chunk) && (
                <a
                  href={getWatchUrl(chunk)!}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="flex-shrink-0 flex items-center gap-1 text-xs mt-0.5 min-h-11 px-1 -mx-1 transition-opacity hover:opacity-80"
                  style={{
                    color: isPatreonSource(chunk) ? 'var(--accent-primary)' : 'var(--error)',
                  }}
                  aria-label={`Watch “${chunk.episode_title}” at ${chunk.start_formatted} on ${isPatreonSource(chunk) ? 'Patreon' : 'YouTube'} (opens in a new tab)`}
                  onClick={() => {
                    trackOpen({
                      podcast_id: chunk.podcast_id,
                      episode_id: chunk.episode_id || null,
                      chunk_id: chunk.id || null,
                      source_site: chunk.site || null,
                    });
                  }}
                >
                  <Play className="w-3 h-3" aria-hidden="true" />
                  <Clock className="w-3 h-3" aria-hidden="true" />
                  <span>{chunk.start_formatted}</span>
                </a>
                )}
              </div>
            </div>
          );
        })}
      </div>

      {hasMoreAfter && (
        <button
          type="button"
          onClick={() => onLoadMore()}
          disabled={isLoading}
          className="w-full flex items-center justify-center gap-2 py-2 mt-3 min-h-11 text-sm rounded-lg transition-colors disabled:opacity-50 hover:opacity-80"
          style={{ color: 'var(--text-muted)' }}
        >
          {isLoading ? (
            <Loader2 className="w-3.5 h-3.5 animate-spin" aria-hidden="true" />
          ) : (
            <ChevronDown className="w-3.5 h-3.5" aria-hidden="true" />
          )}
          <span>Later in episode</span>
        </button>
      )}
    </div>
  );
}
