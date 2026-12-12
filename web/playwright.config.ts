import { defineConfig, devices } from "@playwright/test"

// Browser E2E against the running local stack (`make up && make seed`) and the Vite dev server.
// Logs in through the real Keycloak page with the synthetic demo users (DEMO_USERS_PASSWORD from .env).
export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 60_000,
  expect: { timeout: 15_000 },
  reporter: [["list"]],
  use: {
    baseURL: "http://localhost:5180",
    viewport: { width: 1440, height: 900 },
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"], viewport: { width: 1440, height: 900 } } }],
  webServer: { command: "npm run dev", url: "http://localhost:5180", reuseExistingServer: true, timeout: 60_000 },
})
