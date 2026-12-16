import { describe, expect, it } from "vitest";
import { isActiveItem, isActivePath, navForPermissions } from "./navigation";

describe("navigation", () => {
  it("hides items without permission", () => {
    const labels = navForPermissions(["vehicles:read"]).map((i) => i.href);
    expect(labels).toContain("/");
    expect(labels).toContain("/vehicles");
    expect(labels).not.toContain("/users");
  });

  it("shows /pilot only with every permission GET /api/v1/pilot requires", () => {
    const hrefs = (perms: string[]) => navForPermissions(perms).map((i) => i.href);
    // Operations: cash and tracking, no revenue. Accountant: cash and revenue, no tracking.
    expect(hrefs(["cash:read", "tracking:read"])).not.toContain("/pilot");
    expect(hrefs(["cash:read", "revenue:read"])).not.toContain("/pilot");
    expect(hrefs(["cash:read", "revenue:read", "tracking:read"])).toContain("/pilot");
  });

  it("puts every finance page under one item", () => {
    const hrefs = (perms: string[]) => navForPermissions(perms).map((i) => i.href);
    for (const old of [
      "/finance/revenue",
      "/finance/fuel",
      "/finance/expenses",
      "/cash",
      "/finance/settlements",
      "/finance/profitability",
      "/finance/ride-hailing",
      "/finance/stations",
    ]) {
      expect(
        hrefs([
          "revenue:read",
          "fuel:read",
          "expenses:read",
          "cash:read",
          "settlements:read",
          "profitability:read",
        ]),
      ).not.toContain(old);
    }
    // Any one of the four is enough (operations reads fuel but not revenue).
    expect(hrefs(["fuel:read"])).toContain("/finance/movements");
    expect(hrefs(["vehicles:read"])).not.toContain("/finance/movements");
    const item = navForPermissions(["cash:read"]).find((i) => i.href === "/finance/movements")!;
    expect(isActiveItem("/finance/revenue/abc", item)).toBe(true);
    expect(isActiveItem("/cash", item)).toBe(true);
    expect(isActiveItem("/finance/settlements/x", item)).toBe(true);
    expect(isActiveItem("/finance/settings", item)).toBe(false);
  });

  it("matches nested paths", () => {
    expect(isActivePath("/users/123", "/users")).toBe(true);
    expect(isActivePath("/usersx", "/users")).toBe(false);
    expect(isActivePath("/users", "/")).toBe(false);
    expect(isActivePath("/", "/")).toBe(true);
  });
});
