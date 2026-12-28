import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { NextRequest } from 'next/server';

const getChunks = vi.fn();
const searchChunks = vi.fn();
const checkHealth = vi.fn();

vi.mock('@/lib/conductor', () => ({
  getChunks: (...args: unknown[]) => getChunks(...args),
  searchChunks: (...args: unknown[]) => searchChunks(...args),
  checkHealth: () => checkHealth(),
}));

import { GET as healthGet } from './health/route';
import { GET as chunksGet, OPTIONS as chunksOptions } from './chunks/route';
import { GET as searchGet, OPTIONS as searchOptions } from './search/route';

const ORIGINAL_ENV = { ...process.env };

beforeEach(() => {
  process.env = { ...process.env, NODE_ENV: 'production' };
  delete process.env.ALLOWED_ORIGINS;
  getChunks.mockReset();
  searchChunks.mockReset();
  checkHealth.mockReset();
});

afterEach(() => {
  process.env = { ...ORIGINAL_ENV };
});

function healthRequest(ip = '203.0.113.50') {
  return new NextRequest('http://localhost/api/health', {
    headers: { 'cf-connecting-ip': ip },
  });
}

describe('health endpoint', () => {
  it('returns only status when healthy', async () => {
    checkHealth.mockResolvedValue({ status: 'ok' });
    const res = await healthGet(healthRequest());
    expect(res.status).toBe(200);
    expect(await res.json()).toEqual({ status: 'healthy' });
  });

  it('returns only status when unhealthy', async () => {
    checkHealth.mockRejectedValue(new Error('db connection details'));
    const res = await healthGet(healthRequest('203.0.113.51'));
    expect(res.status).toBe(503);
    const body = await res.json();
    expect(body).toEqual({ status: 'unhealthy' });
    expect(JSON.stringify(body)).not.toContain('db connection');
  });

  it('rate limits excessive health probes per client IP while allowing normal probes', async () => {
    checkHealth.mockResolvedValue({ status: 'ok' });
    const ip = '203.0.113.52';
    for (let i = 0; i < 120; i += 1) {
      const res = await healthGet(healthRequest(ip));
      expect(res.status).toBe(200);
    }
    const limited = await healthGet(healthRequest(ip));
    expect(limited.status).toBe(429);
    expect(limited.headers.get('cache-control')).toBe('no-store');
    // Another IP has its own bucket.
    expect((await healthGet(healthRequest('203.0.113.53'))).status).toBe(200);
    expect(checkHealth).toHaveBeenCalledTimes(121);
  });
});

describe('chunks endpoint validation', () => {
  it('rejects missing or invalid chunk IDs with 400', async () => {
    const missing = await chunksGet(new NextRequest('http://localhost/api/chunks'));
    expect(missing.status).toBe(400);

    const invalid = await chunksGet(
      new NextRequest('http://localhost/api/chunks?chunkId=../../admin'),
    );
    expect(invalid.status).toBe(400);
    expect(getChunks).not.toHaveBeenCalled();
  });

  it('rejects non-integer radius and clamps valid radius', async () => {
    const uuid = '11111111-1111-1111-1111-111111111111';
    const bad = await chunksGet(
      new NextRequest(`http://localhost/api/chunks?chunkId=${uuid}&radius=abc`),
    );
    expect(bad.status).toBe(400);

    getChunks.mockResolvedValue({
      chunks: [],
      has_more_before: false,
      has_more_after: false,
    });
    const clamped = await chunksGet(
      new NextRequest(`http://localhost/api/chunks?chunkId=${uuid}&radius=999`),
    );
    expect(clamped.status).toBe(200);
    expect(getChunks).toHaveBeenCalledWith(uuid, 10);
  });

  it('does not emit CORS allow headers by default', async () => {
    const res = await chunksOptions(
      new NextRequest('http://localhost/api/chunks', {
        method: 'OPTIONS',
        headers: { origin: 'https://evil.example' },
      }),
    );
    expect(res.headers.get('access-control-allow-origin')).toBeNull();
    expect(res.headers.get('vary')).toBe('Origin');
  });
});

describe('search endpoint validation and CORS', () => {
  it('rejects empty queries with 400 before calling conductor', async () => {
    const res = await searchGet(new NextRequest('http://localhost/api/search?q='));
    expect(res.status).toBe(400);
    expect(searchChunks).not.toHaveBeenCalled();
  });

  it('rejects oversized queries with 400', async () => {
    const res = await searchGet(
      new NextRequest(`http://localhost/api/search?q=${'a'.repeat(501)}`),
    );
    expect(res.status).toBe(400);
    expect(searchChunks).not.toHaveBeenCalled();
  });

  it('serves a valid search and applies Vary without ACAO to unlisted origins', async () => {
    searchChunks.mockResolvedValue({
      total: 1,
      page: 1,
      page_size: 20,
      results: [{ id: 'x' }],
      corrected_query: null,
    });
    const res = await searchGet(
      new NextRequest('http://localhost/api/search?q=test', {
        headers: { origin: 'https://evil.example' },
      }),
    );
    expect(res.status).toBe(200);
    expect(res.headers.get('access-control-allow-origin')).toBeNull();
    expect(res.headers.get('vary')).toBe('Origin');
    expect(await res.json()).toMatchObject({ estimatedTotalHits: 1 });
    // Per-client X-Forwarded-For is not passed into the cached conductor fetch.
    expect(searchChunks).toHaveBeenCalledTimes(1);
    expect(searchChunks.mock.calls[0]).toHaveLength(1);
  });

  it('allows configured origins on preflight', async () => {
    process.env.ALLOWED_ORIGINS = 'https://palpal.example';
    const allowed = await searchOptions(
      new NextRequest('http://localhost/api/search', {
        method: 'OPTIONS',
        headers: { origin: 'https://palpal.example' },
      }),
    );
    expect(allowed.headers.get('access-control-allow-origin')).toBe('https://palpal.example');

    const denied = await searchOptions(
      new NextRequest('http://localhost/api/search', {
        method: 'OPTIONS',
        headers: { origin: 'https://evil.example' },
      }),
    );
    expect(denied.headers.get('access-control-allow-origin')).toBeNull();
  });
});
