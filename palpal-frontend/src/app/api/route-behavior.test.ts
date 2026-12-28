import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { NextRequest } from 'next/server';

const authState = vi.hoisted(() => ({ cookie: undefined as string | undefined }));
const revalidateTagMock = vi.hoisted(() => vi.fn());

vi.mock('next/cache', () => ({
  revalidateTag: revalidateTagMock,
}));

vi.mock('next/headers', () => ({
  cookies: vi.fn(async () => ({
    get: (name: string) =>
      name === 'palpal_admin_session' && authState.cookie
        ? { value: authState.cookie }
        : undefined,
  })),
}));

const ORIGINAL_ENV = { ...process.env };
let fetchMock: ReturnType<typeof vi.fn>;

beforeEach(() => {
  vi.resetModules();
  authState.cookie = undefined;
  process.env = {
    ...ORIGINAL_ENV,
    CONDUCTOR_URL: 'http://conductor.test',
    CONDUCTOR_ADMIN_KEY: 'admin-secret',
    JWT_SECRET: 'a-long-test-secret-that-is-at-least-32-chars',
    ADMIN_PASSWORD: 'admin-password',
    NODE_ENV: 'production',
    ALLOWED_ORIGINS: '',
  };
  fetchMock = vi.fn(async () => new Response('{}', { status: 200 }));
  vi.stubGlobal('fetch', fetchMock);
});

afterEach(() => {
  process.env = { ...ORIGINAL_ENV };
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

async function loadAdminProxy() {
  return import('./admin/[...path]/route');
}

async function loadAnalyticsSearch() {
  return import('./analytics/search/route');
}

async function loadAnalyticsOpen() {
  return import('./analytics/open/route');
}

async function loadAnalyticsFeature() {
  return import('./analytics/feature/route');
}

async function makeAdminToken() {
  const { createAdminToken } = await import('@/lib/auth');
  return createAdminToken();
}

function jsonRequest(url: string, body: unknown, headers: Record<string, string> = {}, method = 'POST') {
  return new NextRequest(url, {
    method,
    headers: {
      host: 'palpal.example',
      origin: 'https://palpal.example',
      'sec-fetch-site': 'same-origin',
      'content-type': 'application/json',
      ...headers,
    },
    body: JSON.stringify(body),
  });
}

describe('analytics ingestion routes', () => {
  it('drops GPC, DNT, cross-origin, oversized, and admin-originated events', async () => {
    const { POST } = await loadAnalyticsSearch();
    const body = {
      query: 'hello', result_count: 1, podcast_filter: null,
      top_podcast_ids: [], corrected: false,
    };

    const gpc = await POST(jsonRequest('https://palpal.example/api/analytics/search', body, { 'sec-gpc': '1' }));
    const dnt = await POST(jsonRequest('https://palpal.example/api/analytics/search', body, { dnt: '1' }));
    const cross = await POST(jsonRequest('https://palpal.example/api/analytics/search', body, {
      origin: 'https://evil.example', 'sec-fetch-site': 'cross-site',
    }));
    const crossOriginSpoofedFetchSite = await POST(jsonRequest(
      'https://palpal.example/api/analytics/search',
      body,
      { origin: 'https://evil.example', 'sec-fetch-site': 'same-origin' },
    ));
    const missingFetchSite = await POST(new NextRequest('https://palpal.example/api/analytics/search', {
      method: 'POST',
      headers: {
        host: 'palpal.example', origin: 'https://palpal.example',
        'content-type': 'application/json',
      },
      body: JSON.stringify(body),
    }));
    const oversized = await POST(new NextRequest('https://palpal.example/api/analytics/search', {
      method: 'POST',
      headers: {
        host: 'palpal.example', origin: 'https://palpal.example',
        'sec-fetch-site': 'same-origin', 'content-type': 'application/json',
      },
      body: 'x'.repeat(5000),
    }));
    expect([
      gpc.status, dnt.status, cross.status, crossOriginSpoofedFetchSite.status,
      missingFetchSite.status, oversized.status,
    ]).toEqual([204, 204, 204, 204, 204, 204]);
    expect(fetchMock).not.toHaveBeenCalled();

    authState.cookie = await makeAdminToken();
    const admin = await POST(jsonRequest('https://palpal.example/api/analytics/search', body));
    expect(admin.status).toBe(204);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('forwards valid same-origin search and open events with server admin key', async () => {
    const { POST } = await loadAnalyticsSearch();
    const search = await POST(jsonRequest(
      'https://palpal.example/api/analytics/search',
      {
        query: ' hello <b>world</b> ', result_count: 2, podcast_filter: 'pal,joe-box',
        top_podcast_ids: ['pal'], corrected: true,
      },
      { 'cf-connecting-ip': '203.0.113.7' },
    ));
    expect(search.status).toBe(204);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe('http://conductor.test/analytics/search');
    expect((init.headers as Record<string, string>).Authorization).toBe('Bearer admin-secret');
    expect((init.headers as Record<string, string>)['X-Forwarded-For']).toBe('203.0.113.7');
    expect(JSON.parse(String(init.body))).toMatchObject({
      query: 'hello <b>world</b>', result_count: 2, podcast_filter: 'pal,joe-box', corrected: true,
    });
    expect(init.cache).toBe('no-store');

    fetchMock.mockClear();
    const { POST: postOpen } = await loadAnalyticsOpen();
    // route module was reset; re-apply env already set in beforeEach
    const open = await postOpen(jsonRequest(
      'https://palpal.example/api/analytics/open',
      { podcast_id: 'pal', episode_id: null, chunk_id: null, source_site: 'youtube' },
      { 'cf-connecting-ip': '203.0.113.8' },
    ));
    expect(open.status).toBe(204);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [openUrl, openInit] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(openUrl).toBe('http://conductor.test/analytics/open');
    expect(JSON.parse(String(openInit.body))).toMatchObject({ podcast_id: 'pal', source_site: 'youtube' });
    expect((openInit.headers as Record<string, string>).Authorization).toBe('Bearer admin-secret');
  });

  it('open route drops GPC and invalid payloads', async () => {
    const { POST } = await loadAnalyticsOpen();
    const body = { podcast_id: 'pal', episode_id: null, chunk_id: null, source_site: null };
    const gpc = await POST(jsonRequest('https://palpal.example/api/analytics/open', body, { 'sec-gpc': '1' }));
    const invalid = await POST(jsonRequest('https://palpal.example/api/analytics/open', { podcast_id: '' }));
    expect(gpc.status).toBe(204);
    expect(invalid.status).toBe(204);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('feature route enforces privacy, allowlist, and admin exclusion', async () => {
    const { POST } = await loadAnalyticsFeature();
    const body = { feature: 'filters', action: 'applied' };

    const gpc = await POST(jsonRequest('https://palpal.example/api/analytics/feature', body, { 'sec-gpc': '1' }));
    const dnt = await POST(jsonRequest('https://palpal.example/api/analytics/feature', body, { dnt: '1' }));
    const cross = await POST(jsonRequest('https://palpal.example/api/analytics/feature', body, {
      origin: 'https://evil.example', 'sec-fetch-site': 'cross-site',
    }));
    const oversized = await POST(new NextRequest('https://palpal.example/api/analytics/feature', {
      method: 'POST',
      headers: {
        host: 'palpal.example', origin: 'https://palpal.example',
        'sec-fetch-site': 'same-origin', 'content-type': 'application/json',
      },
      body: 'x'.repeat(2000),
    }));
    const unknown = await POST(jsonRequest('https://palpal.example/api/analytics/feature', {
      feature: 'filters', action: 'free text',
    }));
    const unknownFeature = await POST(jsonRequest('https://palpal.example/api/analytics/feature', {
      feature: 'made-up', action: 'view',
    }));
    expect([gpc.status, dnt.status, cross.status, oversized.status, unknown.status, unknownFeature.status])
      .toEqual([204, 204, 204, 204, 204, 204]);
    expect(fetchMock).not.toHaveBeenCalled();

    authState.cookie = await makeAdminToken();
    const admin = await POST(jsonRequest('https://palpal.example/api/analytics/feature', body));
    expect(admin.status).toBe(204);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('feature route forwards allowlisted same-origin events', async () => {
    const { POST } = await loadAnalyticsFeature();
    const res = await POST(jsonRequest(
      'https://palpal.example/api/analytics/feature',
      { feature: 'saved_page', action: 'view' },
      { 'cf-connecting-ip': '203.0.113.9' },
    ));
    expect(res.status).toBe(204);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe('http://conductor.test/analytics/feature');
    expect((init.headers as Record<string, string>).Authorization).toBe('Bearer admin-secret');
    expect((init.headers as Record<string, string>)['X-Forwarded-For']).toBe('203.0.113.9');
    expect(JSON.parse(String(init.body))).toEqual({ feature: 'saved_page', action: 'view' });

  });
});

describe('admin API proxy route', () => {
  it('requires a valid session and rejects path traversal', async () => {
    const { GET } = await loadAdminProxy();
    const ctx = (path: string[]) => ({ params: Promise.resolve({ path }) });
    const req = new NextRequest('https://palpal.example/api/admin/overview');

    const unauth = await GET(req, ctx(['overview']));
    expect(unauth.status).toBe(401);
    expect(fetchMock).not.toHaveBeenCalled();

    authState.cookie = await makeAdminToken();
    const traversal = await GET(req, ctx(['..', 'search']));
    expect(traversal.status).toBe(400);
    const slash = await GET(req, ctx(['jobs', 'a/b']));
    expect(slash.status).toBe(400);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('forwards authenticated GET/POST with upstream headers and no-store caching', async () => {
    const { GET, POST } = await loadAdminProxy();
    authState.cookie = await makeAdminToken();
    const ctx = (path: string[]) => ({ params: Promise.resolve({ path }) });

    fetchMock.mockResolvedValueOnce(new Response('{"ok":true}', {
      status: 200,
      headers: {
        'Content-Type': 'application/json',
        'Content-Disposition': 'attachment; filename="export.csv"',
      },
    }));
    const get = await GET(
      new NextRequest('https://palpal.example/api/admin/overview?x=1'),
      ctx(['overview']),
    );
    expect(get.status).toBe(200);
    expect(await get.text()).toBe('{"ok":true}');
    expect(get.headers.get('content-disposition')).toBe('attachment; filename="export.csv"');
    expect(get.headers.get('cache-control')).toBe('private, no-store');
    const [getUrl, getInit] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(getUrl).toBe('http://conductor.test/admin/overview?x=1');
    expect(getInit.method).toBe('GET');
    expect((getInit.headers as Record<string, string>).Authorization).toBe('Bearer admin-secret');
    expect(getInit.cache).toBe('no-store');

    fetchMock.mockResolvedValueOnce(new Response('{"status":"reordered"}', {
      status: 200, headers: { 'Content-Type': 'application/json' },
    }));
    const post = await POST(
      new NextRequest('https://palpal.example/api/admin/podcasts/order', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Host: 'palpal.example',
          Origin: 'https://palpal.example',
          'Sec-Fetch-Site': 'same-origin',
        },
        body: JSON.stringify({ ids: ['a', 'b'] }),
      }),
      ctx(['podcasts', 'order']),
    );
    expect(post.status).toBe(200);
    const [postUrl, postInit] = fetchMock.mock.calls[1] as [string, RequestInit];
    expect(postUrl).toBe('http://conductor.test/admin/podcasts/order');
    expect(postInit.method).toBe('POST');
    expect(postInit.body).toBe(JSON.stringify({ ids: ['a', 'b'] }));
  });

  it('revalidates public cache tags after successful admin mutations only', async () => {
    const { GET, POST } = await loadAdminProxy();
    authState.cookie = await makeAdminToken();
    const ctx = (path: string[]) => ({ params: Promise.resolve({ path }) });

    fetchMock.mockResolvedValueOnce(new Response('{"ok":true}', {
      status: 200, headers: { 'Content-Type': 'application/json' },
    }));
    const get = await GET(
      new NextRequest('https://palpal.example/api/admin/overview'),
      ctx(['overview']),
    );
    expect(get.status).toBe(200);
    expect(revalidateTagMock).not.toHaveBeenCalled();

    fetchMock.mockResolvedValueOnce(new Response('{"status":"reordered"}', {
      status: 200, headers: { 'Content-Type': 'application/json' },
    }));
    const order = await POST(
      new NextRequest('https://palpal.example/api/admin/podcasts/order', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Host: 'palpal.example',
          Origin: 'https://palpal.example',
          'Sec-Fetch-Site': 'same-origin',
        },
        body: '{"ids":["a","b"]}',
      }),
      ctx(['podcasts', 'order']),
    );
    expect(order.status).toBe(200);
    expect(revalidateTagMock).toHaveBeenCalledTimes(3);
    expect(revalidateTagMock).toHaveBeenCalledWith('podcasts', { expire: 0 });
    expect(revalidateTagMock).toHaveBeenCalledWith('search', { expire: 0 });
    expect(revalidateTagMock).toHaveBeenCalledWith('chunks', { expire: 0 });

    revalidateTagMock.mockClear();
    fetchMock.mockResolvedValueOnce(new Response('{"error":"bad"}', {
      status: 500, headers: { 'Content-Type': 'application/json' },
    }));
    const failed = await POST(
      new NextRequest('https://palpal.example/api/admin/podcasts/order', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Host: 'palpal.example',
          Origin: 'https://palpal.example',
          'Sec-Fetch-Site': 'same-origin',
        },
        body: '{}',
      }),
      ctx(['podcasts', 'order']),
    );
    expect(failed.status).toBe(500);
    expect(revalidateTagMock).not.toHaveBeenCalled();
  });

  it('rejects cross-site admin writes and unexpected upstream content types', async () => {
    const { POST, GET } = await loadAdminProxy();
    authState.cookie = await makeAdminToken();
    const ctx = (path: string[]) => ({ params: Promise.resolve({ path }) });

    const crossSite = await POST(
      new NextRequest('https://palpal.example/api/admin/podcasts/order', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Host: 'palpal.example',
          Origin: 'https://evil.example',
          'Sec-Fetch-Site': 'cross-site',
        },
        body: '{}',
      }),
      ctx(['podcasts', 'order']),
    );
    expect(crossSite.status).toBe(403);
    expect(fetchMock).not.toHaveBeenCalled();

    fetchMock.mockResolvedValueOnce(new Response('<script>alert(1)</script>', {
      status: 200,
      headers: { 'Content-Type': 'text/html' },
    }));
    const html = await GET(
      new NextRequest('https://palpal.example/api/admin/overview', {
        headers: { Host: 'palpal.example' },
      }),
      ctx(['overview']),
    );
    expect(html.status).toBe(502);
  });

  it('admin stream rejects unauthenticated requests and reports upstream failures', async () => {
    const { GET } = await import('./admin/stream/route');
    const unauthorized = await GET(new NextRequest('https://palpal.example/api/admin/stream'));
    expect(unauthorized.status).toBe(401);
    expect(fetchMock).not.toHaveBeenCalled();

    authState.cookie = await makeAdminToken();
    fetchMock.mockResolvedValueOnce(new Response('down', { status: 503 }));
    const failed = await GET(new NextRequest('https://palpal.example/api/admin/stream'));
    expect(failed.status).toBe(503);
    expect(await failed.text()).toBe('event stream unavailable');
  });
});

describe('podcast image route', () => {
  it('rejects invalid podcast image ids before contacting conductor', async () => {
    const { GET } = await import('./podcast-image/[id]/route');
    const req = new NextRequest('https://palpal.example/api/podcast-image/..');
    const res = await GET(req, { params: Promise.resolve({ id: '..' }) });
    expect(res.status).toBe(400);
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
