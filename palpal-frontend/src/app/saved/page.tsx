import type { Metadata } from 'next';
import Navbar from '@/components/Navbar';
import SavedPage from '@/components/SavedPage';
import Footer from '@/components/Footer';

export const metadata: Metadata = {
  title: 'Saved - palpal',
  description: 'Saved podcast chunks and notes stored in your browser',
};

export default function Saved() {
  return (
    <div className="page-container">
      <Navbar currentPage="saved" />

      <div className="content-container">
        <SavedPage />
      </div>

      <Footer />
    </div>
  );
}