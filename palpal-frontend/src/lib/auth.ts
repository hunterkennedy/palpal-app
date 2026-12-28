import 'server-only';
import { createHmac, timingSafeEqual } from 'crypto';
import { SignJWT, jwtVerify } from 'jose';
import { getSecret } from './serverSecrets';
import { getAdminCredentialsFromEnv } from './adminPassword';

const ISSUER = 'palpal-admin';
const AUDIENCE = 'palpal-admin';
const ALGORITHM = 'HS256';

export const ADMIN_SESSION_SECONDS = 60 * 60 * 12; // 12 hours

function getJwtSecret(): Uint8Array {
  const s = getSecret('JWT_SECRET');
  if (!s) throw new Error('JWT_SECRET is not set');
  return new TextEncoder().encode(s);
}

/**
 * Binds a session token to the current admin credential material. Changing
 * ADMIN_PASSWORD_HASH (or the legacy ADMIN_PASSWORD) makes every previously
 * issued token fail verification.
 */
function getPasswordFingerprint(): string | null {
  const secret = getSecret('JWT_SECRET');
  if (!secret) return null;
  const credentials = getAdminCredentialsFromEnv();
  // Misconfigured hash credentials fail closed: no fingerprint means no token
  // can be created or verified, and plaintext is not consulted.
  if (credentials.error) return null;
  const material = credentials.hash ?? credentials.plain;
  if (!material) return null;
  const domain = credentials.hash ? 'admin-password-hash' : 'admin-password';
  return createHmac('sha256', secret)
    .update(`${domain}:${material}`)
    .digest('base64url');
}

export async function createAdminToken(): Promise<string> {
  const fingerprint = getPasswordFingerprint();
  if (!fingerprint) throw new Error('ADMIN_PASSWORD_HASH or ADMIN_PASSWORD is not set');

  return new SignJWT({ role: 'admin', pwv: fingerprint })
    .setProtectedHeader({ alg: ALGORITHM })
    .setIssuer(ISSUER)
    .setAudience(AUDIENCE)
    .setIssuedAt()
    .setExpirationTime(`${ADMIN_SESSION_SECONDS}s`)
    .sign(getJwtSecret());
}

export async function verifyAdminToken(token: string): Promise<boolean> {
  try {
    const expectedFingerprint = getPasswordFingerprint();
    if (!expectedFingerprint) return false;

    const { payload } = await jwtVerify(token, getJwtSecret(), {
      algorithms: [ALGORITHM],
      issuer: ISSUER,
      audience: AUDIENCE,
    });
    if (payload.role !== 'admin' || typeof payload.pwv !== 'string') return false;

    const actual = Buffer.from(payload.pwv);
    const expected = Buffer.from(expectedFingerprint);
    return actual.length === expected.length && timingSafeEqual(actual, expected);
  } catch {
    return false;
  }
}
