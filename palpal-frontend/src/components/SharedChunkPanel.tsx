'use client';

import { useCallback, useEffect, useState } from 'react';
import { Clock, Loader2, Play, Share2 } from 'lucide-react';
import ChunkContextView from '@/components/ChunkContextView';
import type { ConductorChunk } from '@/lib/conductor';
import { getWatchUrl, getWatchText, isChunkContextResponse, isPatreonSource } from '@/lib/chunk-utils';
import { trackOpen } from '@/lib/analytics';

interface ContextData {
  chunks: ConductorChunk[];
  hasMoreBefore: boolean;
  hasMoreAfter: boolean;
}

export default function SharedChunkPanel({ chunkId }: { chunkId: string }) {
  const [data, setData] = useState<ContextData | null>(null);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const [radius, setRadius] = useState(2);

  const load = useCallback(async (r: number) => {
    setLoading(true);
    setFailed(false);
    try {
      const res = await fetch(`/api/chunks?chunkId=${encodeURIComponent(chunkId)}&radius=${r}`);
      if (!res.ok) throw new Error('Failed');
      const raw: unknown = await res.json();
      if (!isChunkContextResponse(raw)) throw new Error('Invalid chunks response');
      setData({
        chunks: raw.chunks as ConductorChunk[],
        hasMoreBefore: raw.hasMoreBefore,
        hasMoreAfter: raw.hasMoreAfter,
      });
    } catch {
      setFailed(true);
    } finally {
      setLoading(false);
    }
  }, [chunkId]);

  useEffect(() => {
    void load(2);
  }, [load]);

  const handleLoadMore = () => {
    const nextRadius = radius + 2;
    setRadius(nextRadius);
    void load(nextRadius);
  };

  const matched = data?.chunks.find(chunk => chunk.id === chunkId) ?? null;

  return (
    <section
      aria-labelledby="shared-moment-heading"
      className="card-elevated mb-6 max-w-4xl mx-auto"
    >
      <div className="flex items-center gap-2 mb-3" style={{ color: 'var(--accent-primary)' }}>
        <Share2 className="w-4 h-4" aria-hidden="true" />
        <h2 id="shared-moment-heading" className="text-sm font-semibold uppercase tracking-wide">
          Shared moment
        </h2>
      </div>

      {loading && !data && (
        <div role="status" aria-live="polite" className="flex items-center justify-center py-6 gap-2">
          <Loader2 className="w-5 h-5 animate-spin" aria-hidden="true" />
          <span>Loading shared moment…</span>
        </div>
      )}

      {failed && !data && (
        <div role="alert" className="flex flex-wrap items-center justify-center gap-3 py-4 text-sm" style={{ color: 'var(--text-secondary)' }}>
          <span>Could not load this shared moment. It may have been re-indexed.</span>
          <button type="button" onClick={() => void load(radius)} className="btn-secondary px-3 py-1.5 text-sm">
            Retry
          </button>
        </div>
      )}

      {data && matched && (
        <>
          <div className="mb-4">
            <h3 className="heading-secondary mb-1">{matched.episode_title}</h3>
            <div className="flex flex-wrap items-center gap-4 text-sm" style={{ color: 'var(--text-muted)' }}>
              <span>{matched.podcast_name}</span>
              <span className="flex items-center gap-1">
                <Clock className="w-4 h-4" aria-hidden="true" />
                {matched.start_formatted}
              </span>
              {getWatchUrl(matched) && (
                <a
                  href={getWatchUrl(matched)!}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center gap-1 min-h-11 rounded-md p-1 -m-1"
                  style={{ color: isPatreonSource(matched) ? 'var(--accent-primary)' : 'var(--error)' }}
                  aria-label={`${getWatchText(matched).replace('Watch on ', `Watch “${matched.episode_title}” on `)} at ${matched.start_formatted} (opens in a new tab)`}
                  onClick={() => {
                    trackOpen({
                      podcast_id: matched.podcast_id,
                      episode_id: matched.episode_id || null,
                      chunk_id: matched.id || null,
                      source_site: matched.site || null,
                    });
                  }}
                >
                  <Play className="w-4 h-4" aria-hidden="true" />
                  <span>{getWatchText(matched)}</span>
                </a>
              )}
            </div>
          </div>
          <div className="card-secondary mb-2">
            <p className="text-body">{matched.text}</p>
          </div>
          <ChunkContextView
            chunks={data.chunks}
            matchedChunkId={chunkId}
            hasMoreBefore={data.hasMoreBefore}
            hasMoreAfter={data.hasMoreAfter}
            isLoading={loading}
            onLoadMore={handleLoadMore}
          />
          {failed && (
            <div role="alert" className="mt-2 flex flex-wrap items-center justify-center gap-3 text-sm" style={{ color: 'var(--text-muted)' }}>
              <span>Could not load more episode context.</span>
              <button type="button" onClick={() => void load(radius)} className="btn-secondary px-3 py-1.5 text-sm">
                Retry
              </button>
            </div>
          )}
        </>
      )}

      {data && !matched && (
        <p role="status" className="text-body py-2">
          This shared moment is no longer available.
        </p>
      )}
    </section>
  );
}
