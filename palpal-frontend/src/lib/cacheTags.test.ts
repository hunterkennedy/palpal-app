import { describe, expect, it, vi } from 'vitest';

const revalidateTagMock = vi.hoisted(() => vi.fn());

vi.mock('next/cache', () => ({
  revalidateTag: revalidateTagMock,
}));

import { invalidateCacheTags, tagsForAdminMutation } from './cacheTags';

describe('admin mutation cache tag mapping', () => {
  it('maps podcast/source mutations to public podcast, search, and chunk tags', () => {
    expect(tagsForAdminMutation(['podcasts', 'order'], 'PUT').sort()).toEqual([
      'chunks',
      'podcasts',
      'search',
    ]);
    expect(tagsForAdminMutation(['sources', 's1', 'apply-url'], 'POST').sort()).toEqual([
      'chunks',
      'podcasts',
      'search',
    ]);
  });

  it('maps episode, discover, and job mutations to search and chunk tags', () => {
    expect(tagsForAdminMutation(['episodes', 'e1', 'retry'], 'POST').sort()).toEqual([
      'chunks',
      'search',
    ]);
    expect(tagsForAdminMutation(['discover'], 'POST').sort()).toEqual(['chunks', 'search']);
    expect(tagsForAdminMutation(['jobs', 'j1', 'retry'], 'POST').sort()).toEqual([
      'chunks',
      'search',
    ]);
  });

  it('maps placeholders and audit undo separately', () => {
    expect(tagsForAdminMutation(['search-placeholders'], 'PUT')).toEqual(['placeholders']);
    expect(tagsForAdminMutation(['whats-new'], 'POST')).toEqual(['whats-new']);
    expect(tagsForAdminMutation(['audit', '4', 'undo'], 'POST').sort()).toEqual([
      'chunks',
      'placeholders',
      'podcasts',
      'search',
      'whats-new',
    ]);
  });

  it('ignores reads and admin-only state', () => {
    expect(tagsForAdminMutation(['podcasts', 'order'], 'GET')).toEqual([]);
    expect(tagsForAdminMutation(['analytics'], 'DELETE')).toEqual([]);
    expect(tagsForAdminMutation(['attention', 'ignore'], 'POST')).toEqual([]);
    expect(tagsForAdminMutation(['pipeline-settings'], 'POST')).toEqual([]);
    expect(tagsForAdminMutation([], 'POST')).toEqual([]);
  });
});

describe('invalidateCacheTags', () => {
  it('revalidates each tag with the immediate expire: 0 profile', () => {
    invalidateCacheTags(['search', 'chunks']);
    expect(revalidateTagMock).toHaveBeenCalledTimes(2);
    expect(revalidateTagMock).toHaveBeenNthCalledWith(1, 'search', { expire: 0 });
    expect(revalidateTagMock).toHaveBeenNthCalledWith(2, 'chunks', { expire: 0 });
  });

  it('swallows missing request scope errors in tests/scripts', () => {
    revalidateTagMock.mockImplementationOnce(() => {
      throw new Error('Invariant: static generation store missing in revalidateTag');
    });
    expect(() => invalidateCacheTags(['podcasts'])).not.toThrow();
  });
});
