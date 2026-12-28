'use client';

import React from 'react';
import {
  Activity,
  AlertTriangle,
  BarChart3,
  History,
  LayoutDashboard,
  ListChecks,
  LogOut,
  Megaphone,
  Mic2,
  SlidersHorizontal,
} from 'lucide-react';
import type { ViewKey, Worker } from './types';
import type { LiveState } from './useAdminLive';

function NavItem({
  icon,
  label,
  active,
  count,
  badge,
  onClick,
}: {
  icon: React.ReactNode;
  label: string;
  active: boolean;
  count?: number;
  badge?: number;
  onClick: () => void;
}) {
  return (
    <button className={`ac-nav-item ${active ? 'is-active' : ''}`} onClick={onClick}>
      {icon}
      <span>{label}</span>
      {badge ? <span className="ac-nav-badge">{badge > 99 ? '99+' : badge}</span> : null}
      {!badge && count ? <span className="ac-nav-count">{count.toLocaleString()}</span> : null}
    </button>
  );
}

export default function AdminSidebar({
  view,
  onSelectView,
  attention,
  totalEpisodes,
  activeJobs,
  blurbOnline,
  primaryWorker,
  liveState,
  liveLabel,
}: {
  view: ViewKey;
  onSelectView: (view: ViewKey) => void;
  attention: number;
  totalEpisodes?: number;
  activeJobs: number;
  blurbOnline: boolean;
  primaryWorker?: Worker;
  liveState: LiveState;
  liveLabel: string;
}) {
  return (
    <aside className="ac-sidebar">
      <div className="ac-brand">
        <div className="ac-brand-mark">p</div>
        <div className="ac-brand-text">
          <strong>palpal</strong>
          <span>admin console</span>
        </div>
      </div>

      <nav className="ac-nav">
        <div className="ac-nav-section">Monitor</div>
        <NavItem icon={<LayoutDashboard size={15} />} label="Overview" active={view === 'overview'} onClick={() => onSelectView('overview')} />
        <NavItem icon={<BarChart3 size={15} />} label="Analytics" active={view === 'analytics'} onClick={() => onSelectView('analytics')} />
        <NavItem
          icon={<AlertTriangle size={15} />}
          label="Attention"
          active={view === 'attention'}
          badge={attention > 0 ? attention : undefined}
          onClick={() => onSelectView('attention')}
        />
        <NavItem
          icon={<Mic2 size={15} />}
          label="Episodes"
          active={view === 'episodes'}
          count={attention > 0 ? undefined : totalEpisodes}
          badge={attention > 0 ? attention : undefined}
          onClick={() => onSelectView('episodes')}
        />
        <NavItem
          icon={<ListChecks size={15} />}
          label="Jobs"
          active={view === 'jobs'}
          count={activeJobs || undefined}
          onClick={() => onSelectView('jobs')}
        />
        <div className="ac-nav-section">Manage</div>
        <NavItem icon={<Activity size={15} />} label="Podcasts" active={view === 'podcasts'} onClick={() => onSelectView('podcasts')} />
        <NavItem icon={<Megaphone size={15} />} label="Content" active={view === 'content'} onClick={() => onSelectView('content')} />
        <div className="ac-nav-section">System</div>
        <NavItem icon={<SlidersHorizontal size={15} />} label="Settings" active={view === 'settings'} onClick={() => onSelectView('settings')} />
        <NavItem icon={<History size={15} />} label="Audit log" active={view === 'audit'} onClick={() => onSelectView('audit')} />
      </nav>

      <div className="ac-sidebar-footer">
        <div className="ac-worker-pill">
          <span className={`ac-dot ${blurbOnline ? 'online' : 'offline'}`} />
          <span>{primaryWorker ? `blurb ${primaryWorker.worker_id.slice(0, 6)}` : 'no blurb worker'}</span>
        </div>
        {primaryWorker ? (
          <div className="ac-tiny ac-subtle ac-truncate" title={primaryWorker.detail ?? ''}>
            {primaryWorker.online ? primaryWorker.stage || primaryWorker.state || 'idle' : 'offline'}
            {' · '}
            {primaryWorker.online ? 'connected' : 'stale'}
          </div>
        ) : null}
        <div className={`ac-live-row ${liveState}`}>
          <span className={`ac-dot ${liveState === 'live' ? 'online' : liveState === 'reconnecting' ? 'warn' : ''}`} />
          {liveLabel}
        </div>
        <form action="/admin/logout" method="post" style={{ margin: 0 }}>
          <button
            type="submit"
            className="ac-nav-item"
            style={{ padding: '7px 10px', width: '100%', background: 'none', border: 0, cursor: 'pointer' }}
          >
            <LogOut size={14} /> Log out
          </button>
        </form>
      </div>
    </aside>
  );
}
