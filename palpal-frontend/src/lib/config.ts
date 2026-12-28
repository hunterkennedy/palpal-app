import 'server-only';
import { getAdminCredentialsFromEnv } from './adminPassword';
import { resolveSecret } from './serverSecrets';
import { normalizeTrustedProxyHeader } from './validation';

/**
 * Fail-fast validation for required server-side secrets.
 *
 * Called once from instrumentation.ts when the Node.js server boots (skipped
 * during `next build`). Rejects missing values, known example placeholders,
 * and obviously weak secrets so a copied `.env.example` cannot run in prod.
 */

const PLACEHOLDER_PREFIXES = [
  'changeme',
  'change-me',
  'change_me',
  'replace-',
  'replace_',
  'your-',
  'your_',
  'example',
  'placeholder',
];
const PLACEHOLDER_VALUES = new Set([
  'changeme',
  'admin',
  'password',
  'secret',
  'test',
  'dev',
  'example',
]);

export function isPlaceholderSecret(value: string | undefined | null): boolean {
  if (!value) return true;
  const cleaned = value.trim().toLowerCase();
  if (!cleaned) return true;
  if (PLACEHOLDER_VALUES.has(cleaned)) return true;
  return PLACEHOLDER_PREFIXES.some((prefix) => cleaned.startsWith(prefix));
}

export function validateRuntimeConfig(env: Record<string, string | undefined> = process.env): string[] {
  const errors: string[] = [];

  const conductorUrl = env.CONDUCTOR_URL;
  if (isPlaceholderSecret(conductorUrl)) {
    errors.push('CONDUCTOR_URL is missing or still set to an example placeholder');
  }

  const required: Array<[string, number]> = [
    ['CONDUCTOR_ADMIN_KEY', 16],
    ['JWT_SECRET', 32],
  ];
  for (const [name, minLength] of required) {
    const resolved = resolveSecret(name, env);
    if (resolved && 'error' in resolved) {
      errors.push(resolved.error);
      continue;
    }
    const value = resolved?.value;
    if (isPlaceholderSecret(value)) {
      errors.push(`${name} is missing or still set to an example placeholder`);
    } else if (value!.length < minLength) {
      errors.push(`${name} must be at least ${minLength} characters`);
    }
  }

  const adminCredentials = getAdminCredentialsFromEnv(env);
  if (adminCredentials.error) {
    errors.push(adminCredentials.error);
  } else if (!adminCredentials.hash) {
    if (isPlaceholderSecret(adminCredentials.plain)) {
      errors.push('ADMIN_PASSWORD_HASH is not set (and ADMIN_PASSWORD is missing or an example placeholder)');
    } else if (adminCredentials.plain!.length < 8) {
      errors.push('ADMIN_PASSWORD must be at least 8 characters');
    }
  }

  const trustedProxyHeader = env.TRUSTED_PROXY_HEADER?.trim();
  if (trustedProxyHeader && !normalizeTrustedProxyHeader(trustedProxyHeader)) {
    errors.push(
      'TRUSTED_PROXY_HEADER must be one of cf-connecting-ip, x-real-ip, x-forwarded-for, or none',
    );
  }

  return errors;
}

export function assertRuntimeConfig(env: Record<string, string | undefined> = process.env): void {
  if (env.NEXT_PHASE === 'phase-production-build') return;
  const errors = validateRuntimeConfig(env);
  if (errors.length > 0) {
    throw new Error(
      `Refusing to start with insecure configuration:\n  - ${errors.join('\n  - ')}`,
    );
  }
  const adminCredentials = getAdminCredentialsFromEnv(env);
  if (!adminCredentials.error && !adminCredentials.hash && adminCredentials.plain) {
    console.warn(
      'ADMIN_PASSWORD is set in plaintext — prefer ADMIN_PASSWORD_HASH (see npm run hash-password).',
    );
  }
}
