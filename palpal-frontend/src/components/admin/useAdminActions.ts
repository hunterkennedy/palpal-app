'use client';

import { useCallback, useRef, useState } from 'react';
import { api, qs } from './api';
import type { ActionResult, EpisodeFilters } from './types';
import type { ConfirmRequest } from './ui';
import type { ToastFn } from './useToasts';

export function useAdminActions({
  toast,
  refreshAll,
}: {
  toast: ToastFn;
  refreshAll: () => void;
}) {
  const [confirmRequest, setConfirmRequest] = useState<ConfirmRequest | null>(null);
  const [pending, setPending] = useState<Set<string>>(new Set());
  const pendingRef = useRef<Set<string>>(new Set());

  const isPending = useCallback((key: string) => pending.has(key), [pending]);

  const run = useCallback(
    async <T,>(key: string, fn: () => Promise<T>): Promise<T | undefined> => {
      if (pendingRef.current.has(key)) return undefined;
      const started = new Set(pendingRef.current);
      started.add(key);
      pendingRef.current = started;
      setPending(started);
      try {
        return await fn();
      } catch (error) {
        const message = error instanceof Error ? error.message : String(error);
        toast('Action failed', 'error', { detail: message });
        return undefined;
      } finally {
        const finished = new Set(pendingRef.current);
        finished.delete(key);
        pendingRef.current = finished;
        setPending(finished);
      }
    },
    [toast],
  );

  const undoAction = useCallback(
    (auditId: number | undefined) => {
      if (!auditId) return undefined;
      return {
        label: 'Undo',
        onAction: async () => {
          await run(`undo:${auditId}`, async () => {
            await api(`/admin/audit/${auditId}/undo`, { method: 'POST' });
            toast('Action undone');
            refreshAll();
          });
        },
      };
    },
    [run, toast, refreshAll],
  );

  const episodeAction = useCallback(
    async (action: string, id: string): Promise<boolean> => {
      const result = await run(`episode:${action}:${id}`, async () => {
        const response = await api<{ audit_id?: number }>(`/admin/episodes/${id}/${action}`, {
          method: 'POST',
        });
        const labels: Record<string, string> = {
          process: 'Episode queued',
          retry: 'Episode queued for retry',
          retranscribe: 'Re-transcription queued',
          blacklist: 'Episode blacklisted',
          unblacklist: 'Blacklist removed',
          delete: 'Episode deleted',
        };
        toast(labels[action] ?? 'Done', 'ok', {
          action:
            action === 'blacklist' || action === 'unblacklist'
              ? undoAction(response.audit_id)
              : undefined,
        });
        refreshAll();
        return true;
      });
      return result === true;
    },
    [run, toast, refreshAll, undoAction],
  );

  const bulkEpisodeAction = useCallback(
    async (
      action: string,
      ids: string[],
      options?: { allMatching?: boolean; filter?: EpisodeFilters },
    ) => {
      await run(`bulk:${action}`, async () => {
        const filter = options?.filter;
        const body = {
          action,
          episode_ids: ids,
          all_matching: Boolean(options?.allMatching),
          filter:
            options?.allMatching && filter
              ? {
                  status: filter.status,
                  podcast_id: filter.podcastId,
                  site: filter.site,
                  q: filter.q,
                }
              : null,
        };
        const result = await api<ActionResult>('/admin/episodes/bulk-action', {
          method: 'POST',
          body: JSON.stringify(body),
        });
        const verb =
          action === 'delete'
            ? 'Deleted'
            : action === 'blacklist' || action === 'unblacklist'
              ? 'Updated'
              : 'Queued';
        toast(`${verb} ${result.queued} of ${result.total} episode(s)`, result.queued > 0 ? 'ok' : 'error', {
          detail: result.results?.find((r) => !r.ok)?.detail,
        });
        refreshAll();
      });
    },
    [run, toast, refreshAll],
  );

  const jobAction = useCallback(
    async (action: 'cancel' | 'prioritize' | 'retry', id: string) => {
      await run(`job:${action}:${id}`, async () => {
        const response = await api<{ audit_id?: number }>(`/admin/jobs/${id}/${action}`, {
          method: 'POST',
        });
        const labels = { cancel: 'Job cancelled', prioritize: 'Job moved to the front', retry: 'Job queued again' };
        toast(labels[action], 'ok', {
          action: action === 'cancel' || action === 'prioritize' ? undoAction(response.audit_id) : undefined,
        });
        refreshAll();
      });
    },
    [run, toast, refreshAll, undoAction],
  );

  const schedulerAction = useCallback(
    async (action: 'pause' | 'resume') => {
      await run('scheduler', async () => {
        const response = await api<{ audit_id?: number }>(`/admin/scheduler/${action}`, {
          method: 'POST',
        });
        toast(action === 'pause' ? 'Processing paused' : 'Processing resumed', 'ok', {
          action: undoAction(response.audit_id),
        });
        refreshAll();
      });
    },
    [run, toast, refreshAll, undoAction],
  );

  const discover = useCallback(
    async (options: { podcast_id?: string; source_id?: string; auto_queue: boolean }) => {
      const suffix = options.auto_queue ? 'queue' : 'review';
      const key = options.source_id
        ? `discover:source:${options.source_id}`
        : options.podcast_id
          ? options.auto_queue
            ? `discover:${options.podcast_id}`
            : `discover-review:${options.podcast_id}`
          : `discover:all:${suffix}`;
      await run(key, async () => {
        const query = qs({
          podcast_id: options.podcast_id,
          source_id: options.source_id,
          auto_queue: options.auto_queue,
        });
        await api(`/admin/discover${query}`, { method: 'POST' });
        toast(options.auto_queue ? 'Discovery queued (auto-process on)' : 'Discovery queued (review only)');
        refreshAll();
      });
    },
    [run, toast, refreshAll],
  );

  const saveSettings = useCallback(
    async (patch: Record<string, boolean | number | string>) => {
      const keys = Object.keys(patch);
      const key = `setting:${keys[0] === 'min_episode_duration_seconds' ? 'min-duration' : keys[0] === 'chunk_target_words' ? 'chunk-words' : keys[0]}`;
      await run(key, async () => {
        await api('/admin/pipeline-settings', {
          method: 'POST',
          body: JSON.stringify(patch),
        });
        toast('Setting saved');
        refreshAll();
      });
    },
    [run, toast, refreshAll],
  );

  return {
    confirmRequest,
    confirm: setConfirmRequest,
    pending,
    isPending,
    run,
    episodeAction,
    bulkEpisodeAction,
    jobAction,
    schedulerAction,
    discover,
    saveSettings,
  };
}
