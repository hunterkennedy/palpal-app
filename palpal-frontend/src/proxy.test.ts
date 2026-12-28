import { afterEach, describe, expect, it } from 'vitest';
import { buildCsp, config } from './proxy';

const env = process.env as Record<string, string | undefined>;
const originalNodeEnv = env.NODE_ENV;

afterEach(() => {
  if (originalNodeEnv === undefined) {
    delete env.NODE_ENV;
  } else {
    env.NODE_ENV = originalNodeEnv;
  }
});

describe('CSP builder', () => {
  it('never allows unsafe-eval in production or the default/test environment', () => {
    env.NODE_ENV = 'production';
    expect(buildCsp('nonce-1')).not.toContain("'unsafe-eval'");
    env.NODE_ENV = 'test';
    expect(buildCsp('nonce-1')).not.toContain("'unsafe-eval'");
    delete env.NODE_ENV;
    expect(buildCsp('nonce-1')).not.toContain("'unsafe-eval'");
  });

  it('allows unsafe-eval only in explicit development', () => {
    env.NODE_ENV = 'development';
    expect(buildCsp('nonce-1')).toContain("'unsafe-eval'");
    expect(buildCsp('nonce-1')).toContain("'nonce-nonce-1'");
  });
});

describe('CSP middleware matcher', () => {
  const source = (config.matcher[0] as { source: string }).source;
  const matches = (path: string) => new RegExp(`^${source}$`).test(path);

  it('excludes only known static paths/assets', () => {
    for (const path of [
      '/_next/static/chunks/app.js',
      '/_next/image',
      '/favicon.ico',
      '/icon.png',
      '/robots.txt',
      '/sitemap.xml',
      '/title.png',
      '/assets/app.css',
      '/fonts/font.woff2',
    ]) {
      expect(matches(path), path).toBe(false);
    }
  });

  it('covers HTML routes including dotted non-asset paths and admin routes', () => {
    for (const path of ['/', '/about', '/foo.bar', '/admin', '/admin/login', '/api/search']) {
      expect(matches(path), path).toBe(true);
    }
  });
});
