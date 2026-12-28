// @vitest-environment jsdom
import React from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import ChunkContextView from './ChunkContextView';
import type { ConductorChunk } from '@/lib/conductor';

function makeChunk(overrides: Partial<ConductorChunk> = {}): ConductorChunk {
  return {
    id: 'chunk-1',
    episode_id: 'ep-1',
    chunk_index: 0,
    text: 'Chunk text',
    start_time: 60,
    end_time: 120,
    duration: 60,
    start_formatted: '1:00',
    start_minutes: 1,
    word_count: 2,
    podcast_id: 'pal',
    podcast_name: 'PAL Podcast',
    source_name: 'youtube',
    site: 'youtube',
    episode_title: 'Episode One',
    video_id: 'vid123',
    publication_date: null,
    ...overrides,
  };
}

describe('ChunkContextView', () => {
  it('renders chunks, matched state, and both load-more controls', async () => {
    const user = userEvent.setup();
    const onLoadMore = vi.fn();
    const chunks = [
      makeChunk({ id: 'before', text: 'Before the hit', site: 'rss' }),
      makeChunk({ id: 'hit', text: 'Matched chunk' }),
      makeChunk({ id: 'after', text: 'After the hit' }),
    ];
    render(
      <ChunkContextView
        chunks={chunks}
        matchedChunkId="hit"
        hasMoreBefore
        hasMoreAfter
        isLoading={false}
        onLoadMore={onLoadMore}
      />,
    );

    expect(screen.getByText('Before the hit')).toBeInTheDocument();
    const matched = screen.getByText('Matched chunk').closest('div.rounded-lg');
    expect(matched).toHaveClass('border-l-2');
    expect(matched).toHaveAttribute('style', expect.stringContaining('--accent-primary'));

    // YouTube chunks link out; RSS chunks deliberately have no watch link.
    const links = screen.getAllByRole('link');
    expect(links).toHaveLength(2);
    expect(links[0]).toHaveAttribute(
      'href',
      'https://www.youtube.com/watch?v=vid123&t=60s',
    );

    const earlier = screen.getByRole('button', { name: 'Earlier in episode' });
    const later = screen.getByRole('button', { name: 'Later in episode' });
    await user.click(earlier);
    await user.click(later);
    expect(onLoadMore).toHaveBeenCalledTimes(2);
  });

  it('disables load-more controls while loading and hides unavailable directions', () => {
    render(
      <ChunkContextView
        chunks={[makeChunk()]}
        matchedChunkId="chunk-1"
        hasMoreBefore={false}
        hasMoreAfter
        isLoading
        onLoadMore={vi.fn()}
      />,
    );

    expect(
      screen.queryByRole('button', { name: 'Earlier in episode' }),
    ).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Later in episode' })).toBeDisabled();
  });

  it('uses Patreon watch URLs for Patreon chunks', () => {
    render(
      <ChunkContextView
        chunks={[makeChunk({ site: 'patreon', video_id: 'post-42' })]}
        matchedChunkId="none"
        hasMoreBefore={false}
        hasMoreAfter={false}
        isLoading={false}
        onLoadMore={vi.fn()}
      />,
    );
    expect(screen.getByRole('link')).toHaveAttribute(
      'href',
      'https://www.patreon.com/posts/post-42',
    );
  });
});
