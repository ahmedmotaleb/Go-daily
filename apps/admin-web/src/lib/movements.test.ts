import { describe, expect, it } from "vitest";
import {
  inOut,
  type Movement,
  movementCounts,
  movementDetail,
  movementHref,
  totalFor,
} from "./movements";

const row = (over: Partial<Movement>): Movement => ({
  kind: "expense",
  id: "r1",
  day: "2026-12-14",
  occurred_at: "2026-12-14T08:00:00Z",
  direction: "out",
  amount: "300.00",
  status: "APPROVED",
  detail: "إصلاح",
  quantity: null,
  unit: null,
  expense_group: null,
  vehicle_id: null,
  vehicle_plate: null,
  driver_id: null,
  driver_name: null,
  created_by_name: null,
  ...over,
});

describe("movements", () => {
  it("links each row to its own record", () => {
    expect(movementHref(row({ kind: "revenue" }))).toBe("/finance/revenue/r1");
    expect(movementHref(row({ kind: "fuel" }))).toBe("/finance/fuel/r1");
    expect(movementHref(row({ kind: "expense" }))).toBe("/finance/expenses/r1");
    expect(movementHref(row({ kind: "cash_collection" }))).toBe("/cash?date=2026-12-14");
  });

  it("describes the row in Arabic", () => {
    expect(movementDetail(row({ kind: "revenue", detail: "PRIVATE_TRIP" }))).toBe("رحلة خاصة");
    expect(movementDetail(row({ expense_group: "MAINTENANCE" }))).toBe("إصلاح · صيانة");
    expect(movementDetail(row({ kind: "cash_collection", detail: null }))).toBe("—");
  });

  it("splits the amount into the in or out column", () => {
    expect(inOut(row({ direction: "in", amount: "5" }))).toEqual({ in: "5", out: null });
    expect(inOut(row({ direction: "out", amount: "7" }))).toEqual({ in: null, out: "7" });
  });

  it("counts approved records and recorded collections only", () => {
    expect(movementCounts("APPROVED")).toBe(true);
    expect(movementCounts("RECORDED")).toBe(true);
    expect(movementCounts("SUBMITTED")).toBe(false);
    expect(movementCounts("VOIDED")).toBe(false);
  });

  it("finds a kind's total", () => {
    const page = {
      items: [],
      total: 0,
      page: 1,
      page_size: 25,
      kinds: ["fuel" as const],
      totals: [{ kind: "fuel" as const, amount: "10.00", pending_count: 2 }],
      money_in: null,
      money_out: "10.00",
      balance: null,
      maintenance: "0.00",
    };
    expect(totalFor(page, "fuel")?.pending_count).toBe(2);
    expect(totalFor(page, "revenue")).toBeUndefined();
  });
});
