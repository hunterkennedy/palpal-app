export const dynamic = 'force-dynamic';

import type { Metadata } from 'next';

import Navbar from '@/components/Navbar';
import WatchlistPage from '@/components/WatchlistPage';
import { getEpisodes, getPodcasts } from '@/lib/conductor';
import { PodcastConfig } from '@/types/podcast';
import Footer from '@/components/Footer';

export const metadata: Metadata = {
  title: 'Watchlist - palpal',
  description: 'Track watched podcast episodes across shows',
};

export default async function Watchlist() {
  const [episodes, rawPodcasts] = await Promise.all([
    getEpisodes().catch(() => []),
    getPodcasts().catch(() => []),
  ]);

  const enabledPodcastIds = new Set(rawPodcasts.map(p => p.id));

  // The conductor already excludes blacklisted episodes; keep only enabled podcasts.
  const visibleEpisodes = episodes.filter(e => enabledPodcastIds.has(e.podcast_id));

  const podcasts: PodcastConfig[] = rawPodcasts.map(p => ({
    id: p.id,
    displayName: p.display_name,
    image: p.has_icon ? `/api/podcast-image/${p.id}` : '',
    socialSections: (p.social_sections || []).map(section => ({
      title: section.title,
      titleColor: section.titleColor,
      links: section.links.map(link => ({
        site: link.site,
        title: link.title,
        link: link.link,
        icon: null,
        hoverColor: link.hoverColor,
      })),
    })),
    enabled: true,
    order: p.display_order,
  }));

  return (
    <div className="page-container">
      <Navbar currentPage="watchlist" />

      <div className="content-container">
        <WatchlistPage initialEpisodes={visibleEpisodes} initialPodcasts={podcasts} />
      </div>

      <Footer />
    </div>
  );
}
