import { describe, expect, it } from "vitest";
import { activeFinanceTab, FINANCE_READ_PERMISSIONS, financeTabsFor } from "./finance-tabs";

describe("finance tabs", () => {
  it("shows only the tabs a role may read", () => {
    const ops = financeTabsFor(["fuel:read", "expenses:read", "cash:read"]).map((t) => t.href);
    expect(ops).toContain("/finance/movements");
    expect(ops).toContain("/finance/stations");
    expect(ops).not.toContain("/finance/revenue");
    expect(ops).not.toContain("/finance/ride-hailing");
    expect(ops).not.toContain("/finance/partners");
    expect(financeTabsFor(["settlements:read"]).map((t) => t.href)).toEqual([
      "/finance/settlements",
    ]);
  });

  it("finds the tab of nested pages and none for settings", () => {
    const tabs = financeTabsFor(FINANCE_READ_PERMISSIONS);
    expect(activeFinanceTab("/finance/revenue/abc", tabs)?.href).toBe("/finance/revenue");
    expect(activeFinanceTab("/finance/fuel/new", tabs)?.href).toBe("/finance/fuel");
    expect(activeFinanceTab("/finance/partners/versions", tabs)?.href).toBe("/finance/partners");
    expect(activeFinanceTab("/finance/settings", tabs)).toBeUndefined();
  });
});
