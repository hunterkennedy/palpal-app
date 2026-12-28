import { defineConfig, devices } from '@playwright/test';

const PORT = Number(process.env.PLAYWRIGHT_PORT ?? 3101);
const CONDUCTOR_PORT = Number(process.env.E2E_CONDUCTOR_PORT ?? 3102);
const BASE_URL = `http://127.0.0.1:${PORT}`;

// Test-only configuration values matching .github/workflows/security.yml so
// the standalone server passes runtime config validation without real secrets.
// CONDUCTOR_URL points at the dummy conductor started by scripts/serve-e2e.mjs.
const TEST_ENV = {
  NODE_ENV: 'production',
  HOSTNAME: '127.0.0.1',
  PORT: String(PORT),
  E2E_CONDUCTOR_PORT: String(CONDUCTOR_PORT),
  CONDUCTOR_URL: `http://127.0.0.1:${CONDUCTOR_PORT}`,
  CONDUCTOR_ADMIN_KEY: process.env.CONDUCTOR_ADMIN_KEY ?? 'e2e-test-conductor-admin-key',
  JWT_SECRET: process.env.JWT_SECRET ?? 'e2e-test-jwt-secret-with-at-least-32-characters',
  ADMIN_PASSWORD_HASH:
    process.env.ADMIN_PASSWORD_HASH ??
    'scrypt:16384:8:1:b-EuMnUzoxfW0x4I0fHAdQ:3RkRHkDvGTdLjYCaAsmu6ABOz7YJKATDijwvU6L9BOlmvh7cTUCjEig2p5iDEPl7_qiP0I6LujIMYzDlMecSGA',
  NEXT_TELEMETRY_DISABLED: '1',
};

export default defineConfig({
  testDir: './e2e',
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  workers: process.env.CI ? 2 : undefined,
  reporter: process.env.CI ? [['list'], ['html', { open: 'never' }]] : 'list',
  use: {
    baseURL: BASE_URL,
    trace: 'on-first-retry',
  },
  projects: [
    {
      name: 'chromium',
      use: { ...devices['Desktop Chrome'] },
    },
  ],
  webServer: {
    command: 'node scripts/serve-e2e.mjs',
    url: `${BASE_URL}/about`,
    reuseExistingServer: false,
    timeout: 120_000,
    env: TEST_ENV,
  },
});
