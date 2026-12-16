/**
 * Validate and encode catch-all proxy path segments so a request can never
 * escape the intended upstream prefix (e.g. /admin or /worker).
 */
export function buildAdminUpstreamPath(parts: string[]): string | null {
  if (!parts.length) return null;
  const clean: string[] = [];
  for (const part of parts) {
    if (
      !part ||
      part === '.' ||
      part === '..' ||
      part.includes('/') ||
      part.includes('\\') ||
      part.includes('\0')
    ) {
      return null;
    }
    clean.push(encodeURIComponent(part));
  }
  return clean.join('/');
}

const WORKER_PATH_RE =
  /^(?:jobs\/next|jobs\/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\/(?:complete|fail|progress)|heartbeat)$/;

export function isAllowedWorkerPath(joinedPath: string): boolean {
  return WORKER_PATH_RE.test(joinedPath);
}
