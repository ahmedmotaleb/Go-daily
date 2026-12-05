import "server-only";

/** Server-side configuration. Never import this from client components. */
export const env = {
  apiUrl: (process.env.API_INTERNAL_URL ?? "http://localhost:8000").replace(/\/$/, ""),
  /** Shared with the API to sign the office user's address (security audit 2, S2-7). */
  bffSharedSecret: process.env.BFF_SHARED_SECRET || undefined,
  /** Reverse proxies in front of this server that append to X-Forwarded-For. */
  trustedProxyHops: Math.max(1, Number.parseInt(process.env.TRUSTED_PROXY_HOPS ?? "1", 10) || 1),
  cookieSecure:
    (process.env.SESSION_COOKIE_SECURE ??
      (process.env.NODE_ENV === "production" ? "true" : "false")) === "true",
};
