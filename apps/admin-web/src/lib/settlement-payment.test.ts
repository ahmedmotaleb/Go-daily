import { describe, expect, it } from "vitest";
import { paymentSuggestion } from "./settlement-payment";

describe("paymentSuggestion", () => {
  it("suggests what is still due under the settlement", () => {
    expect(paymentSuggestion("1050.00", null, "1500.00")).toEqual({
      remaining: "1050.00",
      suggested: "1050.00",
      reason: "REMAINING",
    });
    expect(paymentSuggestion("1050.00", "300.50", "2000")).toMatchObject({
      remaining: "749.50",
      suggested: "749.50",
    });
  });

  it("never suggests more than the account shows in the driver's favour", () => {
    expect(paymentSuggestion("1050.00", null, "400.25")).toEqual({
      remaining: "1050.00",
      suggested: "400.25",
      reason: "BALANCE_LOWER",
    });
    expect(paymentSuggestion("1050.00", null, "-8150.00")).toMatchObject({
      suggested: null,
      reason: "BALANCE_NOT_IN_FAVOUR",
    });
  });

  it("suggests nothing once paid in full", () => {
    expect(paymentSuggestion("100.00", "100.00", "500")).toEqual({
      remaining: "0.00",
      suggested: null,
      reason: "NOTHING_DUE",
    });
  });

  it("is exact in piastres (no floating point)", () => {
    expect(paymentSuggestion("0.30", "0.10", null).remaining).toBe("0.20");
  });
});
