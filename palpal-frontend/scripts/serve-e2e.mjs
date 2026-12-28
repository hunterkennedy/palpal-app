#!/usr/bin/env node
// Serve the built Next.js standalone output for Playwright e2e tests.
//
// `next build` writes the traced server to .next/standalone, but static assets
// and public files must be copied next to it (as the Dockerfile does). This
// wrapper mirrors those copy steps, starts a tiny dummy conductor so public
// pages never depend on a real backend, and then runs server.js.

import { cpSync, existsSync } from 'node:fs';
import http from 'node:http';
import path from 'node:path';
import { spawn } from 'node:child_process';

const root = process.cwd();
const standaloneDir = path.join(root, '.next', 'standalone');
const serverJs = path.join(standaloneDir, 'server.js');

if (!existsSync(serverJs)) {
  console.error(`error: ${serverJs} not found; run 'npm run build' first`);
  process.exit(1);
}

const staticSrc = path.join(root, '.next', 'static');
const staticDest = path.join(standaloneDir, '.next', 'static');
if (existsSync(staticSrc)) {
  cpSync(staticSrc, staticDest, { recursive: true, force: true });
}

const publicSrc = path.join(root, 'public');
const publicDest = path.join(standaloneDir, 'public');
if (existsSync(publicSrc)) {
  cpSync(publicSrc, publicDest, { recursive: true, force: true });
}

const conductorPort = Number(process.env.E2E_CONDUCTOR_PORT ?? 3102);
const dummyConductor = http.createServer((req, res) => {
  const pathname = new URL(req.url ?? '/', 'http://127.0.0.1').pathname;
  res.setHeader('Content-Type', 'application/json');
  if (pathname === '/podcasts' || pathname === '/search-placeholders') {
    res.writeHead(200);
    res.end('[]');
    return;
  }
  if (req.method === 'POST') {
    res.writeHead(204);
    res.end();
    return;
  }
  res.writeHead(404);
  res.end(JSON.stringify({ error: 'not found in e2e dummy conductor' }));
});

dummyConductor.on('error', (error) => {
  console.error(`error: could not start dummy conductor on 127.0.0.1:${conductorPort}: ${error.message}`);
  process.exit(1);
});

dummyConductor.listen(conductorPort, '127.0.0.1', () => {
  const child = spawn(process.execPath, [serverJs], {
    cwd: root,
    env: process.env,
    stdio: 'inherit',
  });

  const shutdown = (signal) => {
    if (!child.killed) child.kill(signal);
  };

  process.on('SIGINT', () => shutdown('SIGINT'));
  process.on('SIGTERM', () => shutdown('SIGTERM'));
  child.on('exit', (code, signal) => {
    dummyConductor.close();
    if (signal) {
      process.kill(process.pid, signal);
    } else {
      process.exit(code ?? 0);
    }
  });
});
