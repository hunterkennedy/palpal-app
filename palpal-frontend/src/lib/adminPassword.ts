import 'server-only';
import { randomBytes, scryptSync, timingSafeEqual } from 'crypto';
import { safeCompare } from './safeCompare';
import { resolveSecret } from './serverSecrets';

/**
 * Admin password verification helpers.
 *
 * The preferred deployment stores only a scrypt hash in ADMIN_PASSWORD_HASH
 * (format: scrypt:N:r:p:saltB64url:hashB64url — colon-delimited so `.env`
 * loaders never treat `$` as variable expansion), so the frontend never needs
 * the plaintext password in its environment. A plaintext ADMIN_PASSWORD is
 * still accepted as a deprecated fallback for existing deployments, but only
 * when no hash is configured.
 */

export const MAX_ADMIN_PASSWORD_LENGTH = 1024;

export interface AdminCredentials {
  hash?: string;
  plain?: string;
  error?: string;
}

const INVALID_HASH_ERROR =
  'ADMIN_PASSWORD_HASH is not a valid scrypt hash (generate one with npm run hash-password)';

function isAdminHashConfigured(env: Record<string, string | undefined>): boolean {
  if (env.ADMIN_PASSWORD_HASH_FILE?.trim()) return true;
  const raw = env.ADMIN_PASSWORD_HASH;
  return typeof raw === 'string' && raw.trim() !== '';
}

/**
 * Resolve the admin login credential material from the environment.
 *
 * A valid ADMIN_PASSWORD_HASH(_FILE) wins: plaintext ADMIN_PASSWORD(_FILE) is
 * ignored entirely, including unreadable/empty plaintext files. If a hash is
 * configured but cannot be read, is empty, or is malformed we fail closed and
 * never fall back to plaintext. Plaintext remains supported only when no hash
 * is configured at all (local development / legacy deployments).
 */
export function getAdminCredentialsFromEnv(
  env: Record<string, string | undefined> = process.env,
): AdminCredentials {
  if (isAdminHashConfigured(env)) {
    const resolvedHash = resolveSecret('ADMIN_PASSWORD_HASH', env);
    if (!resolvedHash) {
      return { error: 'ADMIN_PASSWORD_HASH is not set' };
    }
    if ('error' in resolvedHash) return { error: resolvedHash.error };
    const hash = resolvedHash.value.trim();
    if (!hash) return { error: 'ADMIN_PASSWORD_HASH is empty' };
    if (!isValidAdminPasswordHash(hash)) return { error: INVALID_HASH_ERROR };
    return { hash };
  }

  const resolvedPlain = resolveSecret('ADMIN_PASSWORD', env);
  if (resolvedPlain && 'error' in resolvedPlain) {
    return { error: resolvedPlain.error };
  }
  const plain = resolvedPlain && 'value' in resolvedPlain ? resolvedPlain.value : undefined;
  return plain ? { plain } : {};
}

const DEFAULT_N = 16384;
const DEFAULT_R = 8;
const DEFAULT_P = 1;
const KEY_LENGTH = 64;
const MAX_MEM = 256 * 1024 * 1024;

interface ParsedHash {
  N: number;
  r: number;
  p: number;
  salt: Buffer;
  hash: Buffer;
}

function parseAdminPasswordHash(value: string): ParsedHash | null {
  const parts = value.split(':');
  if (parts.length !== 6 || parts[0] !== 'scrypt') return null;
  const [, nStr, rStr, pStr, saltB64, hashB64] = parts;
  const N = Number(nStr);
  const r = Number(rStr);
  const p = Number(pStr);
  if (!Number.isInteger(N) || N < 16384 || N > 1 << 20 || (N & (N - 1)) !== 0) return null;
  if (!Number.isInteger(r) || r < 8 || r > 32) return null;
  if (!Number.isInteger(p) || p < 1 || p > 16) return null;

  const salt = Buffer.from(saltB64, 'base64url');
  const hash = Buffer.from(hashB64, 'base64url');
  if (salt.length < 16 || hash.length < 32) return null;
  // Reject non-canonical encodings that Buffer.from() silently repaired.
  if (salt.toString('base64url') !== saltB64 || hash.toString('base64url') !== hashB64) return null;
  return { N, r, p, salt, hash };
}

export function isValidAdminPasswordHash(value: string): boolean {
  return parseAdminPasswordHash(value.trim()) !== null;
}

export function hashAdminPassword(password: string): string {
  const salt = randomBytes(16);
  const hash = scryptSync(password.normalize('NFKC'), salt, KEY_LENGTH, {
    N: DEFAULT_N,
    r: DEFAULT_R,
    p: DEFAULT_P,
    maxmem: MAX_MEM,
  });
  return `scrypt:${DEFAULT_N}:${DEFAULT_R}:${DEFAULT_P}:${salt.toString('base64url')}:${hash.toString('base64url')}`;
}

export function verifyAdminPassword(
  password: string,
  credentials: { hash?: string | null; plain?: string | null },
): boolean {
  // Bound input before scrypt so oversized submissions cannot force expensive
  // derivations.
  if (!password || password.length > MAX_ADMIN_PASSWORD_LENGTH) return false;

  const hashValue = credentials.hash?.trim();
  if (hashValue) {
    const parsed = parseAdminPasswordHash(hashValue);
    if (!parsed) return false;
    try {
      const derived = scryptSync(password.normalize('NFKC'), parsed.salt, parsed.hash.length, {
        N: parsed.N,
        r: parsed.r,
        p: parsed.p,
        maxmem: MAX_MEM,
      });
      return derived.length === parsed.hash.length && timingSafeEqual(derived, parsed.hash);
    } catch {
      return false;
    }
  }

  if (credentials.plain) {
    return safeCompare(password, credentials.plain);
  }
  return false;
}
