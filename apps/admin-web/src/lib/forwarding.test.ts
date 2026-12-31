import { describe, expect, it } from "vitest";
import { clientIp, forwardingHeaders, signatureHeader } from "./forwarding";

// Same vector as apps/api/tests/test_security_hardening_2.py: both sides must agree.
const SECRET = "test-bff-secret";
const VECTOR = "5b4363eed42a7bba6c14d756d2041873b69cab36c914e9df37d97a2007bfa34b";

describe("signed client address for the API (security audit 2, S2-7)", () => {
  it("signs exactly like the API verifies", () => {
    expect(signatureHeader("198.51.100.7", SECRET, 1_700_000_000)).toBe(
      `t=1700000000,v1=${VECTOR}`,
    );
  });

  it("takes the address the proxy appended, not one the browser sent", () => {
    // The browser claimed 1.2.3.4; nginx appended the real peer.
    const h = new Headers({ "x-forwarded-for": "1.2.3.4, 198.51.100.7" });
    expect(clientIp(h, 1)).toBe("198.51.100.7");
    // Behind two proxies, the client is one hop further left.
    expect(clientIp(new Headers({ "x-forwarded-for": "1.2.3.4, 198.51.100.7, 10.0.0.5" }), 2)).toBe(
      "198.51.100.7",
    );
  });

  it("keeps IPv6 and refuses anything that is not an address", () => {
    expect(clientIp(new Headers({ "x-forwarded-for": "2001:db8::1" }), 1)).toBe("2001:db8::1");
    expect(clientIp(new Headers({ "x-forwarded-for": "<script>" }), 1)).toBeUndefined();
    expect(clientIp(new Headers({ "x-forwarded-for": "unknown" }), 1)).toBeUndefined();
    expect(clientIp(new Headers({ "x-forwarded-for": "10.0.0.1" }), 3)).toBeUndefined();
    expect(clientIp(new Headers(), 1)).toBeUndefined();
  });

  it("sends the signed address and the user agent", () => {
    const h = new Headers({
      "x-forwarded-for": "198.51.100.7",
      "user-agent": "a".repeat(900),
    });
    const out = forwardingHeaders(h, { secret: SECRET, hops: 1, now: 1_700_000_000 });
    expect(out["X-GoDaily-Client-IP"]).toBe("198.51.100.7");
    expect(out["X-GoDaily-Client-Signature"]).toBe(`t=1700000000,v1=${VECTOR}`);
    expect(out["User-Agent"]).toHaveLength(255);
    expect(out["X-Forwarded-For"]).toBeUndefined();
  });

  it("sends no address without a secret", () => {
    const h = new Headers({ "x-forwarded-for": "198.51.100.7" });
    const out = forwardingHeaders(h, { secret: undefined, hops: 1, now: 1_700_000_000 });
    expect(out).toEqual({});
  });
});
