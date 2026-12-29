import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  checkHealth,
  getChunks,
  getPodcasts,
  getWhatsNew,
  searchChunks,
} from './conductor';

const ORIGINAL_ENV = { ...process.env };

beforeEach(() => {
  process.env.CONDUCTOR_URL = 'http://conductor.test';
  vi.stubGlobal('fetch', vi.fn());
});

afterEach(() => {
  vi.unstubAllGlobals();
  process.env = { ...ORIGINAL_ENV };
});

function jsonResponse(body: unknown, init: ResponseInit = {}) {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { 'Content-Type': 'application/json' },
    ...init,
  });
}

function chunk(id = 'c1') {
  return {
    id,
    episode_id: 'e1',
    chunk_index: 0,
    text: 'hello world',
    start_time: 1,
    end_time: 2,
    duration: 1,
    start_formatted: '00:01',
    start_minutes: 1 / 60,
    word_count: 2,
    podcast_id: 'pal',
    podcast_name: 'PAL',
    source_name: 'Source',
    site: 'youtube',
    episode_title: 'Episode',
    video_id: 'vid',
    publication_date: '2026-01-01',
  };
}

describe('conductor server client', () => {
  it('builds search query params without per-client forwarding headers', async () => {
    vi.mocked(fetch).mockResolvedValue(jsonResponse({
      total: 1, page: 2, page_size: 5, results: [chunk()], corrected_query: 'fixed',
    }));
    const data = await searchChunks({
      q: 'hello world',
      podcast_id: 'pal',
      page: 2,
      page_size: 5,
      date_from: '2026-01-01',
      date_to: '2026-12-31',
    });
    expect(data.total).toBe(1);
    expect(data.corrected_query).toBe('fixed');
    const [url, init] = vi.mocked(fetch).mock.calls[0] as [string, RequestInit];
    const parsed = new URL(url);
    expect(parsed.origin + parsed.pathname).toBe('http://conductor.test/search');
    expect(parsed.searchParams.get('q')).toBe('hello world');
    expect(parsed.searchParams.get('podcast_id')).toBe('pal');
    expect(parsed.searchParams.get('page')).toBe('2');
    expect(parsed.searchParams.get('page_size')).toBe('5');
    expect(parsed.searchParams.get('date_from')).toBe('2026-01-01');
    expect(parsed.searchParams.get('date_to')).toBe('2026-12-31');
    expect(init.headers).toBeUndefined();
    expect(init.next).toEqual({ revalidate: 300, tags: ['search'] });
  });

  it('omits optional search params and surfaces HTTP errors', async () => {
    vi.mocked(fetch).mockResolvedValue(jsonResponse({ total: 0, page: 1, page_size: 20, results: [] }));
    await searchChunks({ q: 'hello' });
    const url = new URL(vi.mocked(fetch).mock.calls[0][0] as string);
    expect(url.searchParams.has('podcast_id')).toBe(false);
    expect(url.searchParams.has('page')).toBe(false);

    vi.mocked(fetch).mockResolvedValue(new Response('bad', { status: 503 }));
    await expect(searchChunks({ q: 'hello' })).rejects.toThrow('/search error: 503');
  });

  it('fetches chunk context with radius', async () => {
    vi.mocked(fetch).mockResolvedValue(jsonResponse({ chunks: [chunk()], has_more_before: true, has_more_after: false }));
    const data = await getChunks('chunk-1', 3);
    expect(data.has_more_before).toBe(true);
    const url = new URL(vi.mocked(fetch).mock.calls[0][0] as string);
    expect(url.pathname).toBe('/chunks');
    expect(url.searchParams.get('chunk_id')).toBe('chunk-1');
    expect(url.searchParams.get('radius')).toBe('3');
    expect((vi.mocked(fetch).mock.calls[0][1] as RequestInit).next).toEqual({
      revalidate: 3600,
      tags: ['chunks'],
    });

    vi.mocked(fetch).mockResolvedValue(new Response('', { status: 500 }));
    await expect(getChunks('chunk-1', 3)).rejects.toThrow('/chunks error: 500');
  });

  it('fetches podcasts and health, handling failures', async () => {
    const pod = {
      id: 'pal', display_name: 'PAL', image: null, has_icon: false,
      social_sections: null, display_order: 0,
    };
    vi.mocked(fetch).mockResolvedValue(jsonResponse([pod]));
    expect(await getPodcasts()).toEqual([pod]);
    expect(new URL(vi.mocked(fetch).mock.calls[0][0] as string).pathname).toBe('/podcasts');
    expect((vi.mocked(fetch).mock.calls[0][1] as RequestInit).next).toEqual({
      revalidate: 3600,
      tags: ['podcasts'],
    });

    vi.mocked(fetch).mockResolvedValue(jsonResponse({ status: 'ok' }));
    expect(await checkHealth()).toEqual({ status: 'ok' });

    vi.mocked(fetch).mockResolvedValue(new Response('', { status: 502 }));
    await expect(checkHealth()).rejects.toThrow('/health error: 502');
  });

  it('fetches whats-new entries and handles failures', async () => {
    vi.mocked(fetch).mockResolvedValue(jsonResponse([
      { id: 1, content: 'hello', posted_at: '2026-01-01T00:00:00+00:00' },
    ]));
    const entries = await getWhatsNew();
    expect(entries).toHaveLength(1);
    const [url, init] = vi.mocked(fetch).mock.calls[0] as [string, RequestInit];
    expect(new URL(url).pathname).toBe('/whats-new');
    expect(init.next).toEqual({ revalidate: 60, tags: ['whats-new'] });

    vi.mocked(fetch).mockResolvedValue(new Response('', { status: 503 }));
    expect(await getWhatsNew()).toEqual([]);

    vi.mocked(fetch).mockResolvedValue(jsonResponse({ not: 'an array' }));
    expect(await getWhatsNew()).toEqual([]);

    vi.mocked(fetch).mockRejectedValue(new Error('network'));
    expect(await getWhatsNew()).toEqual([]);
  });

  it('rejects malformed upstream response shapes', async () => {
    vi.mocked(fetch).mockResolvedValue(jsonResponse({ total: 1, results: [{ id: 'missing-fields' }] }));
    await expect(searchChunks({ q: 'x' })).rejects.toThrow('invalid response');

    vi.mocked(fetch).mockResolvedValue(jsonResponse({ chunks: 'not-an-array' }));
    await expect(getChunks('chunk-1', 1)).rejects.toThrow('invalid response');

    vi.mocked(fetch).mockResolvedValue(jsonResponse({ id: 'pal' }));
    await expect(getPodcasts()).rejects.toThrow('invalid response');

    vi.mocked(fetch).mockResolvedValue(jsonResponse({}));
    await expect(checkHealth()).rejects.toThrow('invalid response');
  });
});
