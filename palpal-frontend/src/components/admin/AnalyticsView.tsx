'use client';

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { BarChart3, Download, RefreshCw } from 'lucide-react';
import { useAdmin } from './AdminContext';
import { api } from './api';
import type { AnalyticsData } from './types';
import { RANGES, downloadCsv, pct } from './analyticsUtils';
import DailyChart from './DailyChart';
import AnalyticsQuerySections from './AnalyticsQuerySections';
import AnalyticsUsageSections from './AnalyticsUsageSections';
import AnalyticsPodcastSections from './AnalyticsPodcastSections';
import AnalyticsClipsSection from './AnalyticsClipsSection';
import { Button, Spinner, Stat, fmtNumber } from './ui';

export default function AnalyticsView({
  onOpenEpisode,
}: {
  onOpenEpisode?: (episodeId: string) => void;
}) {
  const admin = useAdmin();
  const [days, setDays] = useState(30);
  const [data, setData] = useState<AnalyticsData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    setError(null);
    try {
      const result = await api<AnalyticsData>(`/admin/analytics?days=${days}`, { signal });
      if (signal?.aborted) return;
      setData(result);
    } catch (err) {
      if (signal?.aborted) return;
      setError((err as Error).message);
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, [days]);

  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal);
    return () => controller.abort();
  }, [load]);

  const activeDays = useMemo(
    () => data?.daily.filter((point) => point.searches > 0).length ?? 0,
    [data],
  );

  const openPodcastEpisodes = useCallback(
    (podcastId: string) => {
      admin.navigate('episodes', {
        episodeFilters: {
          podcastId,
          status: 'all',
          site: 'all',
          q: '',
          page: 1,
        },
      });
    },
    [admin],
  );

  if (!data && loading) {
    return (
      <div className="ac-card" style={{ padding: 40, textAlign: 'center' }}>
        <Spinner size={20} />
      </div>
    );
  }

  if (!data) {
    return (
      <div className="ac-card" style={{ padding: 40, textAlign: 'center' }}>
        <div className="ac-empty-title">Could not load analytics</div>
        <div className="ac-empty-detail">{error || 'Unknown error'}</div>
        <div style={{ marginTop: 14 }}>
          <Button size="sm" icon={<RefreshCw size={12} />} onClick={() => void load()}>
            Retry
          </Button>
        </div>
      </div>
    );
  }

  const totals = data.totals;

  return (
    <div className="ac-stack">
      <div className="ac-toolbar" style={{ marginBottom: 0 }}>
        <div className="ac-tabs" style={{ marginBottom: 0 }}>
          {RANGES.map((range) => (
            <button
              key={range}
              type="button"
              className={`ac-tab ${days === range ? 'is-active' : ''}`}
              onClick={() => setDays(range)}
            >
              {range}d
            </button>
          ))}
        </div>
        <div className="ac-row-end ac-row">
          <span className="ac-tiny ac-subtle">
            {data.range.from} → {data.range.to} · {data.timezone.replace('_', ' ')}
          </span>
          <Button
            size="sm"
            variant="ghost"
            icon={loading ? <Spinner /> : <RefreshCw size={12} />}
            loading={loading}
            onClick={() => void load()}
          >
            Refresh
          </Button>
        </div>
      </div>

      {error ? (
        <div className="ac-callout is-danger">
          Could not refresh analytics: {error}
        </div>
      ) : null}

      <div className="ac-callout">
        <strong>Aggregate only.</strong> No IP addresses, user IDs, or individual events are stored.
        Unique searchers are approximate daily counts and are not linked across days, so the range
        figure below is searcher-days, not unique people.
      </div>

      <div className="ac-stats">
        <Stat
          label="searches"
          value={fmtNumber(totals.searches)}
          hint={`${fmtNumber(totals.avg_daily_searches)} / day`}
        />
        <Stat
          label="unique searchers / day"
          value={totals.avg_daily_unique_searchers.toFixed(1)}
          hint={`${fmtNumber(totals.unique_searcher_days)} searcher-days`}
          tone="blue"
        />
        <Stat
          label="result opens"
          value={fmtNumber(totals.opens)}
          hint="outbound watch links"
          tone="green"
        />
        <Stat
          label="zero-result rate"
          value={pct(totals.zero_result_rate)}
          hint={`${fmtNumber(totals.zero_result_searches)} searches`}
          tone={totals.zero_result_rate >= 0.2 ? 'yellow' : ''}
        />
        <Stat
          label="corrected queries"
          value={fmtNumber(totals.corrected_searches)}
          hint="spelling corrections applied"
        />
        <Stat
          label="active days"
          value={fmtNumber(activeDays)}
          hint={`of ${days}`}
        />
      </div>

      <section className="ac-card">
        <div className="ac-card-header">
          <span className="ac-card-header-icon"><BarChart3 size={15} /></span>
          <h2>Searches and opens</h2>
          <div className="ac-card-actions">
            <span className="ac-tiny ac-subtle"><span className="ac-legend-dot" /> searches</span>
            <span className="ac-tiny ac-subtle"><span className="ac-legend-dot is-opens" /> opens</span>
            <Button
              size="sm"
              variant="ghost"
              icon={<Download size={12} />}
              onClick={() =>
                downloadCsv(
                  `palpal-daily-${days}d.csv`,
                  ['day', 'searches', 'unique_searchers', 'zero_result_searches', 'corrected_searches', 'opens'],
                  data.daily.map((row) => [
                    row.day,
                    row.searches,
                    row.unique_searchers,
                    row.zero_result_searches,
                    row.corrected_searches,
                    row.opens,
                  ]),
                )
              }
            >
              CSV
            </Button>
          </div>
        </div>
        <DailyChart daily={data.daily} />
      </section>

      <AnalyticsQuerySections data={data} days={days} />
      <AnalyticsUsageSections data={data} days={days} />
      <AnalyticsPodcastSections
        data={data}
        days={days}
        onOpenPodcastEpisodes={openPodcastEpisodes}
      />
      <AnalyticsClipsSection data={data} days={days} onOpenEpisode={onOpenEpisode} />

      <div className="ac-row ac-tiny ac-subtle" style={{ justifyContent: 'space-between' }}>
        <span>
          Retention: query text {data.retention.query_days} days · aggregate statistics{' '}
          {data.retention.aggregate_days} days.
        </span>
        <span>Days are counted in {data.timezone.replace('_', ' ')}.</span>
      </div>
    </div>
  );
}
