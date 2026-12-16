import { z } from 'zod';

/**
 * Extract the client IP for rate-limiting.
 *
 * In production the app sits behind a Cloudflare Tunnel, which sets
 * `CF-Connecting-IP` to the real client address and overwrites any value the
 * client supplied. Prefer that header. Only fall back to forwarded-IP headers
 * for local/development requests where Cloudflare is not in front (the
 * production port is bound to 127.0.0.1, so only the local proxy can reach it).
 * Values are length-limited so a hostile header cannot bloat rate-limit keys.
 */
export function getClientIpFromHeaders(headers: Headers): string {
  const cfIp = headers.get('cf-connecting-ip')?.trim();
  if (cfIp && cfIp.length <= 64 && !/[\s,]/.test(cfIp)) return cfIp;

  const realIp = headers.get('x-real-ip')?.trim();
  if (realIp && realIp.length <= 64 && !/[\s,]/.test(realIp)) return realIp;

  const xff = headers.get('x-forwarded-for');
  if (xff) {
    const hops = xff.split(',').map(h => h.trim()).filter(Boolean);
    if (hops.length) return hops[hops.length - 1].slice(0, 64);
  }
  return 'anonymous';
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
  return input
    .replace(/<script[^>]*>.*?<\/script>/gi, '') // Remove script tags
    .replace(/<[^>]*>/g, '') // Remove HTML tags
    .trim();
}