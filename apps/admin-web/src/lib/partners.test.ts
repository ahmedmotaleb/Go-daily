import { describe, expect, it } from "vitest";
import {
  type OwnershipVersion,
  poolTotal,
  rowsFromVersion,
  versionBody,
  versionOn,
} from "./partners";

const A = { id: "a", name: "شريك أ" };
const B = { id: "b", name: "شريك ب" };
const BUS = { id: "v1", name: "باص 1" };

function version(over: Partial<OwnershipVersion>): OwnershipVersion {
  return {
    id: "x",
    effective_from: "2026-01-01",
    driver_share_percent: "33.3333",
    management_fee_percent: "10.0000",
    fee_remainder_partner: A,
    notes: null,
    stakes: [],
    fixed_fees: [],
    created_at: "2026-01-01T00:00:00Z",
    voided_at: null,
    void_reason: null,
    ...over,
  };
}

function fd(entries: Record<string, string>) {
  const f = new FormData();
  for (const [k, v] of Object.entries(entries)) f.set(k, v);
  return f;
}

describe("versionBody", () => {
  it("builds pool and direct stakes and fixed fees, skipping empty rows", () => {
    const body = versionBody(
      fd({
        effective_from: "2026-09-24",
        driver_share_percent: "33.33",
        management_fee_percent: "10",
        fee_remainder_partner_id: "a",
        "pool:a": "60",
        "contribution:a": "١٠٠٠٠٠",
        "pool:b": "40",
        "direct_vehicle:b": "v1",
        "direct:b": "58.06",
        "fee:b": "300",
        "pool:c": "",
        "fee:c": "0",
      }),
      ["a", "b", "c"],
    );
    expect(body.effective_from).toBe("2026-09-24");
    expect(body.fee_remainder_partner_id).toBe("a");
    expect(body.stakes).toEqual([
      { partner_id: "a", vehicle_id: null, percent: "60", contribution: "100000" },
      { partner_id: "b", vehicle_id: null, percent: "40", contribution: null },
      { partner_id: "b", vehicle_id: "v1", percent: "58.06", contribution: null },
    ]);
    expect(body.fixed_fees).toEqual([{ partner_id: "b", monthly_amount: "300" }]);
  });

  it("ignores a direct percent without a vehicle", () => {
    const body = versionBody(fd({ "direct:a": "50" }), ["a"]);
    expect(body.stakes).toEqual([]);
    expect(body.fee_remainder_partner_id).toBeNull();
  });
});

describe("rowsFromVersion", () => {
  it("prefills the form from the latest version", () => {
    const v = version({
      stakes: [
        { partner: A, vehicle: null, percent: "60.0000", contribution: "1000.00" },
        { partner: B, vehicle: BUS, percent: "58.0600", contribution: null },
      ],
      fixed_fees: [{ partner: B, monthly_amount: "500.00" }],
    });
    const rows = rowsFromVersion(
      [
        { ...A, notes: null, is_active: true },
        { ...B, notes: null, is_active: true },
      ],
      v,
    );
    expect(rows.a).toEqual({
      pool: "60.0000",
      directVehicle: "",
      direct: "",
      contribution: "1000.00",
      fee: "",
    });
    expect(rows.b).toMatchObject({ directVehicle: "v1", direct: "58.0600", fee: "500.00" });
  });
});

describe("poolTotal and versionOn", () => {
  it("sums pool stakes only", () => {
    expect(
      poolTotal([
        { partner: A, vehicle: null, percent: "33.3333", contribution: null },
        { partner: B, vehicle: null, percent: "66.6667", contribution: null },
        { partner: B, vehicle: BUS, percent: "58.06", contribution: null },
      ]),
    ).toBe("100.00");
  });

  it("finds the live version in force on a day", () => {
    const old = version({ id: "old", effective_from: "2026-01-01" });
    const voided = version({ id: "void", effective_from: "2026-06-01", voided_at: "2026-06-02" });
    const fresh = version({ id: "new", effective_from: "2026-09-24" });
    expect(versionOn([fresh, voided, old], "2026-07-01")?.id).toBe("old");
    expect(versionOn([fresh, voided, old], "2026-09-24")?.id).toBe("new");
    expect(versionOn([fresh], "2025-12-31")).toBeUndefined();
  });
});
