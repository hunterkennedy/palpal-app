import { z } from 'zod';

export const conductorChunkSchema = z.object({
  id: z.string().min(1),
  episode_id: z.string().min(1),
  chunk_index: z.number().int(),
  text: z.string(),
  start_time: z.number(),
  end_time: z.number(),
  duration: z.number(),
  start_formatted: z.string(),
  start_minutes: z.number(),
  word_count: z.number().int(),
  podcast_id: z.string(),
  podcast_name: z.string(),
  source_name: z.string(),
  site: z.string(),
  episode_title: z.string(),
  video_id: z.string(),
  publication_date: z.string().nullable(),
  rank: z.number().nullish().transform((v) => v ?? undefined),
  text_highlighted: z.string().nullish().transform((v) => v ?? undefined),
  title_highlighted: z.string().nullish().transform((v) => v ?? undefined),
});

export const conductorSearchResponseSchema = z.object({
  total: z.number().int().nonnegative(),
  page: z.number().int(),
  page_size: z.number().int(),
  results: z.array(conductorChunkSchema),
  corrected_query: z.string().nullish().transform((v) => v ?? undefined),
  relaxed: z.boolean().optional(),
});

export const conductorChunksResponseSchema = z.object({
  chunks: z.array(conductorChunkSchema),
  has_more_before: z.boolean(),
  has_more_after: z.boolean(),
});

const socialLinkSchema = z.object({
  site: z.string(),
  title: z.string(),
  link: z.string(),
  icon: z.string(),
  hoverColor: z.string(),
});

const socialSectionSchema = z.object({
  title: z.string(),
  // Conductor omits titleColor for sections using the default color.
  titleColor: z.string().nullish().transform((v) => v ?? ''),
  links: z.array(socialLinkSchema),
});

export const conductorPodcastSchema = z
  .object({
    id: z.string().min(1),
    display_name: z.string(),
    image: z.string().nullable(),
    has_icon: z.boolean(),
    social_sections: z.array(socialSectionSchema).nullable(),
    display_order: z.number(),
  })
  .passthrough();

export const conductorPodcastsResponseSchema = z.array(conductorPodcastSchema);

export const conductorHealthSchema = z.object({
  status: z.string().min(1),
});

export const conductorWhatsNewEntrySchema = z.object({
  id: z.number().int(),
  content: z.string(),
  posted_at: z.string(),
});

export const conductorWhatsNewResponseSchema = z.array(conductorWhatsNewEntrySchema);
