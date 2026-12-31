// @vitest-environment jsdom
import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import SearchResultCard from './SearchResultCard';
import type { SearchHit } from '@/types';

vi.mock('next/image', () => ({
  default: ({ alt, src }: { alt: string; src: string }) => (
    // eslint-disable-next-line @next/next/no-img-element
    <img alt={alt} src={src} />
  ),
}));

const baseHit: SearchHit = {
  id: '11111111-1111-1111-1111-111111111111',
  text: 'A plain transcript chunk about podcasts.',
  word_count: 7,
  podcast_id: 'pal',
  podcast_name: 'PAL Podcast',
  source_name: 'youtube',
  site: 'youtube',
  episode_id: 'ep-1',
  episode_title: 'Episode One',
  video_id: 'vid123',
  publication_date: null,
  start_time: 65,
  end_time: 125,
  duration: 60,
  chunk_index: 0,
  start_formatted: '1:05',
  end_formatted: '2:05',
  start_minutes: 1,
};

beforeEach(() => {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({
        chunks: [
          { ...baseHit, id: 'ctx-1', text: 'Earlier context' },
          { ...baseHit, id: baseHit.id, text: 'Matched context' },
        ],
        hasMoreBefore: true,
        hasMoreAfter: true,
      }),
    }),
  );
});

describe('SearchResultCard', () => {
  it('renders only safe <mark> highlighting from server snippets', () => {
    const hit: SearchHit = {
      ...baseHit,
      title_highlighted:
        'Episode <mark>One</mark><script>alert("xss")</script><img src=x onerror="alert(1)">',
      text_highlighted:
        'A <mark>podcast</mark> <b>chunk</b><a href="javascript:alert(1)">link</a>',
    };
    const { container } = render(
      <SearchResultCard
        hit={hit}
        groupKey="g"
        index={0}
        isSaved={false}
        onSaveToggle={vi.fn()}
      />,
    );

    const title = container.querySelector('h3');
    expect(title?.querySelector('mark')).toHaveTextContent('One');
    expect(title?.querySelector('script')).toBeNull();
    expect(title?.querySelector('img')).toBeNull();
    expect(title?.innerHTML).not.toContain('onerror');
    expect(title?.innerHTML).not.toContain('alert');

    const body = container.querySelector('#result-g-0-content');
    expect(body?.querySelector('mark')).toHaveTextContent('podcast');
    expect(body?.querySelector('b')).toBeNull();
    expect(body?.querySelector('a')).toBeNull();
    expect(body?.textContent).toContain('chunk');
  });

  it('falls back to the plain episode title and transcript text', () => {
    render(
      <SearchResultCard
        hit={baseHit}
        groupKey="g"
        index={0}
        isSaved={false}
        onSaveToggle={vi.fn()}
      />,
    );
    expect(screen.getByRole('heading', { name: 'Episode One' })).toBeInTheDocument();
    expect(
      screen.getByText('A plain transcript chunk about podcasts.'),
    ).toBeInTheDocument();
    const watch = screen.getByRole('link', { name: /Watch "Episode One" on YouTube/ });
    expect(watch).toHaveAttribute(
      'href',
      'https://www.youtube.com/watch?v=vid123&t=65s',
    );
  });

  it('toggles saving and calls onSaveToggle with the hit', async () => {
    const user = userEvent.setup();
    const onSaveToggle = vi.fn();
    const { rerender } = render(
      <SearchResultCard
        hit={baseHit}
        groupKey="g"
        index={0}
        isSaved={false}
        onSaveToggle={onSaveToggle}
      />,
    );

    await user.click(screen.getByRole('button', { name: 'Save this chunk' }));
    expect(onSaveToggle).toHaveBeenCalledTimes(1);
    expect(onSaveToggle.mock.calls[0][0]).toEqual(baseHit);

    rerender(
      <SearchResultCard
        hit={baseHit}
        groupKey="g"
        index={0}
        isSaved
        onSaveToggle={onSaveToggle}
      />,
    );
    expect(screen.getByRole('button', { name: 'Remove from saved' })).toBeInTheDocument();
    expect(screen.getByText('Saved')).toBeInTheDocument();
  });

  it('loads inline episode context and supports loading more', async () => {
    const user = userEvent.setup();
    render(
      <SearchResultCard
        hit={baseHit}
        groupKey="g"
        index={0}
        isSaved={false}
        onSaveToggle={vi.fn()}
      />,
    );

    const toggle = screen.getByRole('button', { name: 'Show episode context' });
    await user.click(toggle);

    await waitFor(() => {
      expect(screen.getByText('Matched context')).toBeInTheDocument();
    });
    expect(fetch).toHaveBeenCalledWith(
      `/api/chunks?chunkId=${encodeURIComponent(baseHit.id)}&radius=2`,
    );
    expect(screen.getByText('Earlier context')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Later in episode' }));
    await waitFor(() => {
      expect(fetch).toHaveBeenLastCalledWith(
        `/api/chunks?chunkId=${encodeURIComponent(baseHit.id)}&radius=4`,
      );
    });
  });

  it('shows visible feedback after copying a quote and sharing', async () => {
    const user = userEvent.setup();
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText },
      configurable: true,
    });
    render(
      <SearchResultCard
        hit={baseHit}
        groupKey="g"
        index={0}
        isSaved={false}
        onSaveToggle={vi.fn()}
      />,
    );

    await user.click(screen.getByRole('button', { name: 'Copy quote from “Episode One”' }));
    expect(screen.getByText('Copied!')).not.toHaveClass('invisible');
    expect(writeText).toHaveBeenCalledWith(
      expect.stringContaining('A plain transcript chunk about podcasts.'),
    );

    await user.click(screen.getByRole('button', { name: 'Copy link to “Episode One” at 1:05' }));
    expect(screen.getByText('Link copied!')).not.toHaveClass('invisible');
    expect(writeText).toHaveBeenLastCalledWith(expect.stringContaining('/?chunk='));
  });

  it('shows a retry path when context loading fails', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({ ok: false, json: async () => ({}) }),
    );
    const user = userEvent.setup();
    render(
      <SearchResultCard
        hit={baseHit}
        groupKey="g"
        index={0}
        isSaved={false}
        onSaveToggle={vi.fn()}
      />,
    );

    await user.click(screen.getByRole('button', { name: 'Show episode context' }));
    expect(await screen.findByText('Could not load episode context.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument();
  });
});
