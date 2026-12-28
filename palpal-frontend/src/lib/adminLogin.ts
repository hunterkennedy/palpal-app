import 'server-only';
import {
  MAX_ADMIN_PASSWORD_LENGTH,
  getAdminCredentialsFromEnv,
  verifyAdminPassword,
  type AdminCredentials,
} from './adminPassword';
import { checkAdminRateLimit, resetAdminRateLimit } from './adminRateLimit';

export const ADMIN_LOGIN_IP_LIMIT = 8;
export const ADMIN_LOGIN_GLOBAL_LIMIT = 100;
export const ADMIN_LOGIN_WINDOW_MS = 15 * 60_000;
export const ADMIN_LOGIN_GLOBAL_KEY = 'admin:login:global';

export type AdminLoginOutcome = 'ok' | 'rate' | 'invalid';

export function adminLoginRateKey(ip: string): string {
  return `admin:login:${ip}`;
}

/**
 * Check rate limits and verify an admin login attempt.
 *
 * The per-IP bucket is checked first so an already-blocked IP cannot keep
 * consuming the shared global bucket. Only real password attempts (non-empty
 * and within the length cap) are counted against the global bucket, and a
 * successful login clears both the per-IP and global buckets.
 */
export function attemptAdminLogin(
  ip: string,
  password: string,
  credentials: AdminCredentials = getAdminCredentialsFromEnv(),
): AdminLoginOutcome {
  const rateKey = adminLoginRateKey(ip);
  const perIp = checkAdminRateLimit(rateKey, ADMIN_LOGIN_IP_LIMIT, ADMIN_LOGIN_WINDOW_MS);
  if (!perIp.ok) return 'rate';

  if (!password || password.length > MAX_ADMIN_PASSWORD_LENGTH) return 'invalid';
  if (credentials.error) return 'invalid';

  const globalAttempt = checkAdminRateLimit(
    ADMIN_LOGIN_GLOBAL_KEY,
    ADMIN_LOGIN_GLOBAL_LIMIT,
    ADMIN_LOGIN_WINDOW_MS,
  );
  if (!globalAttempt.ok) return 'rate';

  if (!verifyAdminPassword(password, credentials)) return 'invalid';

  resetAdminRateLimit(rateKey);
  resetAdminRateLimit(ADMIN_LOGIN_GLOBAL_KEY);
  return 'ok';
}
