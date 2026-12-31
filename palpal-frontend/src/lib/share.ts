import type { SavedChunk } from '@/lib/cookies';

export const CONTACT_EMAIL = process.env.NEXT_PUBLIC_CONTACT_EMAIL ?? 'contact@palpal.app';

export interface QuoteParts {
  text: string;
  episodeTitle: string;
  podcastName?: string;
  startFormatted?: string;
  url?: string;
}

export function formatQuoteText(parts: QuoteParts): string {
  const quote = parts.text.trim();
  const attribution = [
    parts.episodeTitle.trim(),
    parts.podcastName?.trim(),
    parts.startFormatted ? `at ${parts.startFormatted}` : '',
  ]
    .filter(Boolean)
    .join(' · ');
  return `${quote}\n\n— ${attribution}${parts.url ? `\n${parts.url}` : ''}`;
}

export function buildChunkShareUrl(chunkId: string, origin?: string): string {
  const base = origin ?? (typeof window !== 'undefined' ? window.location?.origin ?? '' : '');
  return `${base}/?chunk=${encodeURIComponent(chunkId)}`;
}

export function buildReportProblemMailto(input: {
  query?: string;
  episodeTitle: string;
  podcastName?: string;
  startFormatted?: string;
  chunkId?: string;
  pageUrl?: string;
}): string {
  const subject = `Problem with a search result: ${input.episodeTitle}`;
  const body = [
    'Hi, I found a problem with this search result:',
    '',
    `Episode: ${input.episodeTitle}`,
    input.podcastName ? `Podcast: ${input.podcastName}` : '',
    input.startFormatted ? `Timestamp: ${input.startFormatted}` : '',
    input.query ? `Search query: ${input.query}` : '',
    input.chunkId ? `Chunk ID: ${input.chunkId}` : '',
    input.pageUrl ? `Page: ${input.pageUrl}` : '',
    '',
    'What seems wrong? (wrong timestamp, transcript error, bad match, etc.)',
    '',
  ]
    .filter((line, index, lines) => line !== '' || lines[index - 1] !== '')
    .join('\n');

  return `mailto:${CONTACT_EMAIL}?subject=${encodeURIComponent(subject)}&body=${encodeURIComponent(body)}`;
}

/** Copy text with a fallback for browsers where the async clipboard API is unavailable. */
export async function copyText(text: string): Promise<boolean> {
  try {
    if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // Fall through to the legacy path below.
  }

  if (typeof document === 'undefined') return false;
  try {
    const textarea = document.createElement('textarea');
    textarea.value = text;
    textarea.setAttribute('readonly', '');
    textarea.style.position = 'fixed';
    textarea.style.opacity = '0';
    textarea.style.pointerEvents = 'none';
    document.body.appendChild(textarea);
    textarea.select();
    const copied = document.execCommand('copy');
    document.body.removeChild(textarea);
    return copied;
  } catch {
    return false;
  }
}

export function downloadTextFile(filename: string, content: string, mimeType: string): void {
  if (typeof document === 'undefined') return;
  const blob = new Blob([content], { type: mimeType });
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  URL.revokeObjectURL(url);
}

export function savedChunksToJson(chunks: SavedChunk[]): string {
  return JSON.stringify(
    {
      exportedAt: new Date().toISOString(),
      count: chunks.length,
      chunks,
    },
    null,
    2,
  );
}

export function savedChunksToMarkdown(chunks: SavedChunk[]): string {
  const lines = [
    '# palpal saved clips',
    '',
    `Exported ${new Date().toISOString()} · ${chunks.length} clip${chunks.length === 1 ? '' : 's'}`,
    '',
  ];

  for (const chunk of chunks) {
    lines.push(`## ${chunk.episode_title}`);
    lines.push('');
    const meta = [
      chunk.podcast_name,
      chunk.start_formatted + (chunk.end_formatted ? `–${chunk.end_formatted}` : ''),
    ]
      .filter(Boolean)
      .join(' · ');
    lines.push(`_${meta}_`);
    lines.push('');
    lines.push(`> ${chunk.text.replace(/\n/g, '\n> ')}`);
    lines.push('');
    if (chunk.id) {
      lines.push(`[Permalink](${buildChunkShareUrl(chunk.id)})`);
      lines.push('');
    }
  }

  return lines.join('\n');
}
