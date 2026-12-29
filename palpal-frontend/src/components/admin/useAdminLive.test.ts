import { describe, expect, it } from 'vitest';
import { bumpKeysForTables, type BumpKey } from './useAdminLive';

describe('admin live invalidation mapping', () => {
  it('maps watched tables to only the data keys that depend on them', () => {
    expect(bumpKeysForTables(['job_events'])).toEqual(['jobs']);
    expect(bumpKeysForTables(['admin_audit'])).toEqual(['audit']);
    expect(bumpKeysForTables(['worker_heartbeats'])).toEqual(['overview']);
    expect(bumpKeysForTables(['whats_new'])).toEqual(['content']);
    expect(bumpKeysForTables(['episodes']).sort()).toEqual(['episodes', 'overview']);
  });

  it('ignores unknown tables instead of refetching everything', () => {
    expect(bumpKeysForTables(['search_analytics'])).toEqual([]);
    expect(bumpKeysForTables(['episodes', 'unknown_table']).sort()).toEqual(['episodes', 'overview']);
  });

  it('refreshes all keys for wildcard or malformed invalidation payloads', () => {
    expect(bumpKeysForTables(['*']).sort()).toEqual([
      'audit',
      'content',
      'episodes',
      'jobs',
      'overview',
      'podcasts',
      'settings',
    ]);
  });

  it('limits bumps to the active view scope', () => {
    const active = new Set<BumpKey>(['episodes', 'podcasts']);
    expect(bumpKeysForTables(['jobs', 'episodes', 'sources'], active)).toEqual([
      'episodes',
      'podcasts',
    ]);
    expect(bumpKeysForTables(['admin_audit'], active)).toEqual([]);
    expect(bumpKeysForTables(['*'], active).sort()).toEqual(['episodes', 'podcasts']);
  });
});
