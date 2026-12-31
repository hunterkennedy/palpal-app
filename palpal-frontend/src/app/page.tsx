import type { Metadata } from 'next';
import { Suspense } from 'react';
import SearchPage from '@/components/SearchPage';

export const metadata: Metadata = {
  title: { absolute: "palpal - The Podcast Search Engine" },
  description: "Search every word of your favorite podcasts",
};

export default function Home() {
  return (
    <Suspense
      fallback={
        <div className="page-container items-center justify-center">
          <div className="spinner" role="status" aria-label="Loading" />
        </div>
      }
    >
      <SearchPage />
    </Suspense>
  );
}
