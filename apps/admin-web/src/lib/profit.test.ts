import { describe, expect, it } from "vitest";
import {
  isNegative,
  isZero,
  issueLink,
  parseMonth,
  periodPresets,
  remainderOf,
  shiftMonth,
  weekStart,
} from "./profit";

describe("remainderOf", () => {
  it("is exact to the piastre", () => {
    expect(remainderOf("900.00", "600")).toBe("300.00");
    expect(remainderOf("0.30", "0.1")).toBe("0.20");
    expect(remainderOf("12345678901234.56", "0.01")).toBe("12345678901234.55");
    expect(remainderOf("5.00", "5.00")).toBe("0.00");
  });

  it("refuses amounts outside the total and text", () => {
    expect(remainderOf("10.00", "10.01")).toBeNull();
    expect(remainderOf("10.00", "-1")).toBeNull();
    expect(remainderOf("10.00", "1.005")).toBeNull();
    expect(remainderOf("10.00", "abc")).toBeNull();
  });
});

describe("issueLink", () => {
  const issue = { message: "", vehicle_id: "v1", day: "2026-12-05", shift_id: null };

  it("leads to the screen that settles the point", () => {
    expect(issueLink({ ...issue, code: "DAY_NOT_APPROVED" })).toBe(
      "/profit/days?vehicle_id=v1&date_from=2026-12-05&date_to=2026-12-05",
    );
    expect(issueLink({ ...issue, code: "SHIFT_NOT_CLOSED_OUT", shift_id: "s1" })).toBe(
      "/shifts/s1/closeout",
    );
    expect(issueLink({ ...issue, code: "MISSING_STATEMENT" })).toBe(
      "/finance/ride-hailing?vehicle_id=v1",
    );
    expect(issueLink({ ...issue, code: "NO_OWNERS", vehicle_id: null, day: null })).toBeNull();
  });
});

describe("signs", () => {
  it("reads decimal strings", () => {
    expect(isNegative("-0.01")).toBe(true);
    expect(isNegative("0.00")).toBe(false);
    expect(isZero("0.00")).toBe(true);
    expect(isZero("0.01")).toBe(false);
  });
});

describe("periods", () => {
  it("starts the week on Saturday", () => {
    expect(weekStart("2026-01-03")).toBe("2026-01-03"); // Saturday
    expect(weekStart("2026-01-09")).toBe("2026-01-03"); // Friday
    expect(weekStart("2026-01-04")).toBe("2026-01-03"); // Sunday
  });

  it("crosses year ends", () => {
    expect(shiftMonth("2026-01-15", -1)).toBe("2025-12-01");
    const [, lastWeek, , lastMonth] = periodPresets("2026-01-01");
    expect(lastMonth).toMatchObject({ date_from: "2025-12-01", date_to: "2025-12-31" });
    expect(lastWeek).toMatchObject({ date_from: "2025-12-20", date_to: "2025-12-26" });
  });

  it("parses month inputs", () => {
    expect(parseMonth("2026-02")).toBe("2026-02-01");
    expect(parseMonth("2026-02-17")).toBe("2026-02-01");
    expect(parseMonth("2026-13")).toBeUndefined();
    expect(parseMonth(undefined)).toBeUndefined();
  });
});
