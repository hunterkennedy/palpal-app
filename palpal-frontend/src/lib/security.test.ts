import { afterEach, describe, expect, it } from 'vitest';
import { SignJWT } from 'jose';
import { createAdminToken, verifyAdminToken, ADMIN_SESSION_SECONDS } from './auth';
import { buildCorsHeaders } from './cors';
import { buildAdminUpstreamPath } from './proxyPath';
import { readBodyWithLimit } from './body';
import { safeCompare } from './safeCompare';
import { getClientIpFromHeaders, normalizeTrustedProxyHeader, sanitizeInput, searchSchema } from './validation';
import { validateRuntimeConfig } from './config';
import { MAX_ADMIN_PASSWORD_LENGTH, getAdminCredentialsFromEnv, hashAdminPassword, isValidAdminPasswordHash, verifyAdminPassword } from './adminPassword';
import { attemptAdminLogin } from './adminLogin';
import { getSecret, resolveSecret } from './serverSecrets';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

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

  it('does not trust fallback headers in production unless configured', () => {
    const env = process.env as Record<string, string | undefined>;
    env.NODE_ENV = 'production';
    delete env.TRUSTED_PROXY_HEADER;
    expect(getClientIpFromHeaders(headersOf({
      'x-real-ip': '192.0.2.55',
      'x-forwarded-for': '1.2.3.4, 198.51.100.7',
    }))).toBe('anonymous');
    expect(getClientIpFromHeaders(headersOf({ 'cf-connecting-ip': '203.0.113.9' }))).toBe('203.0.113.9');

    env.TRUSTED_PROXY_HEADER = 'x-real-ip';
    expect(getClientIpFromHeaders(headersOf({
      'cf-connecting-ip': '203.0.113.9',
      'x-real-ip': '192.0.2.55',
    }))).toBe('192.0.2.55');

    env.TRUSTED_PROXY_HEADER = 'none';
    expect(getClientIpFromHeaders(headersOf({ 'cf-connecting-ip': '203.0.113.9' }))).toBe('anonymous');
  });

  it('fails closed for invalid configured proxy headers and keeps dev fallback only when unset', () => {
    const env = process.env as Record<string, string | undefined>;
    env.NODE_ENV = 'production';
    env.TRUSTED_PROXY_HEADER = 'cf-connectig-ip';
    expect(getClientIpFromHeaders(headersOf({ 'cf-connecting-ip': '203.0.113.9' }))).toBe('anonymous');
    expect(normalizeTrustedProxyHeader(' X-REAL-IP ')).toBe('x-real-ip');

    env.NODE_ENV = 'development';
    delete env.TRUSTED_PROXY_HEADER;
    expect(getClientIpFromHeaders(headersOf({ 'x-real-ip': '192.0.2.55' }))).toBe('192.0.2.55');
    env.TRUSTED_PROXY_HEADER = 'typo';
    expect(getClientIpFromHeaders(headersOf({ 'cf-connecting-ip': '203.0.113.9' }))).toBe('anonymous');
  });
});

describe('startup secret validation', () => {
  const valid = {
    CONDUCTOR_URL: 'http://conductor:8000',
    CONDUCTOR_ADMIN_KEY: 'a'.repeat(32),
    ADMIN_PASSWORD_HASH: hashAdminPassword('a-strong-password'),
    JWT_SECRET: 'j'.repeat(48),
  };

  it('accepts strong hashed configuration without worker/admin plaintext', () => {
    expect(validateRuntimeConfig(valid)).toEqual([]);
    expect('BLURB_API_KEY' in valid).toBe(false);
  });

  it('still accepts the deprecated plaintext ADMIN_PASSWORD fallback', () => {
    const plain: Record<string, string | undefined> = { ...valid, ADMIN_PASSWORD: 'a-strong-password' };
    delete plain.ADMIN_PASSWORD_HASH;
    expect(validateRuntimeConfig(plain)).toEqual([]);
  });

  it('supports Docker/Podman *_FILE secrets and fails closed on unreadable/empty files', () => {
    const dir = mkdtempSync(join(tmpdir(), 'palpal-secret-test-'));
    try {
      const keyFile = join(dir, 'admin-key');
      writeFileSync(keyFile, `${'k'.repeat(32)}\n`, { mode: 0o600 });
      const values = {
        CONDUCTOR_URL: 'http://conductor:8000',
        CONDUCTOR_ADMIN_KEY_FILE: keyFile,
        JWT_SECRET: 'j'.repeat(48),
        ADMIN_PASSWORD_HASH: hashAdminPassword('a-strong-password'),
      };
      expect(validateRuntimeConfig(values)).toEqual([]);
      expect(getSecret('CONDUCTOR_ADMIN_KEY', values)).toBe('k'.repeat(32));
      expect(resolveSecret('CONDUCTOR_ADMIN_KEY', values)).toEqual({ value: 'k'.repeat(32) });

      const missing = validateRuntimeConfig({ ...values, CONDUCTOR_ADMIN_KEY_FILE: join(dir, 'missing') });
      expect(missing.some((e) => e.includes('CONDUCTOR_ADMIN_KEY_FILE'))).toBe(true);
      // A configured-but-empty file must not fall back to the env var.
      writeFileSync(keyFile, '\n', { mode: 0o600 });
      expect(getSecret('CONDUCTOR_ADMIN_KEY', { ...values, CONDUCTOR_ADMIN_KEY: 'x'.repeat(32) })).toBeUndefined();
      writeFileSync(keyFile, 'fallback-ignored', { mode: 0o600 });
      expect(resolveSecret('CONDUCTOR_ADMIN_KEY', { ...values, CONDUCTOR_ADMIN_KEY: 'env-value' }))
        .toEqual({ value: 'fallback-ignored' });
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });

  it('validates TRUSTED_PROXY_HEADER case-insensitively and rejects typos', () => {
    expect(validateRuntimeConfig({ ...valid, TRUSTED_PROXY_HEADER: 'X-Real-IP' })).toEqual([]);
    expect(validateRuntimeConfig({ ...valid, TRUSTED_PROXY_HEADER: 'NONE' })).toEqual([]);
    expect(validateRuntimeConfig({ ...valid, TRUSTED_PROXY_HEADER: '' })).toEqual([]);
    for (const bad of ['cf-connectig-ip', 'x-forwarded-for,cf-connecting-ip', 'trust-all']) {
      const errors = validateRuntimeConfig({ ...valid, TRUSTED_PROXY_HEADER: bad });
      expect(errors.some((e) => e.includes('TRUSTED_PROXY_HEADER'))).toBe(true);
    }
  });

  it('accepts a valid hash while ignoring missing or empty plaintext secret files', () => {
    const dir = mkdtempSync(join(tmpdir(), 'palpal-admin-creds-'));
    try {
      const hash = hashAdminPassword('hash-only-password');
      const emptyPlain = join(dir, 'empty-plain');
      writeFileSync(emptyPlain, '\n', { mode: 0o600 });
      const missingPlain = join(dir, 'missing-plain');
      const values: Record<string, string | undefined> = {
        CONDUCTOR_URL: 'http://conductor:8000',
        CONDUCTOR_ADMIN_KEY: 'a'.repeat(32),
        JWT_SECRET: 'j'.repeat(48),
        ADMIN_PASSWORD_HASH: hash,
        ADMIN_PASSWORD_FILE: emptyPlain,
      };
      expect(validateRuntimeConfig(values)).toEqual([]);
      expect(getAdminCredentialsFromEnv(values)).toEqual({ hash });
      expect(getAdminCredentialsFromEnv({ ...values, ADMIN_PASSWORD_FILE: missingPlain }))
        .toEqual({ hash });
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });

  it('accepts a valid hash file even when the plaintext env/file is broken', () => {
    const dir = mkdtempSync(join(tmpdir(), 'palpal-admin-creds-'));
    try {
      const hash = hashAdminPassword('hash-file-password');
      const hashFile = join(dir, 'hash');
      const plainFile = join(dir, 'plain');
      writeFileSync(hashFile, `${hash}\n`, { mode: 0o600 });
      writeFileSync(plainFile, '', { mode: 0o600 });
      const values: Record<string, string | undefined> = {
        CONDUCTOR_URL: 'http://conductor:8000',
        CONDUCTOR_ADMIN_KEY: 'a'.repeat(32),
        JWT_SECRET: 'j'.repeat(48),
        ADMIN_PASSWORD_HASH_FILE: hashFile,
        ADMIN_PASSWORD_FILE: plainFile,
        ADMIN_PASSWORD: 'ignored-plaintext-password',
      };
      expect(validateRuntimeConfig(values)).toEqual([]);
      expect(getAdminCredentialsFromEnv(values)).toEqual({ hash });
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });

  it('fails closed when a configured hash file is missing or empty even with plaintext present', async () => {
    const dir = mkdtempSync(join(tmpdir(), 'palpal-admin-creds-'));
    try {
      const missingHash = join(dir, 'missing-hash');
      const emptyHash = join(dir, 'empty-hash');
      writeFileSync(emptyHash, '\n', { mode: 0o600 });
      const base: Record<string, string | undefined> = {
        CONDUCTOR_URL: 'http://conductor:8000',
        CONDUCTOR_ADMIN_KEY: 'a'.repeat(32),
        JWT_SECRET: 'j'.repeat(48),
        ADMIN_PASSWORD: 'plaintext-fallback-password',
      };

      for (const [hashFile, expected] of [
        [missingHash, 'could not be read'],
        [emptyHash, 'is empty'],
      ] as const) {
        const values = { ...base, ADMIN_PASSWORD_HASH_FILE: hashFile };
        const creds = getAdminCredentialsFromEnv(values);
        expect(creds.error).toContain(expected);
        expect(creds.hash).toBeUndefined();
        expect(creds.plain).toBeUndefined();
        const errors = validateRuntimeConfig(values);
        expect(errors.some((e) => e.includes('ADMIN_PASSWORD_HASH_FILE'))).toBe(true);

        // Runtime auth and login both reject rather than using plaintext.
        process.env = { ...ORIGINAL_ENV, ...values };
        delete process.env.ADMIN_PASSWORD_HASH;
        await expect(createAdminToken()).rejects.toThrow();
        expect(attemptAdminLogin(`198.51.100.77-${expected}`, 'plaintext-fallback-password', creds))
          .toBe('invalid');
      }
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });

  it('fails closed for an invalid hash env var or hash file instead of falling back to plaintext', () => {
    const values: Record<string, string | undefined> = {
      CONDUCTOR_URL: 'http://conductor:8000',
      CONDUCTOR_ADMIN_KEY: 'a'.repeat(32),
      JWT_SECRET: 'j'.repeat(48),
      ADMIN_PASSWORD_HASH: 'not-a-valid-hash',
      ADMIN_PASSWORD: 'plaintext-fallback-password',
    };
    const creds = getAdminCredentialsFromEnv(values);
    expect(creds.error).toContain('not a valid scrypt hash');
    expect(creds.hash).toBeUndefined();
    expect(creds.plain).toBeUndefined();
    expect(validateRuntimeConfig(values).some((e) => e.includes('ADMIN_PASSWORD_HASH'))).toBe(true);

    const dir = mkdtempSync(join(tmpdir(), 'palpal-bad-hash-'));
    try {
      const badHashFile = join(dir, 'bad-hash');
      writeFileSync(badHashFile, 'not-a-valid-hash\n', { mode: 0o600 });
      const fileValues: Record<string, string | undefined> = {
        ...values,
        ADMIN_PASSWORD_HASH: undefined,
        ADMIN_PASSWORD_HASH_FILE: badHashFile,
      };
      const fileCreds = getAdminCredentialsFromEnv(fileValues);
      expect(fileCreds.error).toContain('not a valid scrypt hash');
      expect(fileCreds.plain).toBeUndefined();
      expect(validateRuntimeConfig(fileValues).some((e) => e.includes('ADMIN_PASSWORD_HASH'))).toBe(true);
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });

  it('keeps the plaintext fallback working when no hash is configured', () => {
    const values: Record<string, string | undefined> = {
      CONDUCTOR_URL: 'http://conductor:8000',
      CONDUCTOR_ADMIN_KEY: 'a'.repeat(32),
      JWT_SECRET: 'j'.repeat(48),
      ADMIN_PASSWORD: 'plaintext-fallback-password',
    };
    expect(validateRuntimeConfig(values)).toEqual([]);
    expect(getAdminCredentialsFromEnv(values)).toEqual({ plain: 'plaintext-fallback-password' });
    // An empty env var (as in .env.example) is treated as unconfigured.
    expect(getAdminCredentialsFromEnv({ ...values, ADMIN_PASSWORD_HASH: '' }))
      .toEqual({ plain: 'plaintext-fallback-password' });
  });

  it('rejects placeholders, short secrets, bad hashes, and missing credentials', () => {
    expect(validateRuntimeConfig({ ...valid, JWT_SECRET: 'changeme-min-32-char-random-secret-here' }).length).toBe(1);
    expect(validateRuntimeConfig({ ...valid, JWT_SECRET: 'short' }).length).toBe(1);
    expect(validateRuntimeConfig({ ...valid, CONDUCTOR_ADMIN_KEY: undefined }).length).toBe(1);
    expect(validateRuntimeConfig({ ...valid, ADMIN_PASSWORD_HASH: 'not-a-hash' }).length).toBe(1);
    expect(validateRuntimeConfig({ ...valid, ADMIN_PASSWORD_HASH: 'replace-with-scrypt-hash' }).length).toBe(1);
    expect(validateRuntimeConfig({
      ...valid, ADMIN_PASSWORD_HASH: undefined, ADMIN_PASSWORD: 'changeme-admin-password',
    }).length).toBe(1);
    expect(validateRuntimeConfig({
      ...valid, ADMIN_PASSWORD_HASH: undefined, ADMIN_PASSWORD: undefined,
    }).length).toBe(1);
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

  it('preserves tag-like query text and only trims/removes control characters', () => {
    expect(sanitizeInput('  a < b  ')).toBe('a < b');
    expect(sanitizeInput('x<b')).toBe('x<b');
    expect(sanitizeInput(' hello <b>world</b> ')).toBe('hello <b>world</b>');
    expect(sanitizeInput('a\u0000b\u0007c')).toBe('abc');
    expect(sanitizeInput(' \t ')).toBe('');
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
    delete process.env.ADMIN_PASSWORD_HASH;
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
    delete process.env.ADMIN_PASSWORD_HASH;
    process.env.JWT_SECRET = 'a-long-test-secret-that-is-at-least-32-chars';
    process.env.ADMIN_PASSWORD = 'old-password';
    const token = await createAdminToken();
    expect(await verifyAdminToken(token)).toBe(true);

    process.env.ADMIN_PASSWORD = 'new-password';
    expect(await verifyAdminToken(token)).toBe(false);
  });

  it('rejects tokens with wrong issuer, audience, role, or forged signature', async () => {
    delete process.env.ADMIN_PASSWORD_HASH;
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
    delete process.env.ADMIN_PASSWORD_HASH;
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
});

describe('admin password hashing', () => {
  it('verifies a generated scrypt hash and rejects wrong passwords', () => {
    const hash = hashAdminPassword('correct horse battery staple');
    expect(isValidAdminPasswordHash(hash)).toBe(true);
    expect(verifyAdminPassword('correct horse battery staple', { hash })).toBe(true);
    expect(verifyAdminPassword('wrong password', { hash })).toBe(false);
    expect(verifyAdminPassword('', { hash })).toBe(false);
    expect(verifyAdminPassword('anything', { hash: 'scrypt:bad:hash' })).toBe(false);
    expect(verifyAdminPassword('anything', { hash: 'scrypt$16384$8$1$bad$bad' })).toBe(false);
  });

  it('supports the plaintext fallback without throwing', () => {
    expect(verifyAdminPassword('secret', { plain: 'secret' })).toBe(true);
    expect(verifyAdminPassword('nope', { plain: 'secret' })).toBe(false);
    expect(verifyAdminPassword('secret', {})).toBe(false);
  });

  it('refuses passwords longer than the maximum length before scrypt', () => {
    const hash = hashAdminPassword('short-password');
    const long = 'a'.repeat(MAX_ADMIN_PASSWORD_LENGTH + 1);
    expect(verifyAdminPassword(long, { hash })).toBe(false);
    expect(verifyAdminPassword(long, { plain: long })).toBe(false);
  });

  it('returns no auth fingerprint when configured hash credentials are invalid or unreadable', async () => {
    process.env.JWT_SECRET = 'a-long-test-secret-that-is-at-least-32-chars';
    process.env.ADMIN_PASSWORD = 'valid-plaintext-password';
    process.env.ADMIN_PASSWORD_HASH = 'not-a-valid-hash';
    delete process.env.ADMIN_PASSWORD_HASH_FILE;
    await expect(createAdminToken()).rejects.toThrow();
    expect(await verifyAdminToken('not-a-token')).toBe(false);

    delete process.env.ADMIN_PASSWORD_HASH;
    process.env.ADMIN_PASSWORD_HASH_FILE = '/nonexistent/palpal-admin-hash';
    await expect(createAdminToken()).rejects.toThrow();
    expect(await verifyAdminToken('not-a-token')).toBe(false);
  });

  it('binds tokens to the password hash and invalidates on hash rotation', async () => {
    process.env.JWT_SECRET = 'a-long-test-secret-that-is-at-least-32-chars';
    process.env.ADMIN_PASSWORD_HASH = hashAdminPassword('first-password');
    delete process.env.ADMIN_PASSWORD;
    const token = await createAdminToken();
    expect(await verifyAdminToken(token)).toBe(true);

    process.env.ADMIN_PASSWORD_HASH = hashAdminPassword('second-password');
    expect(await verifyAdminToken(token)).toBe(false);
  });
});

describe('secret/body helpers', () => {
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
