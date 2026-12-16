/**
 * Restrictive CORS helper for the public read-only API routes.
 *
 * Cross-origin access is disabled unless the request Origin is explicitly
 * listed in ALLOWED_ORIGINS (comma-separated). Same-origin requests don't need
 * CORS headers and work regardless. Never echo an unlisted origin and never
 * return the literal "null" allow-origin (which matches sandboxed origins).
 */
function allowedOrigins(): string[] {
  const configured = (process.env.ALLOWED_ORIGINS ?? '')
    .split(',')
    .map((origin) => origin.trim())
    .filter(Boolean);

  if (process.env.NODE_ENV !== 'production') {
    for (const origin of ['http://localhost:3000', 'http://localhost:3001']) {
      if (!configured.includes(origin)) configured.push(origin);
    }
  }
  return configured;
}

export function buildCorsHeaders(
  origin: string | null,
  methods = 'GET, OPTIONS',
  allowedHeaders = 'Content-Type',
): Record<string, string> {
  const headers: Record<string, string> = { Vary: 'Origin' };

  if (!origin) return headers;
  if (!allowedOrigins().includes(origin)) return headers;

  headers['Access-Control-Allow-Origin'] = origin;
  headers['Access-Control-Allow-Methods'] = methods;
  headers['Access-Control-Allow-Headers'] = allowedHeaders;
  headers['Access-Control-Max-Age'] = '86400';
  return headers;
}
