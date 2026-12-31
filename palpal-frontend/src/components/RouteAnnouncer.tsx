'use client';

import { useEffect, useRef, useState } from 'react';
import { usePathname } from 'next/navigation';

/**
 * Announces client-side route changes to screen readers and moves focus to the
 * new page's main landmark (standard SPA accessibility behavior).
 */
export default function RouteAnnouncer() {
  const pathname = usePathname();
  const [message, setMessage] = useState('');
  const initialPathRef = useRef<string | null>(null);

  useEffect(() => {
    if (!pathname || pathname.startsWith('/admin')) return;
    if (initialPathRef.current === null) {
      initialPathRef.current = pathname;
      return;
    }
    if (initialPathRef.current === pathname) return;
    initialPathRef.current = pathname;

    const timer = window.setTimeout(() => {
      const main = document.getElementById('main-content');
      const heading = main?.querySelector<HTMLElement>('h1');
      const label = heading?.textContent?.trim() || document.title.split(' - ')[0] || 'Page';
      setMessage(`Navigated to ${label}`);
      main?.focus({ preventScroll: true });
    }, 0);

    return () => window.clearTimeout(timer);
  }, [pathname]);

  if (pathname?.startsWith('/admin')) return null;

  return (
    <div
      role="status"
      aria-live="polite"
      aria-atomic="true"
      className="sr-only"
      data-testid="route-announcer"
    >
      {message}
    </div>
  );
}
