'use client';

import React from 'react';
import { Download } from 'lucide-react';
import type { AnalyticsQuery } from './types';
import { pct } from './analyticsUtils';
import { Button, EmptyState, fmtNumber } from './ui';

export default function QueryTable({
  rows,
  mode,
  onExport,
}: {
  rows: AnalyticsQuery[];
  mode: 'top' | 'zero' | 'tuning';
  onExport: () => void;
}) {
  if (!rows.length) {
    return (
      <EmptyState
        title={
          mode === 'top'
            ? 'No searches in this range'
            : mode === 'zero'
              ? 'No zero-result searches'
              : 'No query tuning candidates'
        }
        detail={
          mode === 'top'
            ? 'Try a wider date range.'
            : mode === 'zero'
              ? 'Nothing needs an index/content fix here.'
              : 'Zero-result, low-result, and corrected searches will appear here.'
        }
      />
    );
  }

  return (
    <>
      <div className="ac-row" style={{ justifyContent: 'flex-end', marginBottom: 8 }}>
        <Button size="sm" variant="ghost" icon={<Download size={12} />} onClick={onExport}>
          CSV
        </Button>
      </div>
      <div className="ac-table-wrap">
        <table className="ac-table">
          <thead>
            <tr>
              <th>Query</th>
              <th>Searches</th>
              <th>Zero results</th>
              {mode === 'tuning' ? <th>Low results</th> : null}
              {mode === 'tuning' ? <th>Corrected</th> : null}
              <th>Zero-result rate</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => {
              const rate = row.zero_result_rate ?? (
                row.searches ? row.zero_result_searches / row.searches : 0
              );
              return (
                <tr key={row.query}>
                  <td><span className="ac-row-title">{row.query}</span></td>
                  <td className="ac-cell-mono">{fmtNumber(row.searches)}</td>
                  <td className="ac-cell-mono">{fmtNumber(row.zero_result_searches)}</td>
                  {mode === 'tuning' ? (
                    <td className="ac-cell-mono">{fmtNumber(row.low_result_searches ?? 0)}</td>
                  ) : null}
                  {mode === 'tuning' ? (
                    <td className="ac-cell-mono">{fmtNumber(row.corrected_searches ?? 0)}</td>
                  ) : null}
                  <td className="ac-cell-mono">{pct(rate)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </>
  );
}
