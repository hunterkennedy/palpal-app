import type { Metadata } from "next";
import Navbar from '@/components/Navbar';
import PrivacyPage from '@/components/PrivacyPage';
import Footer from '@/components/Footer';

export const metadata: Metadata = {
  title: "Privacy Policy",
  description: "Privacy Policy for palpal podcast search engine",
};

export default function PrivacyPolicy() {
  return (
    <div className="page-container">
      <Navbar currentPage="privacy" />

      <main id="main-content" tabIndex={-1} className="content-container">
        <PrivacyPage />
      </main>

      <Footer />
    </div>
  );
}