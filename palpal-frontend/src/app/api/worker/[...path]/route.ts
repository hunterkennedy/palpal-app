import { NextRequest, NextResponse } from 'next/server';
import { readBodyWithLimit } from '@/lib/body';
import { isAllowedWorkerPath } from '@/lib/proxyPath';
import { safeCompare } from '@/lib/safeCompare';

export const runtime = 'nodejs';

const CONDUCTOR_URL = process.env.CONDUCTOR_URL!;
const BLURB_API_KEY = process.env.BLURB_API_KEY!;

const MAX_BODY_BYTES = 64 * 1024 * 1024; // 64 MiB for transcript results
async function proxy(request: NextRequest, path: string[]) {
  const apiKey = request.headers.get('X-API-Key');
  if (!apiKey || !BLURB_API_KEY || !safeCompare(apiKey, BLURB_API_KEY)) {
    return NextResponse.json(
      { error: 'Unauthorized' },
      { status: 401, headers: { 'Cache-Control': 'private, no-store' } },
    );
  }

  const joinedPath = path.join('/');
  if (!isAllowedWorkerPath(joinedPath)) {
    return NextResponse.json(
      { error: 'Not found' },
      { status: 404, headers: { 'Cache-Control': 'private, no-store' } },
    );
  }

  const qs = request.nextUrl.search;
  const upstream = `${CONDUCTOR_URL}/worker/${joinedPath}${qs}`;

  let body: ArrayBuffer | undefined;
  if (request.method !== 'GET' && request.method !== 'HEAD') {
    const buffered = await readBodyWithLimit(request, MAX_BODY_BYTES);
    if (!buffered) {
      return NextResponse.json(
        { error: 'Payload too large' },
        { status: 413, headers: { 'Cache-Control': 'private, no-store' } },
      );
    }
    body = buffered.byteLength ? buffered : undefined;
  }

  const contentType = request.headers.get('Content-Type');
  const workerId = request.headers.get('X-Worker-ID');
  const res = await fetch(upstream, {
    method: request.method,
    headers: {
      'X-API-Key': BLURB_API_KEY,
      ...(contentType ? { 'Content-Type': contentType } : {}),
      ...(workerId ? { 'X-Worker-ID': workerId } : {}),
    },
    body,
  });

  return new NextResponse(res.body, {
    status: res.status,
    headers: {
      'Content-Type': res.headers.get('Content-Type') ?? 'application/octet-stream',
      'Cache-Control': 'private, no-store',
    },
  });
}

type RouteContext = { params: Promise<{ path: string[] }> };

export async function GET(req: NextRequest, ctx: RouteContext) {
  return proxy(req, (await ctx.params).path);
}
export async function POST(req: NextRequest, ctx: RouteContext) {
  return proxy(req, (await ctx.params).path);
}
