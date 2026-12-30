import { defineConfig } from "@playwright/test";
import { AUTH, DEMO_KEY, DEMO_PORT, OWNER, OWNER_KEY, OWNER_PORT, WEB } from "./tests/hosted/setup";

/** The public site as it will run, on this machine: both backends with
 * restricted database roles, a stand-in for the sign-in service, no cost.
 */
const { PRAXIS_DATABASE_URL, PRAXIS_DATABASE_CA_CERT, PATH, HOME } = process.env;
if (!PRAXIS_DATABASE_URL || !PRAXIS_DATABASE_CA_CERT) {
  throw new Error("The browser tests need the two PRAXIS_DATABASE_ settings; see README.md");
}
const at = (port: number) => `http://127.0.0.1:${port}`;

export default defineConfig({
  testDir: "tests/hosted",
  outputDir: "test-results/hosted",
  workers: 2,
  timeout: 90_000,
  expect: { timeout: 20_000 },
  reporter: "list",
  use: { baseURL: at(WEB), viewport: { width: 1440, height: 900 }, trace: "retain-on-failure" },
  webServer: [
    { command: `exec node tests/hosted/sign-in-server.ts ${AUTH}`, url: `${at(AUTH)}/auth/v1/.well-known/jwks.json` },
    {
      command: "exec .venv/bin/python -m tests.hosted_backend",
      cwd: "../backend",
      env: {
        PATH: PATH!, HOME: HOME!, PRAXIS_DATABASE_URL, PRAXIS_DATABASE_CA_CERT,
        PRAXIS_TEST_OWNER_KEY: OWNER_KEY, PRAXIS_TEST_DEMO_KEY: DEMO_KEY,
        PRAXIS_TEST_OWNER_PORT: String(OWNER_PORT), PRAXIS_TEST_DEMO_PORT: String(DEMO_PORT),
        PRAXIS_TEST_AUTH_URL: `${at(AUTH)}/auth/v1`, PRAXIS_TEST_OWNER_ID: OWNER,
      },
      url: `${at(DEMO_PORT)}/health`,
      timeout: 90_000,
      stdout: "pipe",
      gracefulShutdown: { signal: "SIGTERM", timeout: 60_000 },
    },
    {
      command: `exec npx next start -H 127.0.0.1 -p ${WEB}`,
      env: {
        NEXT_TELEMETRY_DISABLED: "1", PRAXIS_DIST_DIR: ".next-test", PRAXIS_HOSTED: "1", PRAXIS_ORIGIN: at(WEB),
        PRAXIS_API_URL: at(OWNER_PORT), PRAXIS_API_KEY: OWNER_KEY,
        PRAXIS_DEMO_URL: at(DEMO_PORT), PRAXIS_DEMO_KEY: DEMO_KEY,
        SUPABASE_URL: at(AUTH), SUPABASE_PUBLISHABLE_KEY: "sb_publishable_only-for-tests",
      },
      url: `${at(WEB)}/welcome`,
      timeout: 60_000,
    },
  ],
});
