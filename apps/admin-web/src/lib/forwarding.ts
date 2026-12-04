/**
 * Client details the BFF passes on to the API (security audit 2, S2-7).
 *
 * Every API call is made from this server, so without these headers the API
 * sees the web server's address for every staff member: one office-wide
 * login throttle (anyone could exhaust it and block every login) and audit
 * records without the real client. The API trusts X-Forwarded-For only from
 * the addresses in its FORWARDED_ALLOW_IPS, so this has no effect until the
 * web server is listed there, and the web server must only be reachable
 * through the reverse proxy (docs/DEPLOYMENT.md).
 */

const MAX_HOPS = 10;
const MAX_USER_AGENT = 255;
const IPV4 = /^(?:\d{1,3}\.){3}\d{1,3}$/;
const IPV6 = /^[0-9a-fA-F:]{2,39}$/;

function isIp(value: string): boolean {
  return IPV4.test(value) || (value.includes(":") && IPV6.test(value));
}

export function forwardingHeaders(incoming: Headers): Record<string, string> {
  const out: Record<string, string> = {};
  const chain = (incoming.get("x-forwarded-for") ?? "")
    .split(",")
    .map((part) => part.trim())
    .filter(isIp)
    // The proxy appends the address it saw last; keep the nearest hops.
    .slice(-MAX_HOPS);
  if (chain.length) out["X-Forwarded-For"] = chain.join(", ");
  const userAgent = incoming.get("user-agent");
  if (userAgent) out["User-Agent"] = userAgent.slice(0, MAX_USER_AGENT);
  return out;
}
