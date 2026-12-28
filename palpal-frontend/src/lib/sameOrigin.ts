/**
 * Browser evidence for same-origin analytics beacons.
 *
 * Browsers send `Sec-Fetch-Site: same-origin` on same-origin fetch/beacon
 * requests; require it and, if an Origin header is present, require it to
 * match the request Host. These headers can be forged by non-browser clients,
 * so this is defense in depth (rate limits, /api/analytics payload validation,
 * and GPC/DNT checks still apply), not authentication.
 */
export function isSameOriginAnalyticsRequest(request: Pick<Request, 'headers'>): boolean {
  if (request.headers.get('sec-fetch-site') !== 'same-origin') return false;
  const origin = request.headers.get('origin');
  if (!origin) return true;
  try {
    return new URL(origin).host === request.headers.get('host');
  } catch {
    return false;
  }
}
