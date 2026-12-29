import { revalidateTag } from 'next/cache';

/**
 * Cache tags used on conductor-backed fetches. Admin mutations revalidate
 * these tags immediately ({ expire: 0 }) so public podcast/search/chunk data
 * refreshes without waiting for the fetch TTL.
 *
 * Note: external CDN caches cannot be purged by revalidateTag; the public API
 * routes bound residual stale-while-revalidate staleness with shorter
 * s-maxage/stale-while-revalidate values.
 */
export const CACHE_TAGS = {
  podcasts: 'podcasts',
  search: 'search',
  chunks: 'chunks',
  placeholders: 'placeholders',
  whatsNew: 'whats-new',
} as const;

export type CacheTag = (typeof CACHE_TAGS)[keyof typeof CACHE_TAGS];

const ALL_PUBLIC_TAGS: readonly CacheTag[] = [
  CACHE_TAGS.podcasts,
  CACHE_TAGS.search,
  CACHE_TAGS.chunks,
  CACHE_TAGS.placeholders,
  CACHE_TAGS.whatsNew,
];

const READ_METHODS = new Set(['GET', 'HEAD', 'OPTIONS']);

/**
 * Map an admin proxy path (segments after `/api/admin/`) and HTTP method to
 * the public cache tags that mutation can affect. Admin-only reads and
 * admin-only state (attention inbox, analytics deletes) map to no public tags.
 */
export function tagsForAdminMutation(path: readonly string[], method: string): CacheTag[] {
  if (READ_METHODS.has(method.toUpperCase())) return [];
  const root = path[0];
  if (!root) return [];

  switch (root) {
    case 'podcasts':
    case 'sources':
      return [CACHE_TAGS.podcasts, CACHE_TAGS.search, CACHE_TAGS.chunks];
    case 'episodes':
    case 'discover':
    case 'jobs':
      return [CACHE_TAGS.search, CACHE_TAGS.chunks];
    case 'search-placeholders':
      return [CACHE_TAGS.placeholders];
    case 'whats-new':
      return [CACHE_TAGS.whatsNew];
    case 'audit':
      // Undo can restore any prior admin mutation.
      return [...ALL_PUBLIC_TAGS];
    case 'attention':
    case 'analytics':
    case 'pipeline-settings':
    case 'scheduler':
    default:
      return [];
  }
}

function isMissingRequestScope(error: unknown): boolean {
  const message = error instanceof Error ? error.message : String(error);
  return (
    message.includes('static generation store missing') ||
    message.includes('outside a request scope')
  );
}

/** Revalidate tags in the current Next.js cache context. Never throws. */
export function invalidateCacheTags(tags: readonly CacheTag[]): void {
  for (const tag of tags) {
    try {
      revalidateTag(tag, { expire: 0 });
    } catch (error) {
      // Route handlers always run inside a request scope; unit tests and
      // scripts may not. Never fail the mutation because cache invalidation
      // was unavailable.
      if (!isMissingRequestScope(error)) {
        console.warn(
          `Failed to revalidate cache tag "${tag}"`,
          error instanceof Error ? error.message : error,
        );
      }
    }
  }
}
