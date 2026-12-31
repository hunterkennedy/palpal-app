'use client';

import { useEffect, useState } from 'react';
import {
  getAnalyticsOptOutPreference,
  hasBrowserPrivacySignal,
  setAnalyticsOptOut,
} from '@/lib/analytics';

export default function AnalyticsOptOutControl() {
  const [analyticsOptOut, setAnalyticsOptOutState] = useState<boolean | null>(null);
  const [privacySignal, setPrivacySignal] = useState(false);
  const [announcement, setAnnouncement] = useState('');

  useEffect(() => {
    setAnalyticsOptOutState(getAnalyticsOptOutPreference());
    setPrivacySignal(hasBrowserPrivacySignal());
  }, []);

  const toggleAnalytics = () => {
    if (analyticsOptOut === null || privacySignal) return;
    const next = !analyticsOptOut;
    setAnalyticsOptOut(next);
    setAnalyticsOptOutState(next);
    setAnnouncement(
      next
        ? 'Analytics is now off for this browser.'
        : 'Analytics is now on for this browser.',
    );
  };

  const analyticsOff = privacySignal || analyticsOptOut === true;

  return (
    <div
      className="rounded-2xl border p-4 mt-5"
      style={{
        borderColor: 'rgba(255,255,255,0.1)',
        background: 'rgba(255,255,255,0.03)',
      }}
    >
      <div className="flex flex-col sm:flex-row sm:items-center gap-3 sm:justify-between">
        <div>
          <p className="text-sm font-semibold" style={{ color: 'var(--text-primary)' }}>
            Analytics for this browser: {analyticsOptOut === null ? 'checking…' : analyticsOff ? 'off' : 'on'}
          </p>
          <p className="text-xs mt-1" style={{ color: 'var(--text-secondary)' }}>
            {privacySignal
              ? 'Your browser is sending Global Privacy Control or Do Not Track, so analytics is off regardless of this setting.'
              : analyticsOptOut
                ? 'Future searches from this browser will not be recorded.'
                : 'You can turn analytics off for this browser at any time.'}
          </p>
        </div>
        <button
          type="button"
          className="btn-secondary cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
          onClick={toggleAnalytics}
          disabled={analyticsOptOut === null || privacySignal}
        >
          {analyticsOptOut === null
            ? 'Checking…'
            : privacySignal
              ? 'Browser signal active'
              : analyticsOptOut
                ? 'Turn analytics back on'
                : 'Turn off analytics'}
        </button>
      </div>
      <span className="sr-only" role="status" aria-live="polite" aria-atomic="true">
        {announcement}
      </span>
      <p className="text-xs mt-3" style={{ color: 'var(--text-secondary)' }}>
        This choice is stored only in this browser&apos;s local storage. It does not affect other devices. Because
        analytics records are aggregate and unlinked, I cannot identify or delete a specific person&apos;s past
        records, but future searches from this browser will not be recorded after you opt out.
      </p>
    </div>
  );
}
