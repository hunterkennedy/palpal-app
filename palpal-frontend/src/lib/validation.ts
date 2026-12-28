import 'server-only';
import { z } from 'zod';

/**
 * Extract the client IP for rate-limiting.
 *
 * In production the app sits behind a reverse proxy/tunnel. Only a single
 * explicitly trusted header is consulted in production (default
 * `CF-Connecting-IP`, set by Cloudflare Tunnel which overwrites any client
 * supplied value). Set `TRUSTED_PROXY_HEADER` to `cf-connecting-ip`,
 * `x-real-ip`, `x-forwarded-for`, or `none` to match your proxy. Client
 * controlled fallback headers are never consulted in production; in local
 * development we keep the fallback chain only when the variable is unset so
 * dev servers work without a proxy.
 *
 * Invalid/unknown configured values fail closed at runtime (`none` ->
 * anonymous IP; startup validation rejects them outright). Values are
 * length-limited so a hostile header cannot bloat rate-limit keys.
 */
export const TRUSTED_PROXY_HEADERS = [
  'cf-connecting-ip',
  'x-real-ip',
  'x-forwarded-for',
  'none',
] as const;
export type TrustedProxyHeader = (typeof TRUSTED_PROXY_HEADERS)[number];

export function normalizeTrustedProxyHeader(
  value: string | undefined | null,
): TrustedProxyHeader | null {
  const configured = value?.trim().toLowerCase();
  if (!configured) return null;
  return (TRUSTED_PROXY_HEADERS as readonly string[]).includes(configured)
    ? (configured as TrustedProxyHeader)
    : null;
}

export function resolveTrustedProxyHeader(
  env: Record<string, string | undefined> = process.env,
): TrustedProxyHeader | 'dev-fallback' {
  const raw = env.TRUSTED_PROXY_HEADER?.trim();
  if (raw) {
    return normalizeTrustedProxyHeader(raw) ?? 'none';
  }
  return env.NODE_ENV === 'production' ? 'cf-connecting-ip' : 'dev-fallback';
}

function validIp(value: string | null | undefined): string | null {
  const trimmed = value?.trim();
  if (!trimmed || trimmed.length > 64 || /[\s,]/.test(trimmed)) return null;
  return trimmed;
}

function lastForwardedHop(headers: Headers): string | null {
  const xff = headers.get('x-forwarded-for');
  if (!xff) return null;
  const hops = xff.split(',').map((h) => h.trim()).filter(Boolean);
  if (!hops.length) return null;
  return hops[hops.length - 1].slice(0, 64);
}

export function getClientIpFromHeaders(headers: Headers): string {
  const mode = resolveTrustedProxyHeader();
  if (mode === 'none') return 'anonymous';
  if (mode === 'dev-fallback') {
    return (
      validIp(headers.get('cf-connecting-ip')) ??
      validIp(headers.get('x-real-ip')) ??
      lastForwardedHop(headers) ??
      'anonymous'
    );
  }
  if (mode === 'cf-connecting-ip') {
    return validIp(headers.get('cf-connecting-ip')) ?? 'anonymous';
  }
  if (mode === 'x-real-ip') {
    return validIp(headers.get('x-real-ip')) ?? 'anonymous';
  }
  return lastForwardedHop(headers) ?? 'anonymous';
}

export function getClientIp(request: Request): string {
  return getClientIpFromHeaders(request.headers);
}

export const searchSchema = z.object({
  q: z.string()
    .min(1, 'Search query is required')
    .max(500, 'Search query too long'),
  limit: z.number()
    .int('Limit must be an integer')
    .min(1, 'Limit must be at least 1')
    .max(100, 'Limit cannot exceed 100')
    .default(10)
});

export const rateLimitMap = new Map<string, { count: number; resetTime: number }>();
let lastPrune = Date.now();

export function checkRateLimit(ip: string, maxRequests = 100, windowMs = 60000): boolean {
  const now = Date.now();

  // Prune expired entries every 5 minutes to prevent unbounded growth
  if (now - lastPrune > 5 * 60 * 1000) {
    for (const [key, val] of rateLimitMap) {
      if (now > val.resetTime) rateLimitMap.delete(key);
    }
    lastPrune = now;
  }

  const userLimit = rateLimitMap.get(ip);

  if (!userLimit || now > userLimit.resetTime) {
    rateLimitMap.set(ip, { count: 1, resetTime: now + windowMs });
    return true;
  }

  if (userLimit.count >= maxRequests) {
    return false;
  }

  userLimit.count++;
  return true;
}

export function sanitizeInput(input: string): string {
  // Search queries are plain text, not HTML. Do not strip tag-like substrings:
  // legitimate searches such as `a < b` or `x<b` must survive intact. Remove
  // non-whitespace control characters and trim only. Output is JSON-encoded
  // and React-escaped, SQL uses bound parameters, and callers still enforce
  // the length/empty validation in searchSchema.
  return input
    .replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]/g, '')
    .trim();
}