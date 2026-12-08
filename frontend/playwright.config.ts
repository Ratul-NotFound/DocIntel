import { defineConfig, devices } from "@playwright/test";

const useExternalServers = process.env.E2E_USE_EXTERNAL_SERVERS === "1";
const rawChannel = process.env.PLAYWRIGHT_CHANNEL;
const browserChannel =
  rawChannel === undefined ? "chrome" : rawChannel.trim() || undefined;
const webPort = process.env.E2E_WEB_PORT ?? "3000";
const apiPort = process.env.E2E_API_PORT ?? "8000";
const baseURL = process.env.E2E_BASE_URL || `http://127.0.0.1:${webPort}`;
const apiKey = process.env.API_KEY ?? "change-me-in-local-env";

export default defineConfig({
  testDir: "./tests/e2e",
  fullyParallel: false,
  workers: 1,
  retries: process.env.CI ? 1 : 0,
  timeout: 90_000,
  expect: {
    timeout: 20_000,
  },
  reporter: [["list"]],
  use: {
    baseURL,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  projects: [
    {
      name: browserChannel ? `chromium-${browserChannel}` : "chromium",
      use: {
        ...devices["Desktop Chrome"],
        ...(browserChannel ? { channel: browserChannel } : {}),
      },
    },
  ],
  ...(useExternalServers
    ? {}
    : {
        webServer: [
          {
            command: `python ../eval/scripts/e2e_backend.py --host 127.0.0.1 --port ${apiPort}`,
            url: `http://127.0.0.1:${apiPort}/health`,
            reuseExistingServer: false,
            timeout: 120_000,
            env: {
              API_KEY: apiKey,
              PYTHONUNBUFFERED: "1",
            },
          },
          {
            command: `npm run start -- -p ${webPort} -H 127.0.0.1`,
            url: `http://127.0.0.1:${webPort}/upload`,
            reuseExistingServer: false,
            timeout: 120_000,
            env: {
              BACKEND_URL: `http://127.0.0.1:${apiPort}`,
              API_KEY: apiKey,
              PORT: webPort,
            },
          },
        ],
      }),
});
