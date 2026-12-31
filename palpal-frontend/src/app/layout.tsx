import type { Metadata, Viewport } from "next";
import { Inter } from "next/font/google";
import "./globals.css";
import ErrorBoundary from "@/components/ErrorBoundary";
import OfflineBanner from "@/components/OfflineBanner";
import RouteAnnouncer from "@/components/RouteAnnouncer";
import SkipLink from "@/components/SkipLink";
import { Suspense } from "react";

const inter = Inter({
  variable: "--font-inter",
  subsets: ["latin"],
  weight: ["400", "500", "600", "700"],
  display: "swap",
  preload: true,
});

const SITE_URL = process.env.NEXT_PUBLIC_SITE_URL ?? "https://palpal.app";

export const metadata: Metadata = {
  metadataBase: new URL(SITE_URL),
  title: {
    default: "palpal - The Podcast Search Engine",
    template: "%s - palpal",
  },
  description: "Search every word of your favorite podcasts",
  applicationName: "palpal",
  openGraph: {
    type: "website",
    siteName: "palpal",
    title: "palpal - The Podcast Search Engine",
    description: "Search every word of your favorite podcasts",
    url: "/",
  },
  twitter: {
    card: "summary",
    title: "palpal - The Podcast Search Engine",
    description: "Search every word of your favorite podcasts",
  },
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  colorScheme: "dark",
  themeColor: "#1c1b1a",
};

// Nonce-based CSP requires per-request rendering so Next can attach the
// request nonce to its scripts (see src/proxy.ts).
export const dynamic = 'force-dynamic';

export default async function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en" suppressHydrationWarning>
      <body
        className={`${inter.variable} antialiased`}
        suppressHydrationWarning
      >
        <SkipLink />
        <RouteAnnouncer />
        <OfflineBanner />
        <ErrorBoundary>
          <Suspense
            fallback={
              <div className="page-container items-center justify-center">
                <div className="spinner" role="status" aria-label="Loading" />
              </div>
            }
          >
            {children}
          </Suspense>
        </ErrorBoundary>
      </body>
    </html>
  );
}
