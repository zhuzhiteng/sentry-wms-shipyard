import { defineConfig, devices } from '@playwright/test';

// Default target is the running dev stack (sentry-admin published on the host
// loopback). E2E_BASE_URL exists only for container network setups where the
// browser reaches the admin container under another hostname; the normal host
// run keeps the agreed default.
const baseURL = process.env.E2E_BASE_URL || 'http://127.0.0.1:8090';

export default defineConfig({
  testDir: './e2e',
  timeout: 60_000,
  expect: { timeout: 10_000 },
  retries: 0,
  fullyParallel: false,
  workers: 1,
  reporter: 'list',
  outputDir: '.run/playwright-results',
  use: {
    baseURL,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    locale: 'zh-CN',
    timezoneId: 'Asia/Shanghai',
  },
  projects: [
    {
      name: 'chromium',
      use: { ...devices['Desktop Chrome'] },
    },
  ],
});
