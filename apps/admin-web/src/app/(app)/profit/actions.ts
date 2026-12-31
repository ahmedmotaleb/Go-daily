"use server";

import { revalidatePath } from "next/cache";
import { redirect } from "next/navigation";
import { api, ApiError } from "@/lib/api";
import { boundId, boundOneOf } from "@/lib/bound";
import { dayEdits, newDayLines } from "@/lib/day-edit";
import { errorToFormState, formValues } from "@/lib/form-state";
import type { FormState } from "@/lib/forms";
import { compact, checkbox, decimal, int, text, textOrNull } from "@/lib/parse";
import { parseMonth, remainderOf } from "@/lib/profit";

/** Every profit screen reads the same records: refresh them together. */
async function send(
  call: () => Promise<unknown>,
  formData: FormData,
  message: string,
): Promise<FormState> {
  try {
    await call();
  } catch (error) {
    return errorToFormState(error, formValues(formData));
  }
  revalidatePath("/profit", "layout");
  return { ok: true, message };
}

const reason = (formData: FormData) => ({ reason: text(formData, "reason") ?? "" });

// --- Day review --------------------------------------------------------------------

export async function approveDayAction(
  id: string,
  _: FormState,
  formData: FormData,
): Promise<FormState> {
  id = boundId(id);
  return send(() => api.post(`/profit/day-logs/${id}/approve`), formData, "تم اعتماد اليوم.");
}

export async function editDayAction(
  id: string,
  _: FormState,
  formData: FormData,
): Promise<FormState> {
  id = boundId(id);
  const approve = !checkbox(formData, "keep_open");
  const body = {
    ...reason(formData),
    edits: dayEdits(formData),
    lines: newDayLines(formData),
    day_status: text(formData, "day_status"),
    approve,
  };
  return send(
    () => api.post(`/profit/day-logs/${id}/edit-approve`, compact(body)),
    formData,
    approve
      ? "تم التعديل والاعتماد، وكل تغيير محفوظ في سجل المراجعة."
      : "تم حفظ التعديل، واليوم ما زال بانتظار الاعتماد.",
  );
}

export async function returnDayAction(
  id: string,
  op: "return" | "reopen",
  _: FormState,
  formData: FormData,
): Promise<FormState> {
  id = boundId(id);
  op = boundOneOf(op, ["return", "reopen"] as const);
  return send(
    () => api.post(`/profit/day-logs/${id}/${op}`, reason(formData)),
    formData,
    op === "return" ? "أُعيد اليوم للسائق مع السبب." : "أُعيد فتح اليوم للمراجعة.",
  );
}

/** Opens the day, or goes to it if it is already there. */
export async function openDayAction(_: FormState, formData: FormData): Promise<FormState> {
  let id: unknown;
  try {
    const day = await api.post<{ id: string }>(
      "/profit/day-logs",
      compact({
        vehicle_id: text(formData, "vehicle_id"),
        service_date: text(formData, "service_date"),
        day_status: text(formData, "day_status"),
      }),
    );
    id = day.id;
  } catch (error) {
    if (!(error instanceof ApiError && error.code === "duplicate_day")) {
      return errorToFormState(error, formValues(formData));
    }
    id = error.body.details?.log_id;
  }
  revalidatePath("/profit", "layout");
  redirect(`/profit/days/${boundId(id)}`);
}

// --- Weeks ---------------------------------------------------------------------------

export async function closeWeekAction(
  driverId: string,
  periodStart: string,
  _: FormState,
  formData: FormData,
): Promise<FormState> {
  const body = { driver_id: boundId(driverId), period_start: periodStart };
  return send(
    () => api.post("/profit/weeks/close", body),
    formData,
    "تم إقفال الأسبوع وترحيل الصافي إلى حساب السائق.",
  );
}

export async function payWeekAction(
  id: string,
  _: FormState,
  formData: FormData,
): Promise<FormState> {
  id = boundId(id);
  return send(
    () =>
      api.post(
        `/profit/weeks/${id}/pay`,
        compact({
          amount: decimal(formData, "amount"),
          paid_on: text(formData, "paid_on"),
          method: text(formData, "method"),
          reference: text(formData, "reference"),
        }),
      ),
    formData,
    "تم تسجيل الدفع. لم يحوّل النظام أي مبلغ.",
  );
}

export async function voidCloseAction(
  layer: "weeks" | "months",
  id: string,
  _: FormState,
  formData: FormData,
): Promise<FormState> {
  layer = boundOneOf(layer, ["weeks", "months"] as const);
  id = boundId(id);
  return send(
    () => api.post(`/profit/${layer}/${id}/void`, reason(formData)),
    formData,
    "تم إلغاء الإقفال. السجل محفوظ مع السبب.",
  );
}

// --- Months and distributions -------------------------------------------------------------

export async function closeMonthAction(
  unit: { vehicle_id?: string; pool_id?: string },
  month: string,
  _: FormState,
  formData: FormData,
): Promise<FormState> {
  const body = unit.pool_id
    ? { pool_id: boundId(unit.pool_id), month }
    : { vehicle_id: boundId(unit.vehicle_id), month };
  return send(() => api.post("/profit/months/close", body), formData, "تم إقفال الشهر.");
}

export async function allocateAction(
  id: string,
  mode: "payout" | "reinvest" | "split" | "undo",
  amount: string,
  _: FormState,
  formData: FormData,
): Promise<FormState> {
  id = boundId(id);
  mode = boundOneOf(mode, ["payout", "reinvest", "split", "undo"] as const);
  const paid =
    mode === "payout"
      ? amount
      : mode === "reinvest"
        ? "0"
        : (decimal(formData, "paid_out_amount") ?? "");
  const reinvested = remainderOf(amount, paid);
  if (mode !== "undo" && reinvested === null) {
    return {
      ok: false,
      message: "راجع المبلغ",
      fieldErrors: { paid_out_amount: `أدخل مبلغًا من 0 إلى ${amount}` },
      values: formValues(formData),
    };
  }
  return send(
    () =>
      api.post(`/profit/distributions/${id}/allocate`, {
        paid_out_amount: mode === "undo" ? null : paid,
        reinvested_amount: mode === "undo" ? null : reinvested,
        note: textOrNull(formData, "note"),
      }),
    formData,
    mode === "undo" ? "تم إلغاء التسجيل." : "تم تسجيل التوزيع.",
  );
}

// --- Owners ------------------------------------------------------------------------------

export async function saveShareholderAction(
  id: string | null,
  _: FormState,
  formData: FormData,
): Promise<FormState> {
  const body = {
    full_name: text(formData, "full_name") ?? "",
    phone: textOrNull(formData, "phone"),
    notes: textOrNull(formData, "notes"),
  };
  return send(
    () =>
      id === null
        ? api.post("/shareholders", body)
        : api.patch(`/shareholders/${boundId(id)}`, {
            ...body,
            is_active: checkbox(formData, "is_active"),
          }),
    formData,
    "تم الحفظ.",
  );
}

export async function createPoolAction(_: FormState, formData: FormData): Promise<FormState> {
  const body = { name: text(formData, "name") ?? "", notes: textOrNull(formData, "notes") };
  return send(() => api.post("/vehicle-pools", body), formData, "تم إنشاء المجموعة.");
}

export async function addPoolVehicleAction(
  poolId: string,
  _: FormState,
  formData: FormData,
): Promise<FormState> {
  poolId = boundId(poolId);
  const body = {
    vehicle_id: text(formData, "vehicle_id"),
    effective_from: parseMonth(text(formData, "effective_from")),
  };
  return send(
    () => api.post(`/vehicle-pools/${poolId}/vehicles`, body),
    formData,
    "تمت إضافة المركبة للمجموعة.",
  );
}

export async function removePoolVehicleAction(
  poolId: string,
  vehicleId: string,
  _: FormState,
  formData: FormData,
): Promise<FormState> {
  const path = `/vehicle-pools/${boundId(poolId)}/vehicles/${boundId(vehicleId)}/remove`;
  const body = { from_month: parseMonth(text(formData, "from_month")) };
  return send(() => api.post(path, body), formData, "تم إخراج المركبة من المجموعة.");
}

export async function setOwnershipAction(
  unit: { vehicle_id?: string; pool_id?: string },
  _: FormState,
  formData: FormData,
): Promise<FormState> {
  const holders = formData.getAll("shareholder_id").map(String);
  const percentages = formData.getAll("percentage").map((v) => String(v).trim());
  const shares = holders
    .map((shareholder_id, i) => ({ shareholder_id, percentage: percentages[i] ?? "" }))
    .filter((s) => s.shareholder_id !== "" || s.percentage !== "");
  const body = {
    ...(unit.pool_id
      ? { pool_id: boundId(unit.pool_id) }
      : { vehicle_id: boundId(unit.vehicle_id) }),
    effective_from: parseMonth(text(formData, "effective_from")),
    management_fee_percent: decimal(formData, "management_fee_percent"),
    shares,
  };
  return send(() => api.post("/profit/ownership", compact(body)), formData, "تم حفظ الملكية.");
}

export async function setTermsAction(
  vehicleId: string,
  _: FormState,
  formData: FormData,
): Promise<FormState> {
  vehicleId = boundId(vehicleId);
  const body = compact({
    effective_from: text(formData, "effective_from"),
    driver_numerator: int(formData, "driver_numerator"),
    driver_denominator: int(formData, "driver_denominator"),
    revenue_source: text(formData, "revenue_source"),
    daily_target: decimal(formData, "daily_target"),
  });
  return send(
    () => api.post(`/vehicles/${vehicleId}/profit-terms`, body),
    formData,
    "تم حفظ شروط التوزيع.",
  );
}

export async function endTermsAction(
  vehicleId: string,
  _: FormState,
  formData: FormData,
): Promise<FormState> {
  vehicleId = boundId(vehicleId);
  return send(
    () =>
      api.post(`/vehicles/${vehicleId}/profit-terms/end`, { last_day: text(formData, "last_day") }),
    formData,
    "تم إنهاء شروط التوزيع.",
  );
}
