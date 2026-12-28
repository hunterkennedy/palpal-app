import type { NextConfig } from "next";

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
    // Content-Security-Policy is generated per-request with a nonce in
    // src/proxy.ts; the static headers below apply to every route.
    const securityHeaders = [
      { key: 'X-Content-Type-Options', value: 'nosniff' },
      { key: 'X-Frame-Options', value: 'DENY' },
      { key: 'Referrer-Policy', value: 'strict-origin-when-cross-origin' },
      { key: 'Permissions-Policy', value: 'camera=(), microphone=(), geolocation=(), browsing-topics=()' },
      { key: 'Strict-Transport-Security', value: 'max-age=31536000; includeSubDomains' },
      { key: 'Cross-Origin-Opener-Policy', value: 'same-origin' },
      { key: 'Cross-Origin-Resource-Policy', value: 'same-origin' },
      { key: 'X-Permitted-Cross-Domain-Policies', value: 'none' },
    ];

    return [
      {
        source: '/(.*)',
        headers: securityHeaders,
      },
      {
        // Authenticated admin endpoints must never be stored by a shared
        // cache. Public API routes set their own Cache-Control headers.
        source: '/api/admin/:path*',
        headers: [{ key: 'Cache-Control', value: 'private, no-store, no-transform' }],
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
