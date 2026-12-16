import { afterEach, describe, expect, it } from 'vitest';
import { SignJWT } from 'jose';
import { createAdminToken, verifyAdminToken, ADMIN_SESSION_SECONDS } from './auth';
import { buildCorsHeaders } from './cors';
import { buildAdminUpstreamPath, isAllowedWorkerPath } from './proxyPath';
import { readBodyWithLimit } from './body';
import { safeCompare } from './safeCompare';
import { getClientIpFromHeaders, searchSchema } from './validation';

const ORIGINAL_ENV = { ...process.env };

afterEach(() => {
  process.env = { ...ORIGINAL_ENV };
});

function headersOf(values: Record<string, string>): Headers {
  const headers = new Headers();
  for (const [key, value] of Object.entries(values)) headers.set(key, value);
  return headers;
}

describe('trusted client IP extraction', () => {
  it('prefers CF-Connecting-IP over spoofable forwarded headers', () => {
    const headers = headersOf({
      'cf-connecting-ip': '203.0.113.9',
      'x-forwarded-for': '1.2.3.4, 198.51.100.7',
      'x-real-ip': '192.0.2.1',
    });
    expect(getClientIpFromHeaders(headers)).toBe('203.0.113.9');
  });

  it('ignores malformed/oversized CF-Connecting-IP and falls back', () => {
    const headers = headersOf({
      'cf-connecting-ip': '1.2.3.4, 5.6.7.8',
      'x-real-ip': '192.0.2.55',
    });
    expect(getClientIpFromHeaders(headers)).toBe('192.0.2.55');
  });

  it('falls back to the last X-Forwarded-For hop only when no better header exists', () => {
    const headers = headersOf({ 'x-forwarded-for': '1.2.3.4, 198.51.100.7' });
    expect(getClientIpFromHeaders(headers)).toBe('198.51.100.7');
  });

  it('returns anonymous when no IP headers are present', () => {
    expect(getClientIpFromHeaders(headersOf({}))).toBe('anonymous');
  });
});

describe('search input validation', () => {
  it('rejects empty and oversized queries', () => {
    expect(searchSchema.safeParse({ q: '', limit: 20 }).success).toBe(false);
    expect(searchSchema.safeParse({ q: 'x'.repeat(501), limit: 20 }).success).toBe(false);
  });

  it('accepts normal queries', () => {
    const parsed = searchSchema.parse({ q: 'hello', limit: 20 });
    expect(parsed.q).toBe('hello');
  });
});

describe('CORS policy', () => {
  it('allows listed origins only and sets Vary: Origin', () => {
    process.env = { ...process.env, NODE_ENV: 'production' };
    process.env.ALLOWED_ORIGINS = 'https://palpal.example, https://admin.example';

    const allowed = buildCorsHeaders('https://palpal.example');
    expect(allowed['Access-Control-Allow-Origin']).toBe('https://palpal.example');
    expect(allowed.Vary).toBe('Origin');

    const denied = buildCorsHeaders('https://evil.example');
    expect(denied['Access-Control-Allow-Origin']).toBeUndefined();
    expect(denied.Vary).toBe('Origin');
  });

  it('denies cross-origin access by default when ALLOWED_ORIGINS is unset', () => {
    process.env = { ...process.env, NODE_ENV: 'production' };
    delete process.env.ALLOWED_ORIGINS;

    const result = buildCorsHeaders('https://evil.example');
    expect(result['Access-Control-Allow-Origin']).toBeUndefined();
    expect(JSON.stringify(result)).not.toContain('null');
  });

  it('never returns ACAO: null', () => {
    process.env = { ...process.env, NODE_ENV: 'production' };
    process.env.ALLOWED_ORIGINS = 'https://palpal.example';
    expect(buildCorsHeaders('null')['Access-Control-Allow-Origin']).toBeUndefined();
  });
});

describe('admin auth tokens', () => {
  it('creates and verifies a bound 12-hour token', async () => {
    process.env.JWT_SECRET = 'a-long-test-secret-that-is-at-least-32-chars';
    process.env.ADMIN_PASSWORD = 'correct horse battery staple';

    const token = await createAdminToken();
    expect(ADMIN_SESSION_SECONDS).toBe(12 * 60 * 60);
    expect(await verifyAdminToken(token)).toBe(true);

    const [, payloadB64] = token.split('.');
    const payload = JSON.parse(Buffer.from(payloadB64, 'base64url').toString());
    expect(payload.iss).toBe('palpal-admin');
    expect(payload.aud).toBe('palpal-admin');
    expect(payload.role).toBe('admin');
    expect(typeof payload.pwv).toBe('string');
    expect(payload.exp - payload.iat).toBe(ADMIN_SESSION_SECONDS);
  });

  it('invalidates tokens when the admin password changes', async () => {
    process.env.JWT_SECRET = 'a-long-test-secret-that-is-at-least-32-chars';
    process.env.ADMIN_PASSWORD = 'old-password';
    const token = await createAdminToken();
    expect(await verifyAdminToken(token)).toBe(true);

    process.env.ADMIN_PASSWORD = 'new-password';
    expect(await verifyAdminToken(token)).toBe(false);
  });

  it('rejects tokens with wrong issuer, audience, role, or forged signature', async () => {
    process.env.JWT_SECRET = 'a-long-test-secret-that-is-at-least-32-chars';
    process.env.ADMIN_PASSWORD = 'secret-password';
    const token = await createAdminToken();
    const realPayload = JSON.parse(Buffer.from(token.split('.')[1], 'base64url').toString());

    const secret = new TextEncoder().encode(process.env.JWT_SECRET);
    const sign = (
      overrides: Record<string, unknown>,
      { issuer = 'palpal-admin', audience = 'palpal-admin', key = secret } = {},
    ) =>
      new SignJWT({ role: 'admin', pwv: realPayload.pwv, ...overrides })
        .setProtectedHeader({ alg: 'HS256' })
        .setIssuer(issuer)
        .setAudience(audience)
        .setIssuedAt()
        .setExpirationTime('10m')
        .sign(key);

    expect(await verifyAdminToken(await sign({}, { issuer: 'wrong-issuer' }))).toBe(false);
    expect(await verifyAdminToken(await sign({}, { audience: 'wrong-audience' }))).toBe(false);
    expect(await verifyAdminToken(await sign({ role: 'user' }))).toBe(false);
    expect(
      await verifyAdminToken(
        await sign({}, { key: new TextEncoder().encode('wrong-secret-wrong-secret-wrong-secret') }),
      ),
    ).toBe(false);
  });

  it('rejects expired tokens', async () => {
    process.env.JWT_SECRET = 'a-long-test-secret-that-is-at-least-32-chars';
    process.env.ADMIN_PASSWORD = 'secret-password';
    const live = await createAdminToken();
    const payload = JSON.parse(Buffer.from(live.split('.')[1], 'base64url').toString());

    const expired = await new SignJWT({ role: 'admin', pwv: payload.pwv })
      .setProtectedHeader({ alg: 'HS256' })
      .setIssuer('palpal-admin')
      .setAudience('palpal-admin')
      .setIssuedAt(Math.floor(Date.now() / 1000) - 3600)
      .setExpirationTime(Math.floor(Date.now() / 1000) - 60)
      .sign(new TextEncoder().encode(process.env.JWT_SECRET));

    expect(await verifyAdminToken(expired)).toBe(false);
  });
});

describe('proxy path lockdown', () => {
  it('rejects traversal and separator segments for admin proxy', () => {
    expect(buildAdminUpstreamPath(['jobs', '..', 'search'])).toBeNull();
    expect(buildAdminUpstreamPath(['..'])).toBeNull();
    expect(buildAdminUpstreamPath(['jobs', 'a/b'])).toBeNull();
    expect(buildAdminUpstreamPath(['jobs', 'a\\b'])).toBeNull();
    expect(buildAdminUpstreamPath(['jobs', 'a\0b'])).toBeNull();
    expect(buildAdminUpstreamPath([])).toBeNull();
  });

  it('encodes valid admin segments', () => {
    expect(buildAdminUpstreamPath(['jobs', 'abc-123'])).toBe('jobs/abc-123');
    expect(buildAdminUpstreamPath(['podcasts', 'a b?c'])).toBe('podcasts/a%20b%3Fc');
  });

  it('allows only exact worker endpoints', () => {
    const uuid = '00000000-0000-0000-0000-000000000001';
    expect(isAllowedWorkerPath('jobs/next')).toBe(true);
    expect(isAllowedWorkerPath(`jobs/${uuid}/complete`)).toBe(true);
    expect(isAllowedWorkerPath(`jobs/${uuid}/fail`)).toBe(true);
    expect(isAllowedWorkerPath(`jobs/${uuid}/progress`)).toBe(true);
    expect(isAllowedWorkerPath('heartbeat')).toBe(true);

    expect(isAllowedWorkerPath('../admin/overview')).toBe(false);
    expect(isAllowedWorkerPath('jobs/not-a-uuid/complete')).toBe(false);
    expect(isAllowedWorkerPath('jobs')).toBe(false);
    expect(isAllowedWorkerPath('heartbeat/extra')).toBe(false);
  });
});

describe('worker helpers', () => {
  it('compares secrets without throwing on length mismatch', () => {
    expect(safeCompare('same-secret', 'same-secret')).toBe(true);
    expect(safeCompare('same-secret', 'other-secret')).toBe(false);
    expect(safeCompare('short', 'a-much-longer-secret')).toBe(false);
  });

  it('enforces body size limits via Content-Length and streaming', async () => {
    const declared = new Request('http://example.test/worker', {
      method: 'POST',
      headers: { 'content-length': '11' },
      body: '01234567890',
    });
    expect(await readBodyWithLimit(declared, 10)).toBeNull();

    const streamed = new Request('http://example.test/worker', {
      method: 'POST',
      body: '01234567890123456789',
    });
    // jsdom/undici may attach content-length; either path must reject.
    expect(await readBodyWithLimit(streamed, 10)).toBeNull();

    const ok = new Request('http://example.test/worker', { method: 'POST', body: 'small' });
    const buf = await readBodyWithLimit(ok, 10);
    expect(buf).not.toBeNull();
    expect(Buffer.from(buf!).toString()).toBe('small');
  });
});
