'use client';

import React from 'react';
import { BarChart3, Download, MousePointerClick } from 'lucide-react';
import type { AnalyticsData } from './types';
import { downloadCsv } from './analyticsUtils';
import { FeatureUsageTable, SearchOptionUsage } from './AnalyticsTables';
import { Button } from './ui';

export default function AnalyticsUsageSections({
  data,
  days,
}: {
  data: AnalyticsData;
  days: number;
}) {
  const totals = data.totals;

  return (
    <>
      <section className="ac-card">
        <div className="ac-card-header">
          <span className="ac-card-header-icon"><BarChart3 size={15} /></span>
          <h2>Search filter usage</h2>
        </div>
        <p className="ac-tiny ac-subtle" style={{ marginTop: -8, marginBottom: 12 }}>
          Which search controls were used, as a share of all searches in this range. Counts begin with the
          release that added filter instrumentation.
        </p>
        <SearchOptionUsage rows={data.search_options ?? []} totalSearches={totals.searches} />
      </section>

      <section className="ac-card">
        <div className="ac-card-header">
          <span className="ac-card-header-icon"><MousePointerClick size={15} /></span>
          <h2>Feature usage</h2>
          <div className="ac-card-actions">
            <Button
              size="sm"
              variant="ghost"
              icon={<Download size={12} />}
              onClick={() =>
                downloadCsv(
                  `palpal-features-${days}d.csv`,
                  ['feature', 'action', 'events', 'per_100_searches', 'visitor_days'],
                  (data.features ?? []).map((row) => [
                    row.feature,
                    row.action,
                    row.events,
                    totals.searches ? Number(((row.events / totals.searches) * 100).toFixed(2)) : '',
                    row.unique_visitor_days,
                  ]),
                )
              }
            >
              CSV
            </Button>
          </div>
        </div>
        <p className="ac-tiny ac-subtle" style={{ marginTop: -8, marginBottom: 12 }}>
          Fixed event counts only (no free text or identifiers). Visitor-days are approximate daily unique
          visitors summed across days, the same way searcher-days work above.
        </p>
        <FeatureUsageTable rows={data.features ?? []} totalSearches={totals.searches} />
      </section>
    </>
  );
}
