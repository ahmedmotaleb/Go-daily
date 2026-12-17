import { decimal, text, textOrNull } from "./parse";
import type { Ref } from "./finance-types";

/** Partners, ownership versions and the distribution report (API: /partners). */

export type Partner = { id: string; name: string; notes: string | null; is_active: boolean };

export type Stake = {
  partner: Ref;
  vehicle: Ref | null;
  percent: string;
  contribution: string | null;
};

export type OwnershipVersion = {
  id: string;
  effective_from: string;
  driver_share_percent: string;
  management_fee_percent: string;
  fee_remainder_partner: Ref | null;
  notes: string | null;
  stakes: Stake[];
  fixed_fees: { partner: Ref; monthly_amount: string }[];
  created_at: string;
  voided_at: string | null;
  void_reason: string | null;
};

export type Share = { partner: Ref; amount: string; percent: string | null };

export type VehicleSplit = {
  vehicle: Ref;
  revenue: string;
  fuel: string;
  other_expenses: string;
  net_after_expenses: string;
  driver_share: string;
  net_profit: string;
  maintenance: string;
  net_income: string;
  direct: Share[];
  to_pool: string;
  pending: number;
};

export type DistributionPeriod = {
  start: string;
  end: string;
  version_id: string | null;
  version_effective_from: string | null;
  driver_share_percent: string | null;
  management_fee_percent: string | null;
  vehicles: VehicleSplit[];
  pool: string;
  management_fee: string;
  fixed_fees: Share[];
  fee_remainder: Share | null;
  unassigned_fee: string;
  distributable: string;
  partners: Share[];
  warnings: string[];
};

export type Distribution = {
  date_from: string;
  date_to: string;
  periods: DistributionPeriod[];
  partners: {
    partner: Ref;
    dividends: string;
    direct: string;
    management_fee: string;
    total: string;
  }[];
  totals: Record<string, string>;
};

/** Per-partner defaults of the version form, taken from the latest live version. */
export type PartnerRow = {
  pool: string;
  directVehicle: string;
  direct: string;
  contribution: string;
  fee: string;
};

export function rowsFromVersion(
  partners: Partner[],
  version: OwnershipVersion | undefined,
): Record<string, PartnerRow> {
  const rows: Record<string, PartnerRow> = {};
  for (const p of partners) {
    rows[p.id] = { pool: "", directVehicle: "", direct: "", contribution: "", fee: "" };
  }
  for (const s of version?.stakes ?? []) {
    const row = rows[s.partner.id];
    if (!row) continue;
    if (s.vehicle === null) {
      row.pool = s.percent;
      row.contribution = s.contribution ?? "";
    } else if (row.directVehicle === "") {
      row.directVehicle = s.vehicle.id;
      row.direct = s.percent;
    }
  }
  for (const f of version?.fixed_fees ?? []) {
    const row = rows[f.partner.id];
    if (row) row.fee = f.monthly_amount;
  }
  return rows;
}

/**
 * Body of POST /partners/ownership-versions from the per-partner form:
 * `pool:<id>`, `direct_vehicle:<id>`, `direct:<id>`, `contribution:<id>`, `fee:<id>`.
 * Empty rows are skipped; the API validates sums and references.
 */
export function versionBody(formData: FormData, partnerIds: string[]) {
  const stakes: Record<string, unknown>[] = [];
  const fixedFees: Record<string, unknown>[] = [];
  for (const id of partnerIds) {
    const pool = decimal(formData, `pool:${id}`);
    if (pool !== undefined && Number(pool) !== 0) {
      stakes.push({
        partner_id: id,
        vehicle_id: null,
        percent: pool,
        contribution: decimal(formData, `contribution:${id}`) ?? null,
      });
    }
    const vehicle = text(formData, `direct_vehicle:${id}`);
    const direct = decimal(formData, `direct:${id}`);
    if (vehicle && direct !== undefined && Number(direct) !== 0) {
      stakes.push({ partner_id: id, vehicle_id: vehicle, percent: direct, contribution: null });
    }
    const fee = decimal(formData, `fee:${id}`);
    if (fee !== undefined && Number(fee) !== 0) {
      fixedFees.push({ partner_id: id, monthly_amount: fee });
    }
  }
  return {
    effective_from: text(formData, "effective_from"),
    driver_share_percent: decimal(formData, "driver_share_percent"),
    management_fee_percent: decimal(formData, "management_fee_percent"),
    fee_remainder_partner_id: text(formData, "fee_remainder_partner_id") ?? null,
    notes: textOrNull(formData, "notes"),
    stakes,
    fixed_fees: fixedFees,
  };
}

/** Pool percents of a version, summed in hundredths to avoid float drift. */
export function poolTotal(stakes: Stake[]): string {
  const cents = stakes
    .filter((s) => s.vehicle === null)
    .reduce((sum, s) => sum + Math.round(Number(s.percent) * 10000), 0);
  return (cents / 10000).toFixed(2);
}

/** Version in force on a date (versions sorted by any order; voided ones ignored). */
export function versionOn(versions: OwnershipVersion[], day: string): OwnershipVersion | undefined {
  return versions
    .filter((v) => v.voided_at === null && v.effective_from <= day)
    .sort((a, b) => b.effective_from.localeCompare(a.effective_from))[0];
}
