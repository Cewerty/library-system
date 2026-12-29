import { defineConfig } from "@playwright/test";
import path from "node:path";

const port = Number(process.env.QA_E2E_PORT ?? "18443");
const baseURL = `https://127.0.0.1:${port}`;
const executablePath = process.env.PLAYWRIGHT_EXECUTABLE_PATH;
const seedFile =
  process.env.QA_E2E_SEED_FILE ??
  path.resolve("test-results", `qa-e2e-seed-${port}.json`);
process.env.QA_E2E_SEED_FILE = seedFile;

const serverEnv: Record<string, string> = {};
for (const [key, value] of Object.entries(process.env)) {
  if (value !== undefined) serverEnv[key] = value;
}
serverEnv.QA_E2E_PORT = String(port);
serverEnv.QA_E2E_SEED_FILE = seedFile;

export default defineConfig({
  testDir: "./tests/e2e/qa",
  fullyParallel: false,
  forbidOnly: Boolean(process.env.CI),
  retries: process.env.CI ? 1 : 0,
  workers: 1,
  timeout: 120_000,
  expect: { timeout: 10_000 },
  reporter: "list",
  use: {
    baseURL,
    ignoreHTTPSErrors: true,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    ...(executablePath ? { launchOptions: { executablePath } } : {}),
  },
  webServer: {
    command: "uv run python scripts/qa_e2e_server.py",
    url: `${baseURL}/healthz`,
    reuseExistingServer: false,
    timeout: 180_000,
    ignoreHTTPSErrors: true,
    env: serverEnv,
  },
  projects: [
    {
      name: "chromium",
      use: { browserName: "chromium" },
    },
  ],
});
