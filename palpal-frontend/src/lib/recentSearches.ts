/**
 * Recent search queries, stored only in this browser. This is intentionally
 * local-only: no query text is sent anywhere for this feature.
 */

const RECENT_SEARCHES_KEY = 'palpal_recent_searches';
export const MAX_RECENT_SEARCHES = 8;
const MAX_QUERY_LENGTH = 200;

function sanitize(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  const seen = new Set<string>();
  const result: string[] = [];
  for (const item of value) {
    if (typeof item !== 'string') continue;
    const trimmed = item.trim();
    if (!trimmed || trimmed.length > MAX_QUERY_LENGTH) continue;
    const key = trimmed.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    result.push(trimmed);
    if (result.length >= MAX_RECENT_SEARCHES) break;
  }
  return result;
}

export function getRecentSearches(): string[] {
  if (typeof window === 'undefined') return [];
  try {
    const raw = window.localStorage.getItem(RECENT_SEARCHES_KEY);
    if (!raw) return [];
    return sanitize(JSON.parse(raw));
  } catch {
    return [];
  }
}

function writeRecentSearches(searches: string[]): void {
  if (typeof window === 'undefined') return;
  try {
    if (searches.length === 0) {
      window.localStorage.removeItem(RECENT_SEARCHES_KEY);
    } else {
      window.localStorage.setItem(RECENT_SEARCHES_KEY, JSON.stringify(searches));
    }
  } catch {
    // Private mode or blocked storage: recent searches simply stay unavailable.
  }
}

export function addRecentSearch(query: string): string[] {
  const trimmed = query.trim();
  if (!trimmed || trimmed.length > MAX_QUERY_LENGTH) return getRecentSearches();
  const existing = getRecentSearches();
  const next = sanitize([
    trimmed,
    ...existing.filter((item) => item.toLowerCase() !== trimmed.toLowerCase()),
  ]);
  writeRecentSearches(next);
  return next;
}

export function removeRecentSearch(query: string): string[] {
  const key = query.trim().toLowerCase();
  const next = getRecentSearches().filter((item) => item.toLowerCase() !== key);
  writeRecentSearches(next);
  return next;
}

export function clearRecentSearches(): string[] {
  writeRecentSearches([]);
  return [];
}
