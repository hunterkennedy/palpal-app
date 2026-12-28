import { after } from 'next/server';

/**
 * Schedule non-critical work to run after the response has been sent.
 *
 * Next.js `after()` throws when called outside a request scope (direct route
 * invocation in unit tests/scripts). In that case start the task immediately
 * without waiting for it, preserving fire-and-forget semantics.
 */
export function scheduleAfterResponse(task: () => Promise<void> | void): void {
  try {
    after(task);
  } catch {
    try {
      void Promise.resolve(task()).catch(() => {});
    } catch {
      // Background tasks must never throw into the route handler.
    }
  }
}
