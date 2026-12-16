'use client';

import { useEffect, useRef } from 'react';
import { trackFeature } from '@/lib/analytics';

export default function PageViewTracker({
  action,
}: {
  action: 'search' | 'about' | 'whats-new';
}) {
  const tracked = useRef(false);
  useEffect(() => {
    if (tracked.current) return;
    tracked.current = true;
    trackFeature('page', action);
  }, [action]);
  return null;
}
