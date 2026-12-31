import type { PaidBy, RecordStatus, Ref } from "./finance-types";

export type ExpenseScope = "SHARED_OPERATING" | "OWNER_MAINTENANCE" | "DRIVER_ONLY";
export type DayLogStatus = "PENDING_REVIEW" | "APPROVED" | "REJECTED";
export type DayStatus = "WORK_SHIFT" | "DAY_OFF";
export type RevenueSource = "DRIVER_ENTERED" | "PLATFORM_STATEMENT";

export type DayFigures = {
  gross_revenue: string;
  shared_expenses: string;
  operating_remainder: string;
  owner_maintenance: string;
  driver_charges: string;
};

export type DayLog = DayFigures & {
  id: string;
  vehicle: Ref;
  drivers: Ref[];
  service_date: string;
  day_status: DayStatus;
  status: DayLogStatus;
  target_amount: string | null;
  submitted_at: string;
  reviewed_by: { id: string; full_name: string } | null;
  reviewed_at: string | null;
  review_note: string | null;
  pending_records: number;
};

export type DayRecord = {
  record: "revenue" | "fuel" | "expense" | "maintenance";
  record_id: string;
  kind: "REVENUE" | "SHARED" | "OWNER" | "DRIVER";
  scope: ExpenseScope | null;
  category_id: string | null;
  label: string;
  amount: string;
  driver: Ref | null;
  status: RecordStatus;
  paid_by: PaidBy | null;
  notes: string | null;
  spread: boolean;
  attachment_ids: string[];
};

export type DayLogDetail = DayLog & {
  records: DayRecord[];
  by_driver: (DayFigures & { driver: Ref | null })[];
  closeout_ids: string[];
  waiting_shifts: { shift_id: string; driver: Ref }[];
};

export type Issue = {
  code: string;
  message: string;
  vehicle_id: string | null;
  day: string | null;
  shift_id: string | null;
};

export type Week = {
  close_id: string | null;
  driver: Ref;
  period_start: string;
  period_end: string;
  gross_revenue: string;
  shared_expenses: string;
  operating_remainder: string;
  driver_share: string;
  company_share: string;
  driver_charges: string;
  self_paid_charges: string;
  net_amount: string;
  paid_amount: string;
  paid_on: string | null;
  ledger_balance: string;
  closed_at: string | null;
  can_close: boolean;
  issues: Issue[];
  days: {
    day: string;
    vehicle: string;
    day_status: DayStatus | null;
    gross_revenue: string;
    shared_expenses: string;
    operating_remainder: string;
    driver_charges: string;
  }[];
  charges: { day: string; vehicle: string; label: string; amount: string; paid_by: PaidBy }[];
};

export type Distribution = {
  id: string | null;
  shareholder: Ref;
  percentage: string;
  distributable_amount: string;
  paid_out_amount: string | null;
  reinvested_amount: string | null;
  note: string | null;
  allocated_at: string | null;
};

export type Month = {
  close_id: string | null;
  vehicle_id: string | null;
  pool_id: string | null;
  unit_name: string;
  month: string;
  gross_revenue: string;
  shared_expenses: string;
  operating_remainder: string;
  driver_share: string;
  company_gross_share: string;
  owner_maintenance: string;
  net_profit: string;
  loss_brought_forward: string;
  management_fee_percent: string;
  management_fee: string;
  distributable_profit: string;
  loss_carried_forward: string;
  distributions: Distribution[];
  closed_at: string | null;
  can_close: boolean;
  issues: Issue[];
};

type ReinvestmentTotals = {
  month_distributable: string;
  month_paid_out: string;
  month_reinvested: string;
  month_unallocated: string;
  total_paid_out: string;
  total_reinvested: string;
};

export type ReinvestmentSummary = ReinvestmentTotals & {
  month: string;
  shareholders: (ReinvestmentTotals & { shareholder: Ref })[];
};

export type Shareholder = {
  id: string;
  full_name: string;
  phone: string | null;
  notes: string | null;
  is_active: boolean;
};

export type Pool = {
  id: string;
  name: string;
  notes: string | null;
  is_active: boolean;
  members: { vehicle: Ref; effective_from: string; effective_to: string | null }[];
};

export type ProfitTerms = {
  id: string;
  driver_numerator: number;
  driver_denominator: number;
  revenue_source: RevenueSource;
  daily_target: string | null;
  effective_from: string;
  effective_to: string | null;
};

export type Ownership = {
  outstanding_loss: string;
  versions: {
    id: string;
    management_fee_percent: string;
    effective_from: string;
    effective_to: string | null;
    shares: { shareholder: Ref; percentage: string }[];
  }[];
};
