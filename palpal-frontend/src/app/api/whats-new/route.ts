import { NextRequest, NextResponse } from 'next/server';
import { checkRateLimit, getClientIp } from '@/lib/validation';
import { CACHE_TAGS } from '@/lib/cacheTags';

function getConductorUrl(): string {
  const url = process.env.CONDUCTOR_URL;
  if (!url) throw new Error('CONDUCTOR_URL not set');
  return url;
}

export async function GET(request: NextRequest) {
  const fresh = request.nextUrl.searchParams.get('fresh') === '1';
  if (fresh && !checkRateLimit(`whats-new:fresh:${getClientIp(request)}`, 10, 60_000)) {
    return NextResponse.json(
      { error: 'Too many requests' },
      { status: 429, headers: { 'Cache-Control': 'no-store' } },
    );
  }
  try {
    const res = await fetch(`${getConductorUrl()}/whats-new`, {
      ...(fresh
        ? { cache: 'no-store' as const }
        : { next: { revalidate: 60, tags: [CACHE_TAGS.whatsNew] } }),
      signal: AbortSignal.timeout(5000),
    });
    if (!res.ok) throw new Error();
    return NextResponse.json(await res.json(), {
      headers: fresh
        ? { 'Cache-Control': 'no-store' }
        : { 'Cache-Control': 'public, s-maxage=60, stale-while-revalidate=300' },
    });
  } catch {
    return NextResponse.json([], { headers: { 'Cache-Control': 'no-store' } });
  }
}
