import type { ReactNode } from 'react';

export interface SocialLinkData {
  site: string;
  title: string;
  link: string;
  icon: ReactNode;
  hoverColor: string;
}

export interface PodcastSocialSection {
  title: string;
  links: SocialLinkData[];
}

export interface PodcastConfig {
  id: string;
  displayName: string;
  image: string;
  socialSections: PodcastSocialSection[];
  enabled: boolean;
  order: number;
}
