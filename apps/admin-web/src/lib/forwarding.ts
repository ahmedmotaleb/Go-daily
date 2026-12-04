import { createHmac } from "node:crypto";

/**
 * The office user's real address, signed for the API (security audit 2, S2-7).
 *
 * Every API call is made from this server, so without this the API sees the
 * web server's address for every staff member: one office-wide login
 * throttle (anyone could exhaust it and block every login) and audit records
 * without the real client.
 *
 * The address is the one the reverse proxy appended to X-Forwarded-For
 * (`TRUSTED_PROXY_HOPS` from the right, default 1), never one the browser
 * wrote itself. It is sent as X-GoDaily-Client-IP with an HMAC-SHA256
 * signature over "<unix seconds>.<ip>" using BFF_SHARED_SECRET, which only
 * this server and the API know. Without the secret nothing is sent and the
 * API keeps using the connection's address. See app/core/client_ip.py.
 */

const MAX_USER_AGENT = 255;
const IPV4 = /^(?:\d{1,3}\.){3}\d{1,3}$/;
const IPV6 = /^[0-9a-fA-F:]{2,39}$/;

function isIp(value: string): boolean {
  return IPV4.test(value) || (value.includes(":") && IPV6.test(value));
}

/** The client address `hops` entries from the right of X-Forwarded-For, if valid. */
export function clientIp(incoming: Headers, hops: number): string | undefined {
  const chain = (incoming.get("x-forwarded-for") ?? "")
    .split(",")
    .map((part) => part.trim())
    .filter((part) => part !== "");
  // Picked by position before validation, so junk cannot shift which hop is used.
  const candidate = chain[chain.length - hops];
  return candidate !== undefined && isIp(candidate) ? candidate : undefined;
}

export function signatureHeader(ip: string, secret: string, at: number): string {
  const digest = createHmac("sha256", secret).update(`${at}.${ip}`).digest("hex");
  return `t=${at},v1=${digest}`;
}

export type ForwardingConfig = { secret: string | undefined; hops: number; now: number };

export function forwardingHeaders(
  incoming: Headers,
  { secret, hops, now }: ForwardingConfig,
): Record<string, string> {
  if (!secret) return {};
  const out: Record<string, string> = {};
  const ip = clientIp(incoming, hops);
  if (ip) {
    out["X-GoDaily-Client-IP"] = ip;
    out["X-GoDaily-Client-Signature"] = signatureHeader(ip, secret, now);
  }
  const userAgent = incoming.get("user-agent");
  if (userAgent) out["User-Agent"] = userAgent.slice(0, MAX_USER_AGENT);
  return out;
}
