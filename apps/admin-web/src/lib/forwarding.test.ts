import { describe, expect, it } from "vitest";
import { forwardingHeaders } from "./forwarding";

describe("client details forwarded to the API (security audit 2, S2-7)", () => {
  it("passes on the proxy's X-Forwarded-For chain and the browser's user agent", () => {
    const h = new Headers({
      "x-forwarded-for": "198.51.100.7, 10.0.0.5",
      "user-agent": "Mozilla/5.0 (Windows NT 10.0)",
    });
    expect(forwardingHeaders(h)).toEqual({
      "X-Forwarded-For": "198.51.100.7, 10.0.0.5",
      "User-Agent": "Mozilla/5.0 (Windows NT 10.0)",
    });
  });

  it("keeps IPv6 addresses", () => {
    const h = new Headers({ "x-forwarded-for": "2001:db8::1" });
    expect(forwardingHeaders(h)["X-Forwarded-For"]).toBe("2001:db8::1");
  });

  it("drops anything that is not an IP address", () => {
    // (Headers itself refuses CR/LF, so header splitting cannot reach this code.)
    const h = new Headers({
      "x-forwarded-for": "evil X-Injected: 1, <script>, unknown, 203.0.113.9",
    });
    expect(forwardingHeaders(h)["X-Forwarded-For"]).toBe("203.0.113.9");
  });

  it("caps the chain length and the user agent", () => {
    const chain = Array.from({ length: 40 }, (_, i) => `10.0.0.${i}`).join(", ");
    const out = forwardingHeaders(
      new Headers({ "x-forwarded-for": chain, "user-agent": "a".repeat(900) }),
    );
    // The last hops are kept: the client address the proxy appended is the rightmost.
    expect(out["X-Forwarded-For"]?.split(", ")).toHaveLength(10);
    expect(out["X-Forwarded-For"]?.endsWith("10.0.0.39")).toBe(true);
    expect(out["User-Agent"]).toHaveLength(255);
  });

  it("sends nothing when the request had no such headers", () => {
    expect(forwardingHeaders(new Headers())).toEqual({});
  });
});
