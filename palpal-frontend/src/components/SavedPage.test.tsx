// @vitest-environment jsdom
import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import SavedPage from './SavedPage';
import { getSavedChunks, saveChunk, type SavedChunk } from '@/lib/cookies';

const baseChunk: Omit<SavedChunk, 'savedAt'> = {
  id: '11111111-1111-1111-1111-111111111111',
  text: 'A saved transcript moment.',
  episode_title: 'Saved Episode',
  video_id: 'vid123',
  start_formatted: '1:05',
  end_formatted: '2:05',
  podcast_name: 'PAL Podcast',
  podcast_id: 'pal',
  episode_id: 'ep-1',
  site: 'youtube',
};

beforeEach(() => {
  localStorage.clear();
  document.cookie = 'palpal_saved_chunks=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/';
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ chunks: [], hasMoreBefore: false, hasMoreAfter: false }),
    }),
  );
});

describe('SavedPage', () => {
  it('shows the empty state when no chunks are stored', () => {
    render(<SavedPage />);
    expect(screen.getByRole('heading', { name: 'Saved Chunks' })).toBeInTheDocument();
    expect(screen.getByText(/0 saved chunks/)).toBeInTheDocument();
    expect(screen.getByText('No saved chunks yet')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Clear All' })).not.toBeInTheDocument();
  });

  it('loads saved chunks from localStorage and removes one', async () => {
    const user = userEvent.setup();
    saveChunk(baseChunk);
    saveChunk({
      ...baseChunk,
      id: '22222222-2222-2222-2222-222222222222',
      text: 'Second saved moment.',
      episode_title: 'Second Episode',
    });
    const onSaveStatusChange = vi.fn();

    render(<SavedPage onSaveStatusChange={onSaveStatusChange} />);

    expect(screen.getByText(/2 saved chunks/)).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Second Episode' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Saved Episode' })).toBeInTheDocument();

    const removeButtons = screen.getAllByRole('button', { name: /Remove .* from saved/ });
    await user.click(removeButtons[0]);

    expect(screen.getByText(/1 saved chunk/)).toBeInTheDocument();
    expect(screen.queryByText('Second saved moment.')).not.toBeInTheDocument();
    expect(getSavedChunks()).toHaveLength(1);
    expect(getSavedChunks()[0].id).toBe(baseChunk.id);
    expect(onSaveStatusChange).toHaveBeenCalledTimes(1);

    // Removal can be undone.
    await user.click(screen.getByRole('button', { name: 'Undo' }));
    expect(getSavedChunks()).toHaveLength(2);
    expect(screen.getByText('Second saved moment.')).toBeInTheDocument();
  });

  it('confirms before clearing all saved chunks', async () => {
    const user = userEvent.setup();
    saveChunk(baseChunk);
    const onSaveStatusChange = vi.fn();
    render(<SavedPage onSaveStatusChange={onSaveStatusChange} />);

    await user.click(screen.getByRole('button', { name: 'Clear All' }));
    const dialog = screen.getByRole('dialog');
    expect(dialog).toBeInTheDocument();
    expect(screen.getByText('Clear all saved chunks?')).toBeInTheDocument();

    // Cancelling leaves the saved chunk untouched.
    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(getSavedChunks()).toHaveLength(1);

    await user.click(screen.getByRole('button', { name: 'Clear All' }));
    await user.click(screen.getByRole('button', { name: 'Clear all' }));

    await waitFor(() => {
      expect(screen.getByText('No saved chunks yet')).toBeInTheDocument();
    });
    expect(getSavedChunks()).toHaveLength(0);
    expect(onSaveStatusChange).toHaveBeenCalledTimes(1);
  });

  it('disables context for non-UUID legacy chunk ids', () => {
    saveChunk({ ...baseChunk, id: 'legacy-id-123' });
    render(<SavedPage />);

    expect(screen.queryByRole('button', { name: 'Show context' })).not.toBeInTheDocument();
    expect(screen.getByTitle(/Context unavailable/)).toBeInTheDocument();
  });
});
