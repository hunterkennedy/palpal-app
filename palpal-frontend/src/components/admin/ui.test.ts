import { describe, expect, it } from 'vitest';
import { episodeUrl } from './ui';

describe('admin episodeUrl', () => {
  it('encodes video ids in external watch URLs', () => {
    expect(episodeUrl({ site: 'youtube', video_id: 'abc/def?x=1' })).toBe(
      'https://www.youtube.com/watch?v=abc%2Fdef%3Fx%3D1',
    );
    expect(episodeUrl({ site: 'patreon', video_id: '123/../post' })).toBe(
      'https://www.patreon.com/posts/123%2F..%2Fpost',
    );
    expect(episodeUrl({
      site: 'rss',
      link_site: 'patreon',
      video_id: '123',
    })).toBe('https://www.patreon.com/posts/123');
    expect(episodeUrl({
      site: 'rss',
      link_site: 'patreon',
      video_id: 'https://www.patreon.com/creator/posts/slug-123',
    })).toBe('https://www.patreon.com/creator/posts/slug-123');
    expect(episodeUrl({ site: 'rss', video_id: '123' })).toBeNull();
  });
});
