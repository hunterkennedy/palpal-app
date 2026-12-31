'use client';

import { useEffect, useState } from 'react';
import { usePathname } from 'next/navigation';
import { WifiOff } from 'lucide-react';

export default function OfflineBanner() {
  const pathname = usePathname();
  const [offline, setOffline] = useState(false);

  useEffect(() => {
    const update = () => setOffline(!navigator.onLine);
    update();
    window.addEventListener('online', update);
    window.addEventListener('offline', update);
    return () => {
      window.removeEventListener('online', update);
      window.removeEventListener('offline', update);
    };
  }, []);

  if (pathname?.startsWith('/admin') || !offline) return null;

  return (
    <div
      role="status"
      aria-live="polite"
      className="w-full px-4 py-2 text-center text-sm flex items-center justify-center gap-2"
      style={{
        background: 'var(--surface-elevated)',
        color: 'var(--text-secondary)',
        borderBottom: '1px solid var(--border-primary)',
      }}
    >
      <WifiOff className="w-4 h-4 flex-shrink-0" aria-hidden="true" />
      <span>You&apos;re offline. Saved clips and recent searches still work; search needs a connection.</span>
    </div>
  );
}
