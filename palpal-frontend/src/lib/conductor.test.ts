import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  checkHealth,
  getChunks,
  getEpisodes,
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

describe('conductor server client', () => {
  it('builds search query params and forwards client IP', async () => {
    vi.mocked(fetch).mockResolvedValue(jsonResponse({
      total: 1, page: 2, page_size: 5, results: [{ id: 'c1' }], corrected_query: 'fixed',
    }));
    const data = await searchChunks({
      q: 'hello world',
      podcast_id: 'pal',
      page: 2,
      page_size: 5,
      date_from: '2026-01-01',
      date_to: '2026-12-31',
    }, '203.0.113.9');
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
    expect(init.headers).toEqual({ 'X-Forwarded-For': '203.0.113.9' });
    expect(init.next).toEqual({ revalidate: 300 });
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
    vi.mocked(fetch).mockResolvedValue(jsonResponse({ chunks: [{ id: 'c1' }], has_more_before: true, has_more_after: false }));
    const data = await getChunks('chunk-1', 3);
    expect(data.has_more_before).toBe(true);
    const url = new URL(vi.mocked(fetch).mock.calls[0][0] as string);
    expect(url.pathname).toBe('/chunks');
    expect(url.searchParams.get('chunk_id')).toBe('chunk-1');
    expect(url.searchParams.get('radius')).toBe('3');

    vi.mocked(fetch).mockResolvedValue(new Response('', { status: 500 }));
    await expect(getChunks('chunk-1', 3)).rejects.toThrow('/chunks error: 500');
  });

  it('maps only allowlisted public episode fields', async () => {
    vi.mocked(fetch).mockResolvedValue(jsonResponse([
      {
        id: 'e1', video_id: 'v1', title: 'Episode', publication_date: '2026-01-02',
        podcast_id: 'pal', podcast_name: 'PAL', site: 'youtube', duration_seconds: 42,
        youtube_url: 'https://youtube.com/watch?v=v1',
        status: 'processed', blacklisted: false, source_name: 'secret-source',
        error_message: 'secret error', created_at: '2026-01-01',
      },
    ]));
    const episodes = await getEpisodes();
    expect(episodes).toEqual([{
      id: 'e1', video_id: 'v1', title: 'Episode', publication_date: '2026-01-02',
      podcast_id: 'pal', podcast_name: 'PAL', site: 'youtube', duration_seconds: 42,
      youtube_url: 'https://youtube.com/watch?v=v1',
    }]);

    vi.mocked(fetch).mockResolvedValue(jsonResponse({ not: 'an array' }));
    expect(await getEpisodes()).toEqual([]);

    vi.mocked(fetch).mockResolvedValue(new Response('', { status: 500 }));
    await expect(getEpisodes()).rejects.toThrow('/episodes error: 500');
  });

  it('fetches podcasts, whats-new, and health, handling failures', async () => {
    vi.mocked(fetch).mockResolvedValue(jsonResponse([{ id: 'pal', display_name: 'PAL' }]));
    expect(await getPodcasts()).toEqual([{ id: 'pal', display_name: 'PAL' }]);
    expect(new URL(vi.mocked(fetch).mock.calls[0][0] as string).pathname).toBe('/podcasts');

    vi.mocked(fetch).mockResolvedValue(jsonResponse([{ id: 1, content: 'hi', posted_at: '2026-01-01' }]));
    expect(await getWhatsNew()).toHaveLength(1);

    vi.mocked(fetch).mockResolvedValue(new Response('', { status: 503 }));
    expect(await getWhatsNew()).toEqual([]);

    vi.mocked(fetch).mockRejectedValue(new Error('network'));
    expect(await getWhatsNew()).toEqual([]);

    vi.mocked(fetch).mockResolvedValue(jsonResponse({ status: 'ok' }));
    expect(await checkHealth()).toEqual({ status: 'ok' });

    vi.mocked(fetch).mockResolvedValue(new Response('', { status: 502 }));
    await expect(checkHealth()).rejects.toThrow('/health error: 502');
  });
});
