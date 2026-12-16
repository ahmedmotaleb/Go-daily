/**
 * One table of every money movement (GET /api/v1/finance/movements): revenue,
 * fuel, expenses and driver cash handed over. Each row still belongs to its own
 * record; the links below open that record for review, correction or receipts.
 */
import { EXPENSE_GROUP_LABELS, RECORD_STATUS_LABELS, REVENUE_KIND_LABELS } from "./finance-labels";
import type { ExpenseGroup, RecordStatus, RevenueKind } from "./finance-types";

export const MOVEMENT_KINDS = ["revenue", "fuel", "expense", "cash_collection"] as const;
export type MovementKind = (typeof MOVEMENT_KINDS)[number];

/** RECORDED: a cash collection (no review step) that is not voided. */
export type MovementStatus = RecordStatus | "RECORDED";
export const MOVEMENT_STATUSES = [
  "SUBMITTED",
  "APPROVED",
  "REJECTED",
  "VOIDED",
  "RECORDED",
] as const satisfies readonly MovementStatus[];

export type Movement = {
  kind: MovementKind;
  id: string;
  day: string;
  occurred_at: string | null;
  direction: "in" | "out";
  amount: string;
  status: MovementStatus;
  detail: string | null;
  quantity: string | null;
  unit: string | null;
  expense_group: ExpenseGroup | null;
  vehicle_id: string | null;
  vehicle_plate: string | null;
  driver_id: string | null;
  driver_name: string | null;
  created_by_name: string | null;
};

export type MovementPage = {
  items: Movement[];
  total: number;
  page: number;
  page_size: number;
  kinds: MovementKind[];
  totals: { kind: MovementKind; amount: string; pending_count: number }[];
  money_in: string | null;
  money_out: string;
  balance: string | null;
  maintenance: string;
};

export const MOVEMENT_KIND_LABELS: Record<MovementKind, string> = {
  revenue: "إيراد",
  fuel: "وقود",
  expense: "مصروف",
  cash_collection: "تحصيل نقدية",
};

export const MOVEMENT_STATUS_LABELS: Record<MovementStatus, string> = {
  ...RECORD_STATUS_LABELS,
  RECORDED: "مُسجّل",
};

/** The permission that lets a user add a record of this kind. */
export const MOVEMENT_WRITE_PERMISSION: Record<MovementKind, string> = {
  revenue: "revenue:write",
  fuel: "fuel:write",
  expense: "expenses:write",
  cash_collection: "cash:collect",
};

export const MOVEMENT_NEW_PATH: Record<MovementKind, string> = {
  revenue: "/finance/revenue/new",
  fuel: "/finance/fuel/new",
  expense: "/finance/expenses/new",
  cash_collection: "/cash",
};

/** Where a row's own record lives. A collection opens the cash board of its day. */
export function movementHref(row: Pick<Movement, "kind" | "id" | "day">): string {
  switch (row.kind) {
    case "revenue":
      return `/finance/revenue/${row.id}`;
    case "fuel":
      return `/finance/fuel/${row.id}`;
    case "expense":
      return `/finance/expenses/${row.id}`;
    case "cash_collection":
      return `/cash?date=${row.day}`;
  }
}

/** Arabic description: revenue kind, fuel type, expense category (+ group), or the note. */
export function movementDetail(row: Movement): string {
  if (row.kind === "revenue") {
    return REVENUE_KIND_LABELS[row.detail as RevenueKind] ?? row.detail ?? "—";
  }
  if (row.kind === "expense" && row.expense_group) {
    return `${row.detail ?? "—"} · ${EXPENSE_GROUP_LABELS[row.expense_group]}`;
  }
  return row.detail || "—";
}

/** Counts toward the totals: approved, or a recorded (not voided) collection. */
export function movementCounts(status: MovementStatus): boolean {
  return status === "APPROVED" || status === "RECORDED";
}

/** Amount for the "in" and "out" columns (the other one stays empty). */
export function inOut(row: Pick<Movement, "direction" | "amount">): {
  in: string | null;
  out: string | null;
} {
  return row.direction === "in" ? { in: row.amount, out: null } : { in: null, out: row.amount };
}

export function totalFor(page: MovementPage, kind: MovementKind) {
  return page.totals.find((t) => t.kind === kind);
}
