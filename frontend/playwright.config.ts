import { defineConfig } from "@playwright/test";

/** The browser tests use the real API, worker and database, with scripted
 * replies in place of Claude. They are free and never reach GitHub.
 */
// Several can run at the same time, each with its own ports and schema.
const SLOT = Number(process.env.PRAXIS_TEST_SLOT ?? 0);
const WEB = 3100 + SLOT;
const API = 8123 + SLOT;
const TOKEN = "only-for-the-browser-tests-0123456789";
const { PRAXIS_DATABASE_URL, PRAXIS_DATABASE_CA_CERT, PATH, HOME } = process.env;
if (!PRAXIS_DATABASE_URL || !PRAXIS_DATABASE_CA_CERT) {
  throw new Error("The browser tests need the two PRAXIS_DATABASE_ settings; see README.md");
}

export default defineConfig({
  testDir: "tests/e2e",
  outputDir: `test-results/${SLOT}`,
  workers: 1, // one worker process does all jobs, in order
  timeout: 60_000,
  expect: { timeout: 15_000 },
  reporter: "list",
  use: {
    baseURL: `http://127.0.0.1:${WEB}`,
    viewport: { width: 1440, height: 900 },
    trace: "retain-on-failure",
  },
  webServer: [
    {
      command: "exec .venv/bin/python -m tests.app_backend",
      cwd: "../backend",
      env: { PATH: PATH!, HOME: HOME!, PRAXIS_DATABASE_URL, PRAXIS_DATABASE_CA_CERT, PRAXIS_API_TOKEN: TOKEN, PRAXIS_TEST_PORT: String(API) },
      url: `http://127.0.0.1:${API}/health`,
      timeout: 60_000,
      stdout: "pipe",
      // Time to drop its throwaway schema.
      gracefulShutdown: { signal: "SIGTERM", timeout: 40_000 },
    },
    {
      command: `exec npx next start -H 127.0.0.1 -p ${WEB}`,
      env: {
        NEXT_TELEMETRY_DISABLED: "1",
        PRAXIS_DIST_DIR: ".next-test",
        PRAXIS_API_TOKEN: TOKEN,
        PRAXIS_API_URL: `http://127.0.0.1:${API}`,
      },
      url: `http://127.0.0.1:${WEB}`,
      timeout: 120_000,
      gracefulShutdown: { signal: "SIGTERM", timeout: 5_000 },
    },
  ],
});
