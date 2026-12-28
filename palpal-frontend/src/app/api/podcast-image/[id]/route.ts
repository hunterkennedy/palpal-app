import { NextRequest, NextResponse } from 'next/server';
import sharp from 'sharp';
import { checkRateLimit, getClientIp } from '@/lib/validation';

const MAX_UPSTREAM_BYTES = 5 * 1024 * 1024;
const CACHE_TTL_MS = 24 * 60 * 60 * 1000;
const MAX_CACHE_ENTRIES = 200;

type CachedImage = { bytes: Buffer; expires: number };
const imageCache = new Map<string, CachedImage>();

function getCached(id: string): Buffer | null {
  const entry = imageCache.get(id);
  if (!entry) return null;
  if (entry.expires <= Date.now()) {
    imageCache.delete(id);
    return null;
  }
  return entry.bytes;
}

function setCached(id: string, bytes: Buffer): void {
  if (imageCache.size >= MAX_CACHE_ENTRIES) {
    const oldest = imageCache.keys().next().value;
    if (oldest !== undefined) imageCache.delete(oldest);
  }
  imageCache.set(id, { bytes, expires: Date.now() + CACHE_TTL_MS });
}

async function readResponseWithLimit(response: Response, maxBytes: number): Promise<Buffer | null> {
  if (!response.body) return Buffer.alloc(0);
  const reader = response.body.getReader();
  const chunks: Buffer[] = [];
  let total = 0;
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    if (!value) continue;
    total += value.byteLength;
    if (total > maxBytes) {
      await reader.cancel();
      return null;
    }
    chunks.push(Buffer.from(value));
  }
  return Buffer.concat(chunks, total);
}

function imageResponse(bytes: Buffer): NextResponse {
  return new NextResponse(bytes as unknown as BodyInit, {
    headers: {
      'Content-Type': 'image/webp',
      'Content-Length': String(bytes.byteLength),
      'Cache-Control': 'public, max-age=86400, stale-while-revalidate=604800',
    },
  });
}

export async function GET(
  request: NextRequest,
  { params }: { params: Promise<{ id: string }> }
) {
  const { id } = await params;
  const conductorUrl = process.env.CONDUCTOR_URL;
  if (!id || id === '.' || id === '..' || id.includes('/') || id.includes('\\')) {
    return new NextResponse(null, { status: 400 });
  }
  if (!conductorUrl) {
    return new NextResponse(null, { status: 503 });
  }

  const ip = getClientIp(request);
  if (!checkRateLimit(`podcast-image:${ip}`, 120, 60_000)) {
    return new NextResponse(null, {
      status: 429,
      headers: { 'Retry-After': '5', 'Cache-Control': 'no-store' },
    });
  }

  const cached = getCached(id);
  if (cached) return imageResponse(cached);

  try {
    const response = await fetch(`${conductorUrl}/podcasts/${encodeURIComponent(id)}/image`, {
      cache: 'no-store',
      signal: AbortSignal.timeout(8000),
    });

    if (!response.ok) {
      return new NextResponse(null, { status: 404 });
    }

    const declared = Number(response.headers.get('content-length') || 0);
    if (Number.isFinite(declared) && declared > MAX_UPSTREAM_BYTES) {
      return new NextResponse(null, { status: 413 });
    }

    const imageData = await readResponseWithLimit(response, MAX_UPSTREAM_BYTES);
    if (!imageData) {
      return new NextResponse(null, { status: 413 });
    }

    const compressed = await sharp(imageData, { limitInputPixels: 25_000_000 })
      .resize(128, 128, { fit: 'cover', position: 'centre' })
      .webp({ quality: 85 })
      .toBuffer();

    setCached(id, compressed);
    return imageResponse(compressed);
  } catch {
    return new NextResponse(null, { status: 503 });
  }
}
