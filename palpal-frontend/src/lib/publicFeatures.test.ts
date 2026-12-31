import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { isValidIsoDate, validateCustomDateRange } from './dateRange';
import {
  addRecentSearch,
  clearRecentSearches,
  getRecentSearches,
  MAX_RECENT_SEARCHES,
  removeRecentSearch,
} from './recentSearches';
import {
  buildChunkShareUrl,
  buildReportProblemMailto,
  formatQuoteText,
  savedChunksToJson,
  savedChunksToMarkdown,
} from './share';
import { formatRelativeDate, formatShortDate } from './format';

function makeStorage() {
  const map = new Map<string, string>();
  return {
    getItem: (key: string) => map.get(key) ?? null,
    setItem: (key: string, value: string) => map.set(key, String(value)),
    removeItem: (key: string) => map.delete(key),
  };
}

beforeEach(() => {
  vi.stubGlobal('window', { localStorage: makeStorage() });
  vi.stubGlobal('localStorage', window.localStorage);
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('date range validation', () => {
  it('accepts real ISO dates and rejects impossible ones', () => {
    expect(isValidIsoDate('2026-02-28')).toBe(true);
    expect(isValidIsoDate('2026-02-30')).toBe(false);
    expect(isValidIsoDate('2026-2-3')).toBe(false);
    expect(isValidIsoDate('')).toBe(false);
  });

  it('requires both dates and an ordered range', () => {
    expect(validateCustomDateRange('', '')).toMatch(/both a start date and an end date/);
    expect(validateCustomDateRange('2026-01-01', '')).toMatch(/end date/);
    expect(validateCustomDateRange('', '2026-01-01')).toMatch(/start date/);
    expect(validateCustomDateRange('2026-02-10', '2026-02-01')).toMatch(/on or before/);
    expect(validateCustomDateRange('2026-01-01', '2026-01-31')).toBeNull();
  });
});

describe('recent searches', () => {
  it('stores newest-first, deduplicates case-insensitively, and caps the list', () => {
    addRecentSearch('first query');
    addRecentSearch('SECOND');
    addRecentSearch('first query');
    expect(getRecentSearches()).toEqual(['first query', 'SECOND']);

    for (let i = 0; i < MAX_RECENT_SEARCHES + 5; i++) {
      addRecentSearch(`query ${i}`);
    }
    const searches = getRecentSearches();
    expect(searches).toHaveLength(MAX_RECENT_SEARCHES);
    expect(searches[0]).toBe(`query ${MAX_RECENT_SEARCHES + 4}`);
  });

  it('removes individual queries and clears all', () => {
    addRecentSearch('alpha');
    addRecentSearch('beta');
    expect(removeRecentSearch('ALPHA')).toEqual(['beta']);
    expect(clearRecentSearches()).toEqual([]);
    expect(getRecentSearches()).toEqual([]);
  });
});

describe('sharing helpers', () => {
  it('formats attributed quotes and chunk links', () => {
    expect(formatQuoteText({
      text: 'A transcript line.',
      episodeTitle: 'Episode One',
      podcastName: 'PAL',
      startFormatted: '1:05',
      url: 'https://palpal.app/?chunk=abc',
    })).toBe(
      'A transcript line.\n\n— Episode One · PAL · at 1:05\nhttps://palpal.app/?chunk=abc',
    );
    expect(buildChunkShareUrl('chunk-id', 'https://palpal.app')).toBe(
      'https://palpal.app/?chunk=chunk-id',
    );
  });

  it('builds a prefilled report mailto link', () => {
    const href = buildReportProblemMailto({
      query: 'marshmallows',
      episodeTitle: 'Episode One',
      podcastName: 'PAL',
      startFormatted: '1:05',
      chunkId: 'abc',
      pageUrl: 'https://palpal.app/?chunk=abc',
    });
    expect(href).toMatch(/^mailto:contact@palpal\.app\?subject=/);
    expect(decodeURIComponent(href)).toContain('Search query: marshmallows');
    expect(decodeURIComponent(href)).toContain('Chunk ID: abc');
  });

  it('exports saved clips as JSON and Markdown', () => {
    const chunks = [{
      id: 'c1',
      text: 'Saved quote',
      episode_title: 'Episode One',
      video_id: 'vid',
      start_formatted: '1:05',
      end_formatted: '2:05',
      podcast_name: 'PAL',
      savedAt: 1,
    }];
    const json = JSON.parse(savedChunksToJson(chunks));
    expect(json.count).toBe(1);
    expect(json.chunks[0].id).toBe('c1');
    const markdown = savedChunksToMarkdown([
      { ...chunks[0], video_id: 'vid', podcast_name: 'PAL' },
    ]);
    expect(markdown).toContain('# palpal saved clips');
    expect(markdown).toContain('## Episode One');
    expect(markdown).toContain('> Saved quote');
    expect(markdown).toContain('?chunk=c1');
  });
});

describe('date formatting', () => {
  it('uses local calendar days for relative dates and avoids UTC shifts for date-only values', () => {
    const now = new Date(2026, 11, 31, 12, 0, 0);
    expect(formatRelativeDate(new Date(2026, 11, 31, 0, 5), now)).toBe('Today');
    expect(formatRelativeDate(new Date(2026, 11, 30, 23, 55), now)).toBe('Yesterday');
    expect(formatRelativeDate(new Date(2026, 11, 20), now)).toBe('1 week ago');
    expect(formatShortDate('2026-01-01')).toContain('2026');
    expect(formatShortDate('2026-01-01')).toContain('Jan');
  });
});
