import { defineConfig, devices } from '@playwright/test'

const port = process.env.EOS_E2E_PORT || '4317'

export default defineConfig({
  testDir: './e2e',
  fullyParallel: true,
  workers: process.env.EOS_E2E_WORKERS ? Number(process.env.EOS_E2E_WORKERS) : undefined,
  retries: 1,
  use: {
    baseURL: `http://127.0.0.1:${port}`,
    timezoneId: 'Asia/Shanghai',
    locale: 'zh-CN',
    trace: 'on-first-retry',
  },
  webServer: {
    // The built console with the production security policy, not the development server.
    command: `npx vite build --outDir dist --emptyOutDir && npx vite preview --outDir dist --host 127.0.0.1 --port ${port} --strictPort`,
    url: `http://127.0.0.1:${port}`,
    // A server that is already there may belong to another checkout.
    reuseExistingServer: false,
  },
  projects: [
    { name: 'chromium', use: { ...devices['Desktop Chrome'] } },
    { name: 'mobile', use: { ...devices['Pixel 7'] } },
  ],
})
