import path from "node:path";
import type { NextConfig } from "next";

// The Content-Security-Policy is set per request in src/proxy.ts, with a
// nonce for scripts (U34). The headers below apply to every response.
const securityHeaders = [
  { key: "X-Content-Type-Options", value: "nosniff" },
  { key: "X-Frame-Options", value: "DENY" },
  { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
  { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=()" },
];

const nextConfig: NextConfig = {
  // Self-contained server bundle for the Docker image.
  output: "standalone",
  // Trace workspace packages from the monorepo root.
  outputFileTracingRoot: path.join(__dirname, "../../"),
  poweredByHeader: false,
  experimental: {
    // Receipt and invoice uploads (the API caps files at 10 MB).
    serverActions: { bodySizeLimit: "11mb" },
    // Reopening a page visited in the last 30 s shows it at once instead of a
    // loading skeleton. Saving anything (server actions revalidate) and logging
    // in or out (cookie changes) clear this cache; a full reload is always fresh.
    staleTimes: { dynamic: 30 },
  },
  reactStrictMode: true,
  turbopack: {
    root: path.join(__dirname, "../../"),
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
  async headers() {
    return [{ source: "/:path*", headers: securityHeaders }];
  },
};

export default nextConfig;
