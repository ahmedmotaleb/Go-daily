import { describe, expect, it } from "vitest";
import { dayEdits, newDayLines } from "./day-edit";

const ID = "3f2b8c1e-0000-4000-8000-000000000001";
const OTHER = "3f2b8c1e-0000-4000-8000-000000000002";

function form(values: [string, string][]): FormData {
  const data = new FormData();
  values.forEach(([k, v]) => data.append(k, v));
  return data;
}

describe("dayEdits", () => {
  it("reads each row by its place and leaves empty fields out", () => {
    const data = form([
      ["record", `revenue:${ID}`],
      ["edits.0.amount", "٩٦٠٫٥"],
      ["record", `expense:${OTHER}`],
      ["edits.1.amount", "50"],
      ["edits.1.scope", "OWNER_MAINTENANCE"],
      ["edits.1.driver_id", ""],
    ]);
    expect(dayEdits(data)).toEqual([
      { record: "revenue", record_id: ID, amount: "960.5" },
      { record: "expense", record_id: OTHER, amount: "50", scope: "OWNER_MAINTENANCE" },
    ]);
  });

  it("sends nothing but the exclusion of an excluded row", () => {
    const data = form([
      ["record", `fuel:${ID}`],
      ["edits.0.amount", "50"],
      ["edits.0.reject", "on"],
    ]);
    expect(dayEdits(data)).toEqual([{ record: "fuel", record_id: ID, reject: true }]);
  });
});

describe("newDayLines", () => {
  it("turns the one choice into the right record and skips blank rows", () => {
    const data = form([
      ["lines.0.kind", ""],
      ["lines.1.kind", `fuel:${ID}`],
      ["lines.1.amount", "150"],
      ["lines.1.quantity", "12"],
      ["lines.1.cash_by", "DRIVER"],
      ["lines.2.kind", `expense:${OTHER}`],
      ["lines.2.amount", "40"],
      ["lines.2.cash_by", "COMPANY"],
      ["lines.2.notes", "إطار"],
      ["lines.3.kind", "revenue"],
      ["lines.3.cash_by", "DRIVER"],
    ]);
    expect(newDayLines(data)).toEqual([
      { record: "fuel", fuel_type_id: ID, amount: "150", quantity: "12", cash_by: "DRIVER" },
      {
        record: "expense",
        category_id: OTHER,
        amount: "40",
        cash_by: "COMPANY",
        notes: "إطار",
      },
      { record: "revenue", amount: "", cash_by: "DRIVER" },
    ]);
  });

  it("ignores a kind it does not know", () => {
    expect(newDayLines(form([["lines.0.kind", "statement:x"]]))).toEqual([]);
  });
});
