import type { DayLogStatus, DayStatus, ExpenseScope, Issue, RevenueSource } from "./profit-types";

export const SCOPE_LABELS: Record<ExpenseScope, string> = {
  SHARED_OPERATING: "تشغيل مشترك",
  OWNER_MAINTENANCE: "صيانة على المالك",
  DRIVER_ONLY: "على السائق",
};

export const DAY_LOG_STATUS_LABELS: Record<DayLogStatus, string> = {
  PENDING_REVIEW: "بانتظار المراجعة",
  APPROVED: "معتمد",
  REJECTED: "أُعيد للسائق",
};

export const DAY_STATUS_LABELS: Record<DayStatus, string> = {
  WORK_SHIFT: "يوم عمل",
  DAY_OFF: "إجازة",
};

export const REVENUE_SOURCE_LABELS: Record<RevenueSource, string> = {
  DRIVER_ENTERED: "تقفيل السائق بعد المراجعة",
  PLATFORM_STATEMENT: "كشف المنصة",
};

/** Whole piastres of a decimal string, or null. Money never goes through a float. */
function piastres(value: string): bigint | null {
  const m = /^(-?)(\d+)(?:\.(\d{1,2}))?$/.exec(value.trim());
  if (!m) return null;
  const amount = BigInt(m[2] ?? "0") * BigInt(100) + BigInt((m[3] ?? "").padEnd(2, "0"));
  return m[1] ? -amount : amount;
}

/** `total - part` as a decimal string; null when either is not an amount or part is out of range. */
export function remainderOf(total: string, part: string): string | null {
  const a = piastres(total);
  const b = piastres(part);
  if (a === null || b === null || b < BigInt(0) || b > a) return null;
  const digits = (a - b).toString().padStart(3, "0");
  return `${digits.slice(0, -2)}.${digits.slice(-2)}`;
}

export function isNegative(value: string): boolean {
  return (piastres(value) ?? BigInt(0)) < BigInt(0);
}

export function isZero(value: string): boolean {
  return piastres(value) === BigInt(0);
}

/** YYYY-MM-DD shifted by whole days (calendar arithmetic, no timezone involved). */
export function shiftDay(day: string, days: number): string {
  const d = new Date(`${day}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + days);
  return d.toISOString().slice(0, 10);
}

/** The Saturday that starts the week of `day`. */
export function weekStart(day: string): string {
  const weekday = new Date(`${day}T00:00:00Z`).getUTCDay();
  return shiftDay(day, -((weekday + 1) % 7));
}

export function monthStart(day: string): string {
  return `${day.slice(0, 7)}-01`;
}

/** First day of the month `offset` months away. */
export function shiftMonth(day: string, offset: number): string {
  const d = new Date(`${monthStart(day)}T00:00:00Z`);
  d.setUTCMonth(d.getUTCMonth() + offset);
  return d.toISOString().slice(0, 10);
}

export type Preset = { label: string; date_from: string; date_to: string };

/** Quick periods for reports. «هذا الأسبوع» and «هذا الشهر» run up to today. */
export function periodPresets(today: string): Preset[] {
  const week = weekStart(today);
  const month = monthStart(today);
  return [
    { label: "هذا الأسبوع", date_from: week, date_to: today },
    { label: "الأسبوع الماضي", date_from: shiftDay(week, -7), date_to: shiftDay(week, -1) },
    { label: "هذا الشهر", date_from: month, date_to: today },
    { label: "الشهر الماضي", date_from: shiftMonth(month, -1), date_to: shiftDay(month, -1) },
  ];
}

/** Where an open point is settled, or null when it is not tied to one day. */
export function issueLink(issue: Issue): string | null {
  if (issue.shift_id) return `/shifts/${issue.shift_id}/closeout`;
  if (!issue.vehicle_id || !issue.day) return null;
  if (issue.code === "MISSING_STATEMENT") {
    return `/finance/ride-hailing?vehicle_id=${issue.vehicle_id}`;
  }
  return `/profit/days?vehicle_id=${issue.vehicle_id}&date_from=${issue.day}&date_to=${issue.day}`;
}

/** «YYYY-MM» from a month input or a date, as the first of that month. */
export function parseMonth(value: string | undefined): string | undefined {
  return value && /^\d{4}-(0[1-9]|1[0-2])(-\d{2})?$/.test(value)
    ? `${value.slice(0, 7)}-01`
    : undefined;
}
