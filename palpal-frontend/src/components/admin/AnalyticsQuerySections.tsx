'use client';

import React from 'react';
import { AlertTriangle, Search } from 'lucide-react';
import type { AnalyticsData } from './types';
import { downloadCsv } from './analyticsUtils';
import QueryTable from './QueryTable';

export default function AnalyticsQuerySections({
  data,
  days,
}: {
  data: AnalyticsData;
  days: number;
}) {
  return (
    <>
      <div className="ac-grid ac-grid-2" style={{ alignItems: 'start' }}>
        <section className="ac-card">
          <div className="ac-card-header">
            <span className="ac-card-header-icon"><Search size={15} /></span>
            <h2>Top searches</h2>
          </div>
          <QueryTable
            rows={data.top_queries}
            mode="top"
            onExport={() =>
              downloadCsv(
                `palpal-queries-${days}d.csv`,
                ['query', 'searches', 'zero_result_searches', 'zero_result_rate'],
                data.top_queries.map((row) => [
                  row.query,
                  row.searches,
                  row.zero_result_searches,
                  row.zero_result_rate ?? (row.searches ? row.zero_result_searches / row.searches : 0),
                ]),
              )
            }
          />
        </section>

        <section className="ac-card">
          <div className="ac-card-header">
            <span className="ac-card-header-icon"><AlertTriangle size={15} /></span>
            <h2>Zero-result searches</h2>
          </div>
          <QueryTable
            rows={data.zero_result_queries}
            mode="zero"
            onExport={() =>
              downloadCsv(
                `palpal-zero-results-${days}d.csv`,
                ['query', 'zero_result_searches', 'searches', 'zero_result_rate'],
                data.zero_result_queries.map((row) => [
                  row.query,
                  row.zero_result_searches,
                  row.searches,
                  row.zero_result_rate ?? (row.searches ? row.zero_result_searches / row.searches : 0),
                ]),
              )
            }
          />
        </section>
      </div>

      <section className="ac-card">
        <div className="ac-card-header">
          <span className="ac-card-header-icon"><Search size={15} /></span>
          <h2>Query tuning candidates</h2>
        </div>
        <p className="ac-tiny ac-subtle" style={{ marginTop: -8, marginBottom: 12 }}>
          Queries with zero results, few results (1&ndash;5), or spelling corrections applied.
          Use these to add synonyms, tune corrections, or check missing content.
        </p>
        <QueryTable
          rows={data.tuning_queries ?? []}
          mode="tuning"
          onExport={() =>
            downloadCsv(
              `palpal-query-tuning-${days}d.csv`,
              ['query', 'searches', 'zero_result_searches', 'low_result_searches', 'corrected_searches', 'zero_result_rate'],
              (data.tuning_queries ?? []).map((row) => [
                row.query,
                row.searches,
                row.zero_result_searches,
                row.low_result_searches ?? 0,
                row.corrected_searches ?? 0,
                row.zero_result_rate ?? (row.searches ? row.zero_result_searches / row.searches : 0),
              ]),
            )
          }
        />
      </section>
    </>
  );
}
