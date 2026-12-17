import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  getYouTubeUrl,
  getWatchText,
  getWatchUrl,
  isPatreonSource,
  isRssSource,
} from './chunk-utils';

function makeStorage() {
  const map = new Map<string, string>();
  return {
    map,
    getItem: (key: string) => map.get(key) ?? null,
    setItem: (key: string, value: string) => map.set(key, String(value)),
    removeItem: (key: string) => map.delete(key),
    clear: () => map.clear(),
  };
}

function installBrowserMocks() {
  const storage = makeStorage();
  const cookies = new Map<string, string>();
  const documentMock = {
    get cookie() {
      return [...cookies.entries()].map(([k, v]) => `${k}=${v}`).join('; ');
    },
    set cookie(raw: string) {
      const pair = raw.split(';')[0];
      const idx = pair.indexOf('=');
      if (idx < 0) return;
      const name = pair.slice(0, idx).trim();
      const value = pair.slice(idx + 1);
      if (!value) cookies.delete(name);
      else cookies.set(name, value);
    },
  };
  vi.stubGlobal('window', { localStorage: storage });
  vi.stubGlobal('localStorage', storage);
  vi.stubGlobal('document', documentMock);
  return { storage, cookies, documentMock };
}

beforeEach(() => {
  vi.resetModules();
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('chunk watch URL helpers', () => {
  it('builds timestamped YouTube URLs', () => {
    expect(getYouTubeUrl('abc', 65.9)).toBe('https://www.youtube.com/watch?v=abc&t=65s');
  });

  it('handles Patreon, RSS, and YouTube sources', () => {
    expect(isPatreonSource({ site: 'patreon', video_id: '123' })).toBe(true);
    expect(isRssSource({ site: 'rss', video_id: '123' })).toBe(true);
    expect(getWatchUrl({ site: 'rss', video_id: '123' })).toBeNull();
    expect(getWatchText({ site: 'rss', video_id: '123' })).toBe('');
    expect(getWatchUrl({ site: 'patreon', video_id: '123' })).toBe('https://www.patreon.com/posts/123');
    expect(getWatchText({ site: 'patreon', video_id: '123' })).toBe('Watch on Patreon');
    expect(getWatchUrl({ site: 'youtube', video_id: 'abc', start_time: 12.7 })).toBe(
      'https://www.youtube.com/watch?v=abc&t=12s',
    );
    expect(getWatchText({ site: 'youtube', video_id: 'abc' })).toBe('Watch on YouTube');
  });
});

describe('preferences and saved chips (localStorage + legacy cookie migration)', () => {
  it('loads defaults, saves/loads preferences, and rejects invalid JSON', async () => {
    const { storage } = installBrowserMocks();
    const cookies = await import('./cookies');
    expect(cookies.getDefaultPreferences()).toEqual({ selectedPodcasts: ['pal'] });
    expect(cookies.loadUserPreferences()).toBeNull();

    cookies.saveUserPreferences({ selectedPodcasts: ['pal', 'joe-box'] });
    expect(cookies.loadUserPreferences()).toEqual({ selectedPodcasts: ['pal', 'joe-box'] });

    storage.setItem('palpal_preferences', '{bad json');
    expect(cookies.loadUserPreferences()).toBeNull();
    expect(storage.getItem('palpal_preferences')).toBeNull();

    storage.setItem('palpal_preferences', JSON.stringify({ selectedPodcasts: [1] }));
    expect(cookies.loadUserPreferences()).toBeNull();
  });

  it('migrates a valid legacy preferences cookie to localStorage and expires it', async () => {
    const { storage, cookies: jar } = installBrowserMocks();
    jar.set('palpal_preferences', JSON.stringify({ selectedPodcasts: ['joe-box'] }));
    const cookies = await import('./cookies');
    expect(cookies.loadUserPreferences()).toEqual({ selectedPodcasts: ['joe-box'] });
    expect(storage.getItem('palpal_preferences')).toBe(JSON.stringify({ selectedPodcasts: ['joe-box'] }));
    expect(jar.has('palpal_preferences')).toBe(false);
  });

  it('saves, deduplicates, notes, unsaves, and clears saved chunks', async () => {
    const { storage } = installBrowserMocks();
    const cookies = await import('./cookies');
    const base = {
      id: 'c1', text: 'hello', episode_title: 'Ep', video_id: 'v1',
      start_formatted: '00:01', podcast_name: 'PAL',
    };
    cookies.saveChunk(base);
    cookies.saveChunk({ ...base, id: 'c2', text: 'second' });
    cookies.saveChunk({ ...base, text: 'updated first' });
    const saved = cookies.getSavedChunks();
    expect(saved.map(c => c.id)).toEqual(['c1', 'c2']);
    expect(saved[0].text).toBe('updated first');
    expect(cookies.isChunkSaved('c1')).toBe(true);

    cookies.updateChunkNotes('c1', 'my note');
    expect(cookies.getChunkNotes('c1')).toBe('my note');
    cookies.deleteChunkNotes('c1');
    expect(cookies.getChunkNotes('c1')).toBe('');
    cookies.updateChunkNotes('c1', 'another note');
    expect(cookies.getChunkNotes('missing')).toBe('');

    cookies.unsaveChunk('c1');
    expect(cookies.getSavedChunks().map(c => c.id)).toEqual(['c2']);
    cookies.clearSavedChunks();
    expect(cookies.getSavedChunks()).toEqual([]);

    // malformed stored entries are dropped
    storage.setItem('palpal_saved_chunks', JSON.stringify([{ id: 'bad' }, { ...base, savedAt: 1 }]));
    expect(cookies.getSavedChunks().map(c => c.id)).toEqual(['c1']);
  });

  it('caps saved chunks at 100 most recent and reports evictions', async () => {
    installBrowserMocks();
    const cookies = await import('./cookies');
    const results = [];
    for (let i = 0; i < 105; i++) {
      results.push(cookies.saveChunk({
        id: `c-${i}`, text: 'x', episode_title: 'Ep', video_id: 'v',
        start_formatted: '00:00', podcast_name: 'PAL',
      }));
    }
    expect(cookies.getSavedChunks()).toHaveLength(100);
    expect(cookies.getSavedChunks()[0].id).toBe('c-104');
    expect(cookies.getSavedChunks().some(c => c.id === 'c-0')).toBe(false);
    expect(results[99]).toMatchObject({ stored: true, evicted: null });
    expect(results[100].stored).toBe(true);
    expect(results[100].evicted?.id).toBe('c-0');

    // Re-saving an existing chunk at the cap replaces it without evicting.
    const resave = cookies.saveChunk({
      id: 'c-50', text: 'updated', episode_title: 'Ep', video_id: 'v',
      start_formatted: '00:00', podcast_name: 'PAL',
    });
    expect(resave).toMatchObject({ stored: true, evicted: null });
    expect(cookies.getSavedChunks()).toHaveLength(100);
    expect(cookies.getSavedChunks().some(c => c.id === 'c-50')).toBe(true);
  });
});

describe('watchlist storage and import/export', () => {
  it('toggles, persists, and clears watched video ids', async () => {
    const { storage } = installBrowserMocks();
    const watchlist = await import('./watchlist');
    expect(watchlist.getWatchedVideoIds().size).toBe(0);
    expect(watchlist.toggleWatched('v1')).toBe(true);
    expect(watchlist.toggleWatched('v2')).toBe(true);
    expect(watchlist.getWatchedVideoIds().has('v1')).toBe(true);
    expect(JSON.parse(storage.getItem('palpal_watched_episodes')!)).toEqual(['v1', 'v2']);
    expect(watchlist.toggleWatched('v1')).toBe(false);
    watchlist.clearWatched();
    expect(watchlist.getWatchedVideoIds().size).toBe(0);
  });

  it('exports watched entries and imports rich/plain JSON', async () => {
    installBrowserMocks();
    const anchor = { href: '', download: '', click: vi.fn() };
    vi.stubGlobal('document', {
      cookie: '',
      createElement: vi.fn(() => anchor),
    });
    let exportedBlob: Blob | null = null;
    const createObjectURL = vi.fn((blob: Blob) => {
      exportedBlob = blob;
      return 'blob:test';
    });
    const revokeObjectURL = vi.fn();
    class MockURL extends URL {}
    MockURL.createObjectURL = createObjectURL;
    MockURL.revokeObjectURL = revokeObjectURL;
    vi.stubGlobal('URL', MockURL);

    const watchlist = await import('./watchlist');
    watchlist.toggleWatched('v1');
    watchlist.exportWatched([{ video_id: 'v1', title: 'Episode One' }]);
    expect(anchor.click).toHaveBeenCalledTimes(1);
    expect(anchor.download).toMatch(/^palpal-watched-\d{4}-\d{2}-\d{2}\.json$/);
    expect(revokeObjectURL).toHaveBeenCalledWith('blob:test');
    const exported = JSON.parse(await exportedBlob!.text());
    expect(exported).toMatchObject({
      version: 1,
      watched: [{ video_id: 'v1', title: 'Episode One' }],
    });

    class FakeFileReader {
      result: string | null = null;
      onload: ((event: { target: FakeFileReader }) => void) | null = null;
      onerror: (() => void) | null = null;
      readAsText(file: { textContent: string }) {
        this.result = file.textContent;
        queueMicrotask(() => this.onload?.({ target: this }));
      }
    }
    vi.stubGlobal('FileReader', FakeFileReader);

    const rich = await watchlist.importWatched({
      textContent: JSON.stringify({
        version: 1,
        watched: [{ video_id: 'v2' }, { video_id: '' }, { video_id: 3 }],
      }),
    } as unknown as File);
    expect(rich).toBe(1);
    expect(watchlist.getWatchedVideoIds().has('v2')).toBe(true);

    const plain = await watchlist.importWatched({
      textContent: JSON.stringify(['v2', 'v3', 7]),
    } as unknown as File);
    expect(plain).toBe(1);
    expect(watchlist.getWatchedVideoIds().has('v3')).toBe(true);

    await expect(watchlist.importWatched({
      textContent: JSON.stringify({ nope: true }),
    } as unknown as File)).rejects.toThrow('Unrecognised format');
  });
});

describe('analytics beacon opt-out and sending', () => {
  async function setup(overrides: { gpc?: boolean; dnt?: boolean; optout?: boolean; sendBeacon?: boolean } = {}) {
    const storage = makeStorage();
    if (overrides.optout) storage.setItem('palpal_analytics_optout', '1');
    vi.stubGlobal('window', { localStorage: storage });
    vi.stubGlobal('navigator', {
      globalPrivacyControl: Boolean(overrides.gpc),
      doNotTrack: overrides.dnt ? '1' : '0',
      sendBeacon: vi.fn(() => overrides.sendBeacon ?? true),
    });
    const fetchMock = vi.fn(async () => new Response(null, { status: 204 }));
    vi.stubGlobal('fetch', fetchMock);
    const analytics = await import('./analytics');
    return { analytics, fetchMock, storage };
  }

  it('sends search and open beacons when allowed', async () => {
    const { analytics, fetchMock } = await setup({ sendBeacon: true });
    expect(analytics.isAnalyticsOptedOut()).toBe(false);
    analytics.trackSearch({
      query: 'hello', result_count: 2, podcast_filter: null,
      top_podcast_ids: [], corrected: false,
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [path, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(path).toBe('/api/analytics/search');
    expect(init.method).toBe('POST');
    expect(init.keepalive).toBe(true);
    expect(JSON.parse(String(init.body))).toMatchObject({ query: 'hello', result_count: 2 });

    analytics.trackOpen({
      podcast_id: 'pal', episode_id: null, chunk_id: null, source_site: 'youtube',
    });
    expect(vi.mocked(navigator.sendBeacon)).toHaveBeenCalledWith(
      '/api/analytics/open',
      expect.any(Blob),
    );
    expect(fetchMock).toHaveBeenCalledTimes(1); // beacon succeeded, no fetch fallback
  });

  it('respects GPC, DNT, and localStorage opt-out', async () => {
    const gpc = await setup({ gpc: true });
    gpc.analytics.trackSearch({ query: 'x', result_count: 0, podcast_filter: null, top_podcast_ids: [], corrected: false });
    expect(gpc.fetchMock).not.toHaveBeenCalled();
    expect(gpc.analytics.isAnalyticsOptedOut()).toBe(true);

    vi.resetModules();
    const dnt = await setup({ dnt: true });
    dnt.analytics.trackSearch({ query: 'x', result_count: 0, podcast_filter: null, top_podcast_ids: [], corrected: false });
    expect(dnt.fetchMock).not.toHaveBeenCalled();

    vi.resetModules();
    const opted = await setup({ optout: true });
    opted.analytics.trackSearch({ query: 'x', result_count: 0, podcast_filter: null, top_podcast_ids: [], corrected: false });
    expect(opted.fetchMock).not.toHaveBeenCalled();
    opted.analytics.setAnalyticsOptOut(false);
    expect(opted.storage.getItem('palpal_analytics_optout')).toBeNull();
  });

  it('falls back to fetch when sendBeacon fails or is unavailable', async () => {
    const failed = await setup({ sendBeacon: false });
    failed.analytics.trackOpen({ podcast_id: 'pal', episode_id: null, chunk_id: null, source_site: null });
    expect(failed.fetchMock).toHaveBeenCalledTimes(1);

    vi.resetModules();
    vi.stubGlobal('window', { localStorage: makeStorage() });
    vi.stubGlobal('navigator', { doNotTrack: '0' });
    const fetchMock = vi.fn(async () => new Response(null, { status: 204 }));
    vi.stubGlobal('fetch', fetchMock);
    const analytics = await import('./analytics');
    analytics.trackOpen({ podcast_id: 'pal', episode_id: null, chunk_id: null, source_site: null });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});
