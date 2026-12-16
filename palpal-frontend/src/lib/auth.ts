import { createHmac, timingSafeEqual } from 'crypto';
import { SignJWT, jwtVerify } from 'jose';

const ISSUER = 'palpal-admin';
const AUDIENCE = 'palpal-admin';
const ALGORITHM = 'HS256';

export const ADMIN_SESSION_SECONDS = 60 * 60 * 12; // 12 hours

function getSecret(): Uint8Array {
  const s = process.env.JWT_SECRET;
  if (!s) throw new Error('JWT_SECRET is not set');
  return new TextEncoder().encode(s);
}

/**
 * Binds a session token to the current admin password. Changing
 * ADMIN_PASSWORD makes every previously issued token fail verification.
 */
function getPasswordFingerprint(): string | null {
  const secret = process.env.JWT_SECRET;
  const password = process.env.ADMIN_PASSWORD;
  if (!secret || !password) return null;
  return createHmac('sha256', secret)
    .update(`admin-password:${password}`)
    .digest('base64url');
}

export async function createAdminToken(): Promise<string> {
  const fingerprint = getPasswordFingerprint();
  if (!fingerprint) throw new Error('ADMIN_PASSWORD is not set');

  return new SignJWT({ role: 'admin', pwv: fingerprint })
    .setProtectedHeader({ alg: ALGORITHM })
    .setIssuer(ISSUER)
    .setAudience(AUDIENCE)
    .setIssuedAt()
    .setExpirationTime(`${ADMIN_SESSION_SECONDS}s`)
    .sign(getSecret());
}

export async function verifyAdminToken(token: string): Promise<boolean> {
  try {
    const expectedFingerprint = getPasswordFingerprint();
    if (!expectedFingerprint) return false;

    const { payload } = await jwtVerify(token, getSecret(), {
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
