import { defineConfig, devices } from "@playwright/test"

// Captures the README screenshots from the running local stack (`make up && make seed`): `make screenshots`.
// Kept apart from the E2E suite so `make test-web` never writes into docs/.
export default defineConfig({
  testDir: "./screenshots",
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 90_000,
  expect: { timeout: 15_000 },
  reporter: [["list"]],
  use: { baseURL: "http://localhost:5180", viewport: { width: 1440, height: 900 } },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"], viewport: { width: 1440, height: 900 } } }],
})
