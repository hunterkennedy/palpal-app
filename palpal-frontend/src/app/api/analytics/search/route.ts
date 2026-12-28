import { NextRequest, NextResponse } from 'next/server';
import { cookies } from 'next/headers';
import { z } from 'zod';
import { verifyAdminToken } from '@/lib/auth';
import { checkRateLimit, getClientIp, sanitizeInput } from '@/lib/validation';
import { readBodyWithLimit } from '@/lib/body';
import { scheduleAfterResponse } from '@/lib/after';
import { getSecret } from '@/lib/serverSecrets';

const CONDUCTOR_URL = process.env.CONDUCTOR_URL;

const searchEventSchema = z.object({
  query: z.string().min(1).max(500),
  result_count: z.number().int().min(0).max(1_000_000_000),
  // Single podcast id or comma-separated multi-podcast selection.
  podcast_filter: z.string().max(6000).nullable().optional().default(null),
  top_podcast_ids: z.array(z.string().max(100)).max(10).optional().default([]),
  corrected: z.boolean().optional().default(false),
  podcast_scope: z.enum(['all', 'single', 'multi']).optional().default('all'),
  date_range: z.enum([
    'all', 'last_week', 'last_month', 'last_3_months', 'last_year', 'custom',
  ]).optional().default('all'),
  group_by: z.enum(['none', 'podcast', 'episode']).optional().default('none'),
});

function noContent(): NextResponse {
  return new NextResponse(null, {
    status: 204,
    headers: { 'Cache-Control': 'no-store' },
  });
}

function isSameOrigin(request: NextRequest): boolean {
  const origin = request.headers.get('origin');
  if (origin) {
    try {
      if (new URL(origin).host !== request.headers.get('host')) return false;
    } catch {
      return false;
    }
  }

  const fetchSite = request.headers.get('sec-fetch-site');
  if (fetchSite && fetchSite !== 'same-origin') return false;

  // Require evidence of a browser request (Origin or Sec-Fetch-Site). This
  // blocks curl/server-side analytics poisoning while accepting browser beacons.
  return Boolean(origin) || fetchSite === 'same-origin';
}

export async function POST(request: NextRequest) {
  // Accurate counts matter less than not collecting from people who asked us
  // not to. GPC/DNT are also checked client-side; this is defense in depth.
  if (
    request.headers.get('sec-gpc') === '1' ||
    request.headers.get('dnt') === '1' ||
    !isSameOrigin(request)
  ) {
    return noContent();
  }

  const ip = getClientIp(request);
  if (!checkRateLimit(`analytics:search:${ip}`, 60, 60_000)) {
    return noContent();
  }

  // Don't count the operator's own searches from an authenticated admin tab.
  const session = (await cookies()).get('palpal_admin_session');
  if (session && (await verifyAdminToken(session.value))) {
    return noContent();
  }

  const rawBody = await readBodyWithLimit(request, 4096);
  if (!rawBody) return noContent();

  let parsed;
  try {
    parsed = searchEventSchema.safeParse(JSON.parse(new TextDecoder().decode(rawBody)));
  } catch {
    return noContent();
  }
  if (!parsed.success) return noContent();

  const query = sanitizeInput(parsed.data.query);
  if (!query) return noContent();

  const ADMIN_KEY = getSecret('CONDUCTOR_ADMIN_KEY');
  if (!CONDUCTOR_URL || !ADMIN_KEY) return noContent();

  const payload = JSON.stringify({
    query,
    result_count: parsed.data.result_count,
    podcast_filter: parsed.data.podcast_filter || null,
    top_podcast_ids: parsed.data.top_podcast_ids,
    corrected: parsed.data.corrected,
    podcast_scope: parsed.data.podcast_scope,
    date_range: parsed.data.date_range,
    group_by: parsed.data.group_by,
  });

  scheduleAfterResponse(async () => {
    try {
      const res = await fetch(`${CONDUCTOR_URL}/analytics/search`, {
        method: 'POST',
        headers: {
          Authorization: `Bearer ${ADMIN_KEY}`,
          'Content-Type': 'application/json',
          'X-Forwarded-For': ip,
        },
        body: payload,
        cache: 'no-store',
        signal: AbortSignal.timeout(5000),
      });
      if (!res.ok) {
        // Status only: never log the query or request body.
        console.warn('Analytics search ingest failed', res.status);
      }
    } catch {
      console.warn('Analytics search ingest request failed');
    }
  });

  return noContent();
}
