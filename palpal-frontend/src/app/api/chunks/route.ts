import { NextRequest, NextResponse } from 'next/server';
import { getChunks } from '@/lib/conductor';
import { checkRateLimit, getClientIp } from '@/lib/validation';
import { buildCorsHeaders } from '@/lib/cors';

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export async function GET(request: NextRequest) {
  const ip = getClientIp(request);
  if (!checkRateLimit(ip)) {
    return NextResponse.json({ error: 'Too many requests. Please slow down.' }, { status: 429 });
  }

  const searchParams = request.nextUrl.searchParams;
  const chunkId = searchParams.get('chunkId');
  const radiusParam = searchParams.get('radius');

  if (!chunkId || !UUID_RE.test(chunkId)) {
    return NextResponse.json({ error: 'A valid chunkId is required' }, { status: 400 });
  }

  const parsedRadius = radiusParam ? Number(radiusParam) : 2;
  if (!Number.isInteger(parsedRadius)) {
    return NextResponse.json({ error: 'radius must be an integer' }, { status: 400 });
  }
  const radius = Math.min(10, Math.max(0, parsedRadius));

  try {
    const { chunks, has_more_before, has_more_after } = await getChunks(chunkId, radius);
    return NextResponse.json(
      { chunks, hasMoreBefore: has_more_before, hasMoreAfter: has_more_after },
      {
        headers: {
          'Cache-Control': 'public, s-maxage=3600, stale-while-revalidate=86400',
          ...buildCorsHeaders(request.headers.get('origin')),
        },
      },
    );
  } catch (error) {
    console.error('Chunks API error:', error);
    return NextResponse.json({ error: 'Failed to fetch chunks' }, { status: 500 });
  }
}

export async function OPTIONS(request: NextRequest) {
  const origin = request.headers.get('origin');
  const headers = buildCorsHeaders(origin);
  return new NextResponse(null, { status: origin ? 200 : 204, headers });
}
