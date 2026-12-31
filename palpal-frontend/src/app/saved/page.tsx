import type { Metadata } from 'next';
import Navbar from '@/components/Navbar';
import SavedPage from '@/components/SavedPage';
import Footer from '@/components/Footer';

export const metadata: Metadata = {
  title: 'Saved',
  description: 'Saved podcast chunks stored in your browser',
};

export default function Saved() {
  return (
    <div className="page-container">
      <Navbar currentPage="saved" />

      <main id="main-content" tabIndex={-1} className="content-container">
        <SavedPage />
      </main>

      <Footer />
    </div>
  );
}