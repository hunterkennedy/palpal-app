import type { NextConfig } from "next";

const isDev = process.env.NODE_ENV !== 'production';
const scriptSrc = isDev
  ? "'self' 'unsafe-inline' 'unsafe-eval'"
  : "'self' 'unsafe-inline'";

const nextConfig: NextConfig = {
  output: 'standalone',
  // The repo has an empty lockfile at palpal-app/ for tooling; keep Next's
  // tracing rooted at the actual frontend package so the standalone bundle
  // doesn't pick up unrelated parent-directory files.
  outputFileTracingRoot: process.cwd(),
  compress: true,
  poweredByHeader: false,

  turbopack: {
    rules: {},
  },

  images: {
    remotePatterns: [
      {
        protocol: 'https',
        hostname: 'img.youtube.com',
      },
    ],
    formats: ['image/avif', 'image/webp'],
  },

  async headers() {
    const securityHeaders = [
      {
        key: 'Content-Security-Policy',
        value: `
          default-src 'self';
          script-src ${scriptSrc};
          style-src 'self' 'unsafe-inline';
          img-src 'self' data: blob: https://img.youtube.com;
          font-src 'self' data:;
          connect-src 'self' https://www.youtube.com https://patreon.com https://www.twitch.tv https://ko-fi.com;
          frame-src https://www.youtube.com https://ko-fi.com;
          frame-ancestors 'none';
          object-src 'none';
          base-uri 'self';
          form-action 'self';
          upgrade-insecure-requests;
        `.replace(/\s+/g, ' ').trim()
      },
      { key: 'X-Content-Type-Options', value: 'nosniff' },
      { key: 'X-Frame-Options', value: 'DENY' },
      { key: 'Referrer-Policy', value: 'strict-origin-when-cross-origin' },
      { key: 'Permissions-Policy', value: 'camera=(), microphone=(), geolocation=(), interest-cohort=()' },
      { key: 'Strict-Transport-Security', value: 'max-age=31536000; includeSubDomains' },
    ];

    return [
      {
        source: '/(.*)',
        headers: securityHeaders,
      },
      {
        // Authenticated and worker endpoints must never be stored by a shared
        // cache. Public API routes set their own Cache-Control headers.
        source: '/api/admin/:path*',
        headers: [
          ...securityHeaders,
          { key: 'Cache-Control', value: 'private, no-store, no-transform' },
        ],
      },
      {
        source: '/api/worker/:path*',
        headers: [
          ...securityHeaders,
          { key: 'Cache-Control', value: 'private, no-store' },
        ],
      },
    ];
  },

  async rewrites() {
    return [
      {
        source: '/health',
        destination: '/api/health',
      },
    ];
  },
};

export default nextConfig;
