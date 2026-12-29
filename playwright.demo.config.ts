import { defineConfig } from "@playwright/test";
import path from "node:path";

const port = Number(process.env.QA_E2E_PORT ?? "18443");
const baseURL = `https://127.0.0.1:${port}`;
const executablePath = process.env.PLAYWRIGHT_EXECUTABLE_PATH;
const seedFile =
  process.env.QA_E2E_SEED_FILE ??
  path.resolve("test-results", `qa-e2e-seed-${port}.json`);
const videoDir =
  process.env.PLAYWRIGHT_VIDEO_DIR ??
  path.resolve("test-results", "demo-video");
const rawVideoDir =
  process.env.PLAYWRIGHT_RAW_VIDEO_DIR ??
  path.resolve("test-results", "demo-raw");
process.env.QA_E2E_SEED_FILE = seedFile;
process.env.PLAYWRIGHT_VIDEO_DIR = videoDir;
process.env.PLAYWRIGHT_RAW_VIDEO_DIR = rawVideoDir;

const serverEnv: Record<string, string> = {};
for (const [key, value] of Object.entries(process.env)) {
  if (value !== undefined) serverEnv[key] = value;
}
serverEnv.QA_E2E_PORT = String(port);
serverEnv.QA_E2E_SEED_FILE = seedFile;

export default defineConfig({
  testDir: "./tests/e2e/demo",
  testMatch: "**/*.spec.ts",
  fullyParallel: false,
  forbidOnly: Boolean(process.env.CI),
  retries: 0,
  workers: 1,
  timeout: 180_000,
  expect: { timeout: 10_000 },
  reporter: "list",
  outputDir: "test-results/demo-run",
  use: {
    baseURL,
    ignoreHTTPSErrors: true,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    launchOptions: {
      slowMo: 200,
      ...(executablePath ? { executablePath } : {}),
    },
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
      name: "demo",
      use: { browserName: "chromium" },
    },
  ],
});
