import { defineConfig } from '@playwright/test'

const baseURL = process.env.CLINIC_E2E_URL
if (!baseURL || !process.env.CLINIC_E2E_ADMIN_PASSWORD) {
  throw new Error('Thiết lập CLINIC_E2E_URL và CLINIC_E2E_ADMIN_PASSWORD cho môi trường kiểm thử riêng.')
}
export default defineConfig({
  testDir: './e2e',
  timeout: 120_000,
  workers: 1,
  reporter: 'list',
  use: {
    baseURL,
    actionTimeout: 12_000,
    viewport: { width: 1440, height: 1050 },
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    launchOptions: { executablePath: process.env.CLINIC_E2E_CHROMIUM },
  },
})
