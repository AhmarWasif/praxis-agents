import type { NextConfig } from "next";

const config: NextConfig = {
  poweredByHeader: false,
  reactStrictMode: true,
  // Next would write an AGENTS.md with its own instructions for coding assistants.
  agentRules: false,
  experimental: { agentUpgrade: false },
  // A second build folder lets the browser tests run beside `npm run dev`.
  distDir: process.env.PRAXIS_DIST_DIR || ".next",
};

export default config;
