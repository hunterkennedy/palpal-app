'use client';

import React, { useMemo } from 'react';
import type { AnalyticsDailyPoint } from './types';
import { EmptyState, fmtNumber } from './ui';

export default function DailyChart({ daily }: { daily: AnalyticsDailyPoint[] }) {
  const max = useMemo(
    () => Math.max(1, ...daily.map((point) => Math.max(point.searches, point.opens))),
    [daily],
  );
  const labelStep = Math.max(1, Math.ceil(daily.length / 8));

  if (!daily.length) {
    return <EmptyState title="No daily data yet" detail="Searches will appear here as they happen." />;
  }

  return (
    <div className="ac-chart" role="img" aria-label="Daily searches and result opens">
      {daily.map((point, index) => (
        <div
          className="ac-chart-day"
          key={point.day}
          title={`${point.day}: ${fmtNumber(point.searches)} searches, ${fmtNumber(point.unique_searchers)} unique searchers, ${fmtNumber(point.opens)} opens`}
        >
          <div className="ac-chart-bars">
            <span
              className="ac-chart-bar"
              style={{ height: `${Math.max(1, (point.searches / max) * 100)}%` }}
            />
            <span
              className="ac-chart-bar is-opens"
              style={{ height: `${Math.max(1, (point.opens / max) * 100)}%` }}
            />
          </div>
          {index % labelStep === 0 || index === daily.length - 1 ? (
            <span className="ac-chart-label">{point.day.slice(5)}</span>
          ) : null}
        </div>
      ))}
    </div>
  );
}
