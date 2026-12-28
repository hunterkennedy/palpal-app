import 'server-only';
import { randomBytes, scryptSync, timingSafeEqual } from 'crypto';
import { safeCompare } from './safeCompare';

/**
 * Admin password verification helpers.
 *
 * The preferred deployment stores only a scrypt hash in ADMIN_PASSWORD_HASH
 * (format: scrypt:N:r:p:saltB64url:hashB64url — colon-delimited so `.env`
 * loaders never treat `$` as variable expansion), so the frontend never needs
 * the plaintext password in its environment. A plaintext ADMIN_PASSWORD is
 * still accepted as a deprecated fallback for existing deployments.
 */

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
  if (!password) return false;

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
