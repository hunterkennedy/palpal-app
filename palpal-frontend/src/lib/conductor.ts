import 'server-only';
import { CACHE_TAGS } from '@/lib/cacheTags';
import {
  conductorChunksResponseSchema,
  conductorHealthSchema,
  conductorPodcastsResponseSchema,
  conductorSearchResponseSchema,
  conductorWhatsNewResponseSchema,
} from '@/lib/conductorSchemas';

/**
 * Server-side fetch wrapper for palpal-conductor API.
 * Uses CONDUCTOR_URL (runtime env, no NEXT_PUBLIC_ prefix).
 */

function getConductorUrl(): string {
  const url = process.env.CONDUCTOR_URL;
  if (!url) throw new Error('CONDUCTOR_URL environment variable is not set');
  return url;
}

export interface ConductorSearchParams {
  q: string;
  podcast_id?: string;
  page?: number;
  page_size?: number;
  date_from?: string;
  date_to?: string;
}

export interface ConductorSearchResponse {
  total: number;
  page: number;
  page_size: number;
  results: ConductorChunk[];
  corrected_query?: string;
  relaxed?: boolean;
}

export interface ConductorChunk {
  id: string;
  episode_id: string;
  chunk_index: number;
  text: string;
  start_time: number;
  end_time: number;
  duration: number;
  start_formatted: string;
  start_minutes: number;
  word_count: number;
  podcast_id: string;
  podcast_name: string;
  source_name: string;
  site: string;
  episode_title: string;
  video_id: string;
  publication_date: string | null;
  rank?: number;
  text_highlighted?: string;
  title_highlighted?: string;
}

export async function searchChunks(params: ConductorSearchParams): Promise<ConductorSearchResponse> {
  const qs = new URLSearchParams();
  qs.set('q', params.q);
  if (params.podcast_id) qs.set('podcast_id', params.podcast_id);
  if (params.page != null) qs.set('page', String(params.page));
  if (params.page_size != null) qs.set('page_size', String(params.page_size));
  if (params.date_from) qs.set('date_from', params.date_from);
  if (params.date_to) qs.set('date_to', params.date_to);

  // Do not forward per-client headers: this response is shared/cached across
  // clients, and conductor /search does not consume X-Forwarded-For.
  const res = await fetch(`${getConductorUrl()}/search?${qs.toString()}`, {
    next: { revalidate: 300, tags: [CACHE_TAGS.search] },
    signal: AbortSignal.timeout(8000),
  });
  if (!res.ok) {
    throw new Error(`Conductor /search error: ${res.status}`);
  }
  const parsed = conductorSearchResponseSchema.safeParse(await res.json());
  if (!parsed.success) throw new Error('Conductor /search returned an invalid response');
  return parsed.data;
}

export interface ConductorChunksResponse {
  chunks: ConductorChunk[];
  has_more_before: boolean;
  has_more_after: boolean;
}

export async function getChunks(chunkId: string, radius: number): Promise<ConductorChunksResponse> {
  const qs = new URLSearchParams({ chunk_id: chunkId, radius: String(radius) });
  const res = await fetch(`${getConductorUrl()}/chunks?${qs.toString()}`, {
    next: { revalidate: 3600, tags: [CACHE_TAGS.chunks] },
    signal: AbortSignal.timeout(8000),
  });
  if (!res.ok) {
    throw new Error(`Conductor /chunks error: ${res.status}`);
  }
  const parsed = conductorChunksResponseSchema.safeParse(await res.json());
  if (!parsed.success) throw new Error('Conductor /chunks returned an invalid response');
  return parsed.data;
}

export async function checkHealth(): Promise<{ status: string }> {
  const res = await fetch(`${getConductorUrl()}/health`, { signal: AbortSignal.timeout(5000) });
  if (!res.ok) {
    throw new Error(`Conductor /health error: ${res.status}`);
  }
  const parsed = conductorHealthSchema.safeParse(await res.json());
  if (!parsed.success) throw new Error('Conductor /health returned an invalid response');
  return parsed.data;
}

export interface ConductorPodcast {
  id: string;
  display_name: string;
  image: string | null;
  has_icon: boolean;
  social_sections: Array<{
    title: string;
    titleColor: string;
    links: Array<{ site: string; title: string; link: string; icon: string; hoverColor: string }>;
  }> | null;
  display_order: number;
}

export async function getPodcasts(): Promise<ConductorPodcast[]> {
  const res = await fetch(`${getConductorUrl()}/podcasts`, {
    next: { revalidate: 3600, tags: [CACHE_TAGS.podcasts] },
    signal: AbortSignal.timeout(8000),
  });
  if (!res.ok) throw new Error(`Conductor /podcasts error: ${res.status}`);
  const parsed = conductorPodcastsResponseSchema.safeParse(await res.json());
  if (!parsed.success) throw new Error('Conductor /podcasts returned an invalid response');
  return parsed.data;
}

export interface WhatsNewEntry {
  id: number;
  content: string;
  posted_at: string;
}

export async function getWhatsNew(): Promise<WhatsNewEntry[]> {
  try {
    const res = await fetch(`${getConductorUrl()}/whats-new`, {
      next: { revalidate: 60, tags: [CACHE_TAGS.whatsNew] },
      signal: AbortSignal.timeout(5000),
    });
    if (!res.ok) return [];
    const parsed = conductorWhatsNewResponseSchema.safeParse(await res.json());
    return parsed.success ? parsed.data : [];
  } catch {
    return [];
  }
}
