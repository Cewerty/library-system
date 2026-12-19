import { defineConfig } from "@playwright/test";

const baseURL = "http://127.0.0.1:8765";
const executablePath = process.env.PLAYWRIGHT_EXECUTABLE_PATH;

export default defineConfig({
  testDir: "./tests/e2e",
  testIgnore: ["**/qa/**", "**/demo/**"],
  fullyParallel: false,
  forbidOnly: Boolean(process.env.CI),
  retries: process.env.CI ? 1 : 0,
  workers: 1,
  reporter: "list",
  use: {
    baseURL,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    ...(executablePath ? { launchOptions: { executablePath } } : {}),
  },
  webServer: {
    command: "uv run python scripts/ui_smoke_server.py",
    url: `${baseURL}/ui/reference/`,
    reuseExistingServer: !process.env.CI,
    timeout: 120_000,
    env: {
      DJANGO_DEBUG: "false",
      DJANGO_CSRF_TRUSTED_ORIGINS: "http://127.0.0.1:8765,http://localhost:8765",
    },
  },
  projects: [
    {
      name: "chromium",
      use: { browserName: "chromium" },
    },
  ],
});
