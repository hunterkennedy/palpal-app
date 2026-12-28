import { NextRequest, NextResponse } from 'next/server';
import { cookies } from 'next/headers';
import { verifyAdminToken } from '@/lib/auth';
import { checkAdminRateLimit, rateLimitHeaders } from '@/lib/adminRateLimit';
import { getClientIp } from '@/lib/validation';
import { buildAdminUpstreamPath } from '@/lib/proxyPath';
import { readBodyWithLimit } from '@/lib/body';
import { invalidateCacheTags, tagsForAdminMutation } from '@/lib/cacheTags';
import { getSecret } from '@/lib/serverSecrets';

const MAX_BODY_BYTES = 1024 * 1024;
const UPSTREAM_TIMEOUT_MS = 20_000;
const SAFE_DISPOSITION = /^attachment;\s*filename="[A-Za-z0-9._-]+"$/;
const NO_STORE = { 'Cache-Control': 'private, no-store' };

function jsonError(error: string, status: number, extraHeaders: Record<string, string> = {}) {
  return NextResponse.json(
    { error },
    { status, headers: { ...NO_STORE, ...extraHeaders } },
  );
}

function isSameOriginWrite(request: NextRequest): boolean {
  const fetchSite = request.headers.get('sec-fetch-site');
  if (fetchSite && fetchSite !== 'same-origin') return false;

  const origin = request.headers.get('origin');
  if (origin) {
    try {
      return new URL(origin).host === request.headers.get('host');
    } catch {
      return false;
    }
  }
  // Browsers send Origin on non-GET fetches, or at least Sec-Fetch-Site.
  return fetchSite === 'same-origin';
}

async function proxy(request: NextRequest, path: string[]) {
  const conductorUrl = process.env.CONDUCTOR_URL;
  const adminKey = getSecret('CONDUCTOR_ADMIN_KEY');
  if (!conductorUrl || !adminKey) {
    return jsonError('Admin proxy is not configured', 503);
  }

  const isWrite = !['GET', 'HEAD'].includes(request.method);
  if (isWrite && !isSameOriginWrite(request)) {
    return jsonError('Cross-site request rejected', 403);
  }

  const limitKey = `admin:${isWrite ? 'write' : 'read'}:${getClientIp(request)}`;
  const limit = checkAdminRateLimit(limitKey, isWrite ? 60 : 600, 60_000);
  if (!limit.ok) {
    return NextResponse.json(
      { error: 'Too many admin requests', retry_after: limit.retryAfterSeconds },
      { status: 429, headers: { ...NO_STORE, ...rateLimitHeaders(limit) } },
    );
  }

  const session = (await cookies()).get('palpal_admin_session');
  if (!session || !(await verifyAdminToken(session.value))) {
    return jsonError('Unauthorized', 401);
  }

  const upstreamPath = buildAdminUpstreamPath(path);
  if (!upstreamPath) {
    return jsonError('Invalid path', 400);
  }

  const qs = request.nextUrl.search;
  const upstream = `${conductorUrl}/admin/${upstreamPath}${qs}`;

  let body: string | undefined;
  if (request.method !== 'GET' && request.method !== 'HEAD') {
    const raw = await readBodyWithLimit(request, MAX_BODY_BYTES);
    if (!raw) {
      return jsonError('Payload too large', 413);
    }
    body = raw.byteLength ? new TextDecoder().decode(raw) : undefined;
  }

  let res: Response;
  try {
    res = await fetch(upstream, {
      method: request.method,
      headers: {
        'Authorization': `Bearer ${adminKey}`,
        'Content-Type': 'application/json',
      },
      body,
      cache: 'no-store',
      signal: AbortSignal.timeout(UPSTREAM_TIMEOUT_MS),
    });
  } catch (err) {
    const isTimeout = err instanceof Error && (err.name === 'TimeoutError' || err.name === 'AbortError');
    return jsonError(
      isTimeout ? 'Conductor timed out' : 'Conductor unavailable',
      isTimeout ? 504 : 502,
      rateLimitHeaders(limit),
    );
  }

  const text = await res.text();
  const rawType = (res.headers.get('content-type') || 'application/json')
    .split(';')[0]
    .trim()
    .toLowerCase();
  const isJson = rawType === 'application/json' || rawType.endsWith('+json');
  const isCsv = rawType === 'text/csv';
  if (!isJson && !isCsv) {
    return jsonError('Unexpected upstream response type', 502, rateLimitHeaders(limit));
  }

  const disposition = res.headers.get('Content-Disposition')?.trim();
  const safeDisposition =
    disposition && SAFE_DISPOSITION.test(disposition)
      ? disposition
      : isCsv
        ? 'attachment'
        : null;

  if (res.ok && isWrite) {
    invalidateCacheTags(tagsForAdminMutation(path, request.method));
  }

  return new NextResponse(text, {
    status: res.status,
    headers: {
      'Content-Type': isCsv ? 'text/csv; charset=utf-8' : 'application/json',
      ...NO_STORE,
      ...(safeDisposition ? { 'Content-Disposition': safeDisposition } : {}),
      ...rateLimitHeaders(limit),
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
export async function PUT(req: NextRequest, ctx: RouteContext) {
  return proxy(req, (await ctx.params).path);
}
export async function DELETE(req: NextRequest, ctx: RouteContext) {
  return proxy(req, (await ctx.params).path);
}
export async function PATCH(req: NextRequest, ctx: RouteContext) {
  return proxy(req, (await ctx.params).path);
}
