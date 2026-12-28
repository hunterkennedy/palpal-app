'use client';

import React from 'react';
import {
  AlertTriangle,
  Bot,
  Command,
  ListChecks,
  Pause,
  Play,
  RefreshCw,
} from 'lucide-react';
import type { Overview, ViewKey, Worker } from './types';
import type { LiveState } from './useAdminLive';
import { Button, KeyHint, Spinner, fmtEta, fmtRelative } from './ui';

export default function AdminHeader({
  meta,
  overview,
  overviewLoading,
  refreshing,
  attention,
  activeJobs,
  blurbOnline,
  primaryWorker,
  liveState,
  liveLabel,
  lastEventAt,
  schedulerPending,
  onOpenCommand,
  onRefresh,
  onOpenView,
  onSchedulerAction,
}: {
  meta: { title: string; subtitle: string };
  overview: Overview | null;
  overviewLoading: boolean;
  refreshing: boolean;
  attention: number;
  activeJobs: number;
  blurbOnline: boolean;
  primaryWorker?: Worker;
  liveState: LiveState;
  liveLabel: string;
  lastEventAt: number | null;
  schedulerPending: boolean;
  onOpenCommand: () => void;
  onRefresh: () => void;
  onOpenView: (view: ViewKey) => void;
  onSchedulerAction: (action: 'pause' | 'resume') => void;
}) {
  return (
    <div className="ac-sticky-header">
      <header className="ac-topbar">
        <div className="ac-topbar-title">
          <h1>{meta.title}</h1>
          <p>{meta.subtitle}</p>
        </div>
        <div className="ac-topbar-actions">
          <button className="ac-btn ac-btn-secondary ac-btn-sm" onClick={onOpenCommand}>
            <Command size={13} />
            <span className="ac-small">Jump</span>
            <KeyHint>⌘K</KeyHint>
          </button>
          <Button
            size="sm"
            variant="ghost"
            icon={overviewLoading || refreshing ? <Spinner /> : <RefreshCw size={13} />}
            onClick={onRefresh}
          >
            Refresh
          </Button>
        </div>
      </header>

      <div className="ac-statusbar">
        <button
          type="button"
          className={`ac-status-pill ${overview?.scheduler.processing_paused ? 'is-warn' : 'is-ok'}`}
          onClick={() =>
            onSchedulerAction(overview?.scheduler.processing_paused ? 'resume' : 'pause')
          }
          disabled={!overview || schedulerPending}
          title={overview?.scheduler.processing_paused ? 'Click to resume processing' : 'Click to pause processing'}
        >
          {overview?.scheduler.processing_paused ? <Pause size={12} /> : <Play size={12} />}
          {overview?.scheduler.processing_paused ? 'Processing paused' : 'Processing running'}
        </button>
        <button
          type="button"
          className={`ac-status-pill ${blurbOnline ? 'is-ok' : 'is-bad'}`}
          onClick={() => onOpenView('overview')}
        >
          <Bot size={12} />
          {blurbOnline
            ? `Blurb online${primaryWorker?.stage ? ` · ${primaryWorker.stage}` : ''}`
            : 'Blurb offline'}
        </button>
        <button type="button" className="ac-status-pill" onClick={() => onOpenView('jobs')}>
          <ListChecks size={12} />
          {activeJobs} active {activeJobs === 1 ? 'job' : 'jobs'}
          {overview?.throughput.queue_eta_seconds
            ? ` · ETA ${fmtEta(overview.throughput.queue_eta_seconds)}`
            : ''}
        </button>
        <button
          type="button"
          className={`ac-status-pill ${attention > 0 ? 'is-bad' : ''}`}
          onClick={() => onOpenView('attention')}
        >
          <AlertTriangle size={12} />
          {attention > 0 ? `${attention} need attention` : 'No episode failures'}
        </button>
        <div className="ac-statusbar-end">
          <span className={`ac-live-row ${liveState}`}>
            <span
              className={`ac-dot ${liveState === 'live' ? 'online' : liveState === 'reconnecting' ? 'warn' : ''}`}
            />
            {liveLabel}
          </span>
          <span className="ac-tiny ac-subtle">
            {lastEventAt
              ? `updated ${fmtRelative(new Date(lastEventAt).toISOString())}`
              : overview?.generated_at
                ? `updated ${fmtRelative(overview.generated_at)}`
                : 'waiting for updates'}
          </span>
        </div>
      </div>
    </div>
  );
}
