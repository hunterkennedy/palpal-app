import { NextRequest, NextResponse } from 'next/server';
import { cookies } from 'next/headers';
import { z } from 'zod';
import { verifyAdminToken } from '@/lib/auth';
import { checkRateLimit, getClientIp } from '@/lib/validation';
import { readBodyWithLimit } from '@/lib/body';
import { scheduleAfterResponse } from '@/lib/after';
import { getSecret } from '@/lib/serverSecrets';

const CONDUCTOR_URL = process.env.CONDUCTOR_URL;

// Keep in sync with ALLOWED_FEATURE_ACTIONS in palpal-conductor/analytics.py.
// The conductor enforces the same allowlist; rejecting here avoids a pointless
// upstream call for bogus or hand-crafted payloads.
const FEATURE_ACTIONS = {
  search: [
    'load_more', 'clear', 'error_server', 'error_rate_limit', 'error_network',
    'context_open', 'context_load_more', 'context_error',
  ],
  save: ['save', 'unsave'],
  saved_page: [
    'view', 'clear_all', 'context_open',
    'count_0', 'count_1_10', 'count_11_50', 'count_51_plus',
  ],
  filters: ['modal_open', 'podcast_dropdown_open', 'applied'],
  page: ['search', 'about'],
} as const;

type Feature = keyof typeof FEATURE_ACTIONS;

const featureEventSchema = z.object({
  feature: z.string().max(50),
  action: z.string().max(50),
}).refine(
  (value) =>
    value.feature in FEATURE_ACTIONS &&
    (FEATURE_ACTIONS[value.feature as Feature] as readonly string[]).includes(value.action),
  { message: 'Unknown feature event' },
);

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

  return Boolean(origin) || fetchSite === 'same-origin';
}

export async function POST(request: NextRequest) {
  if (
    request.headers.get('sec-gpc') === '1' ||
    request.headers.get('dnt') === '1' ||
    !isSameOrigin(request)
  ) {
    return noContent();
  }

  const ip = getClientIp(request);
  if (!checkRateLimit(`analytics:feature:${ip}`, 180, 60_000)) {
    return noContent();
  }

  // Don't count the operator's own usage from an authenticated admin tab.
  const session = (await cookies()).get('palpal_admin_session');
  if (session && (await verifyAdminToken(session.value))) {
    return noContent();
  }

  const rawBody = await readBodyWithLimit(request, 1024);
  if (!rawBody) return noContent();

  let parsed;
  try {
    parsed = featureEventSchema.safeParse(JSON.parse(new TextDecoder().decode(rawBody)));
  } catch {
    return noContent();
  }
  if (!parsed.success) return noContent();

  const ADMIN_KEY = getSecret('CONDUCTOR_ADMIN_KEY');
  if (!CONDUCTOR_URL || !ADMIN_KEY) return noContent();

  const payload = JSON.stringify(parsed.data);

  scheduleAfterResponse(async () => {
    try {
      const res = await fetch(`${CONDUCTOR_URL}/analytics/feature`, {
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
        // Status only: never log the event body.
        console.warn('Analytics feature ingest failed', res.status);
      }
    } catch {
      console.warn('Analytics feature ingest request failed');
    }
  });

  return noContent();
}
