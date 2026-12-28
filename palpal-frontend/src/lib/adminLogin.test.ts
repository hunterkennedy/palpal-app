import { beforeEach, describe, expect, it } from 'vitest';
import {
  ADMIN_LOGIN_GLOBAL_KEY,
  ADMIN_LOGIN_GLOBAL_LIMIT,
  ADMIN_LOGIN_IP_LIMIT,
  adminLoginRateKey,
  attemptAdminLogin,
} from './adminLogin';
import { peekAdminRateLimit, resetAdminRateLimit } from './adminRateLimit';
import { MAX_ADMIN_PASSWORD_LENGTH, verifyAdminPassword } from './adminPassword';

const CREDENTIALS = { plain: 'correct horse battery staple' };

beforeEach(() => {
  resetAdminRateLimit(ADMIN_LOGIN_GLOBAL_KEY);
});

describe('admin login rate limiting helper', () => {
  it('blocked IP redirects without incrementing the shared global bucket', () => {
    const ip = '198.51.100.10';
    const key = adminLoginRateKey(ip);
    resetAdminRateLimit(key);

    for (let i = 0; i < ADMIN_LOGIN_IP_LIMIT; i += 1) {
      expect(attemptAdminLogin(ip, 'wrong-password', CREDENTIALS)).toBe('invalid');
    }
    expect(peekAdminRateLimit(ADMIN_LOGIN_GLOBAL_KEY)?.count).toBe(ADMIN_LOGIN_IP_LIMIT);
    expect(peekAdminRateLimit(key)?.count).toBe(ADMIN_LOGIN_IP_LIMIT);

    expect(attemptAdminLogin(ip, 'correct horse battery staple', CREDENTIALS)).toBe('rate');
    expect(peekAdminRateLimit(ADMIN_LOGIN_GLOBAL_KEY)?.count).toBe(ADMIN_LOGIN_IP_LIMIT);
    expect(peekAdminRateLimit(key)?.count).toBe(ADMIN_LOGIN_IP_LIMIT + 1);
  });

  it('resets both the per-IP and global buckets after a successful login', () => {
    const ip = '198.51.100.11';
    const key = adminLoginRateKey(ip);
    resetAdminRateLimit(key);

    expect(attemptAdminLogin(ip, 'wrong', CREDENTIALS)).toBe('invalid');
    expect(attemptAdminLogin(ip, 'wrong-again', CREDENTIALS)).toBe('invalid');
    expect(peekAdminRateLimit(key)?.count).toBe(2);
    expect(peekAdminRateLimit(ADMIN_LOGIN_GLOBAL_KEY)?.count).toBe(2);

    expect(attemptAdminLogin(ip, 'correct horse battery staple', CREDENTIALS)).toBe('ok');
    expect(peekAdminRateLimit(key)).toBeUndefined();
    expect(peekAdminRateLimit(ADMIN_LOGIN_GLOBAL_KEY)).toBeUndefined();
  });

  it('does not spend global attempts on empty, oversized, or misconfigured requests', () => {
    const ip = '198.51.100.12';
    const key = adminLoginRateKey(ip);
    resetAdminRateLimit(key);

    expect(attemptAdminLogin(ip, '', CREDENTIALS)).toBe('invalid');
    expect(
      attemptAdminLogin(ip, 'x'.repeat(MAX_ADMIN_PASSWORD_LENGTH + 1), CREDENTIALS),
    ).toBe('invalid');
    expect(attemptAdminLogin(ip, 'correct horse battery staple', { error: 'bad hash' })).toBe(
      'invalid',
    );
    expect(peekAdminRateLimit(ADMIN_LOGIN_GLOBAL_KEY)).toBeUndefined();
    expect(peekAdminRateLimit(key)?.count).toBe(3);
  });

  it('caps the global bucket across distinct client IPs', () => {
    for (let i = 0; i < ADMIN_LOGIN_GLOBAL_LIMIT; i += 1) {
      const ip = `10.0.${Math.floor(i / 250)}.${i % 250}`;
      resetAdminRateLimit(adminLoginRateKey(ip));
      expect(attemptAdminLogin(ip, 'wrong', CREDENTIALS)).toBe('invalid');
    }
    expect(peekAdminRateLimit(ADMIN_LOGIN_GLOBAL_KEY)?.count).toBe(ADMIN_LOGIN_GLOBAL_LIMIT);
    const freshIp = '198.51.100.13';
    resetAdminRateLimit(adminLoginRateKey(freshIp));
    expect(attemptAdminLogin(freshIp, 'correct horse battery staple', CREDENTIALS)).toBe('rate');
  });

  it('rejects passwords longer than the cap before verification', () => {
    const long = 'a'.repeat(MAX_ADMIN_PASSWORD_LENGTH + 1);
    expect(verifyAdminPassword(long, { plain: long })).toBe(false);
    expect(verifyAdminPassword('a'.repeat(MAX_ADMIN_PASSWORD_LENGTH), { plain: long })).toBe(false);
  });
});
