export const dynamic = 'force-dynamic';

import type { Metadata } from "next";
import Navbar from '@/components/Navbar';
import AboutPage from '@/components/AboutPage';
import Footer from '@/components/Footer';
import { getWhatsNew } from '@/lib/conductor';

export const metadata: Metadata = {
  title: "About",
  description: "Learn about palpal, the podcast search engine",
};

export default async function About() {
  const entries = await getWhatsNew();

  return (
    <div className="page-container">
      <Navbar currentPage="about" />

      <main id="main-content" tabIndex={-1} className="content-container">
        <AboutPage entries={entries} />
      </main>

      <Footer />
    </div>
  );
}