import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { approveDayAction, editDayAction, returnDayAction } from "@/app/(app)/profit/actions";
import { AuditTrail } from "@/components/audit-trail";
import { RecordStatusBadge } from "@/components/finance/review";
import { ActionForm } from "@/components/forms/action-form";
import { CheckboxField, FieldError, SelectField, TextField } from "@/components/forms/fields";
import { NewLines } from "@/components/profit/new-lines";
import { DayLogBadge, Money, Waterfall } from "@/components/profit/parts";
import { Alert } from "@/components/ui/alert";
import { Card, CardBody, CardHeader } from "@/components/ui/card";
import { PageHeader } from "@/components/ui/page-header";
import { Table, TD, TH, THead, TR } from "@/components/ui/table";
import { api } from "@/lib/api";
import { can, requirePermission } from "@/lib/auth";
import { options, PAID_BY_LABELS } from "@/lib/finance-labels";
import { fleetOptions, type Option } from "@/lib/finance-refs";
import { formatDate, formatDateTime } from "@/lib/format";
import { DAY_STATUS_LABELS, SCOPE_LABELS } from "@/lib/profit";
import type { ExpenseCategory, FuelType } from "@/lib/finance-types";
import type { DayLogDetail, DayRecord } from "@/lib/profit-types";

export const metadata: Metadata = { title: "مراجعة يوم" };

const RECORD_PAGE: Record<DayRecord["record"], string> = {
  revenue: "/finance/revenue",
  fuel: "/finance/fuel",
  expense: "/finance/expenses",
  maintenance: "/maintenance/records",
};

/** The record's own category stays selected even after it was switched off. */
function withCurrent(list: Option[], value: string, label: string): Option[] {
  return list.some((o) => o.value === value) ? list : [{ value, label }, ...list];
}

export default async function DayLogPage({ params }: PageProps<"/profit/days/[id]">) {
  const me = await requirePermission("revenue:read");
  const { id } = await params;
  if (!/^[0-9a-f-]{36}$/.test(id)) notFound();
  const day = await api.get<DayLogDetail | null>(`/profit/day-logs/${id}`, undefined, {
    allow404: true,
  });
  if (!day) notFound();
  const canReview = can(me, "revenue:approve") && can(me, "expenses:approve");
  const pending = day.status === "PENDING_REVIEW";
  const editable = day.records.filter((r) => !r.spread && r.record !== "maintenance");
  const [categories, fuelTypes, { drivers }] =
    canReview && pending
      ? await Promise.all([
          api.get<ExpenseCategory[]>("/expense-categories"),
          api.get<FuelType[]>("/fuel-types"),
          fleetOptions(),
        ])
      : [[], [], { drivers: [] }];
  const categoryOptions = categories.map((c) => ({ value: c.id, label: c.name_ar }));
  return (
    <>
      <PageHeader
        title={`${day.vehicle.name} — ${formatDate(day.service_date)}`}
        description={`${DAY_STATUS_LABELS[day.day_status]} · ${
          day.drivers.map((d) => d.name).join("، ") || "بدون سائق"
        }`}
        breadcrumb={<Link href="/profit/days">مراجعة الأيام</Link>}
        actions={<DayLogBadge status={day.status} />}
      />
      {day.waiting_shifts.length ? (
        <Alert tone="warning" title="وردية بدون تقفيل" className="mb-6">
          لا يُعتمد اليوم قبل تقفيلها. انتظر السائق، أو{" "}
          {day.waiting_shifts.map((w) => (
            <Link
              key={w.shift_id}
              href={`/shifts/${w.shift_id}/closeout`}
              className="me-2 font-semibold underline underline-offset-2"
            >
              سجّل التقفيل نيابة عن {w.driver.name}
            </Link>
          ))}
        </Alert>
      ) : null}
      <div className="grid gap-6 lg:grid-cols-2">
        <Card>
          <CardHeader title="حساب اليوم" />
          <CardBody>
            <Waterfall
              lines={[
                { label: "الإيراد", value: day.gross_revenue },
                { label: "المصروفات المشتركة", value: day.shared_expenses, sign: "−" },
                { label: "باقي التشغيل", value: day.operating_remainder, sign: "=" },
                { label: "صيانة على المالك", value: day.owner_maintenance, note: "خارج الباقي" },
                { label: "على السائق", value: day.driver_charges, note: "خارج الباقي" },
              ]}
            />
            {day.target_amount ? (
              <p className="mt-3 text-xs text-ink-muted">
                هدف اليوم <Money value={day.target_amount} /> — للمعلومة فقط.
              </p>
            ) : null}
            {day.by_driver.length > 1 ? (
              <ul className="mt-3 space-y-1 border-t border-line pt-3 text-sm">
                {day.by_driver.map((d) => (
                  <li key={d.driver?.id ?? "none"} className="flex justify-between">
                    <span>باقي {d.driver?.name ?? "سجلات بلا سائق"}</span>
                    <Money value={d.operating_remainder} strong />
                  </li>
                ))}
              </ul>
            ) : null}
          </CardBody>
        </Card>
        <Card>
          <CardHeader title="المراجعة" />
          <CardBody className="space-y-4">
            <p className="text-sm text-ink-muted">
              أُرسل {formatDateTime(day.submitted_at)}
              {day.reviewed_at
                ? ` · راجعه ${day.reviewed_by?.full_name ?? "—"} ${formatDateTime(day.reviewed_at)}`
                : ""}
            </p>
            {day.review_note ? <p className="text-sm">الملاحظة: {day.review_note}</p> : null}
            {canReview && pending ? (
              <>
                <ActionForm
                  action={approveDayAction.bind(null, id)}
                  submitLabel="اعتماد اليوم كما هو"
                  variant="accent"
                  confirm="تُعتمد كل سجلات اليوم معًا ويُقفل اليوم على التعديل. متابعة؟"
                />
                {day.closeout_ids.length ? (
                  <ActionForm
                    action={returnDayAction.bind(null, id, "return")}
                    submitLabel="إعادة للسائق"
                    variant="secondary"
                    confirm="يُلغى تقفيل اليوم ويرسله السائق من جديد. متابعة؟"
                  >
                    <TextField name="reason" label="ملاحظة للسائق" required />
                  </ActionForm>
                ) : null}
              </>
            ) : null}
            {canReview && day.status === "APPROVED" ? (
              <ActionForm
                action={returnDayAction.bind(null, id, "reopen")}
                submitLabel="إعادة فتح اليوم"
                variant="secondary"
              >
                <TextField name="reason" label="سبب إعادة الفتح" required />
              </ActionForm>
            ) : null}
          </CardBody>
        </Card>
      </div>

      <Card className="mt-6">
        <CardHeader title="سجلات اليوم" />
        <Table>
          <THead>
            <tr>
              <TH>البند</TH>
              <TH>المبلغ</TH>
              <TH>على</TH>
              <TH>السائق</TH>
              <TH>الدافع</TH>
              <TH>الإيصال</TH>
              <TH>الحالة</TH>
            </tr>
          </THead>
          <tbody>
            {day.records.map((r) => (
              <TR key={`${r.record}-${r.record_id}`}>
                <TD>
                  <Link
                    href={`${RECORD_PAGE[r.record]}/${r.record_id}`}
                    className="font-semibold text-primary hover:underline"
                  >
                    {r.label}
                  </Link>
                  {r.spread ? (
                    <span className="block text-xs text-ink-muted">نصيب اليوم من فترة</span>
                  ) : null}
                  {r.notes ? <span className="block text-xs text-ink-muted">{r.notes}</span> : null}
                </TD>
                <TD>
                  <Money value={r.amount} />
                </TD>
                <TD>{r.scope ? SCOPE_LABELS[r.scope] : "—"}</TD>
                <TD>{r.driver?.name ?? "—"}</TD>
                <TD>
                  {/* The driver's own cost is not paid back to the driver. */}
                  {r.scope === "DRIVER_ONLY" && r.paid_by === "DRIVER"
                    ? "السائق من ماله"
                    : r.paid_by
                      ? PAID_BY_LABELS[r.paid_by]
                      : "—"}
                </TD>
                <TD>
                  {r.attachment_ids.length
                    ? r.attachment_ids.map((a, i) => (
                        <a
                          key={a}
                          href={`/files/${a}`}
                          target="_blank"
                          rel="noreferrer"
                          className="me-2 text-primary hover:underline"
                        >
                          صورة {i + 1}
                        </a>
                      ))
                    : "—"}
                </TD>
                <TD>
                  <RecordStatusBadge status={r.status} />
                </TD>
              </TR>
            ))}
          </tbody>
        </Table>
      </Card>

      {canReview && pending ? (
        <Card className="mt-6">
          <CardHeader
            title="تعديل واعتماد"
            description="يُحفظ من عدّل ومتى والقيمة القديمة والجديدة والسبب. السجل المعتمد من قبل يُلغى ويحل محله السجل المصحح"
          />
          <CardBody>
            <ActionForm
              action={editDayAction.bind(null, id)}
              submitLabel="حفظ التعديل"
              variant="accent"
              version={JSON.stringify(day.records)}
            >
              <div className="space-y-3">
                {editable.map((r, i) => (
                  <fieldset
                    key={r.record_id}
                    className="grid items-end gap-3 border-b border-line pb-3 sm:grid-cols-2 lg:grid-cols-5"
                  >
                    <legend className="sr-only">{r.label}</legend>
                    <input type="hidden" name="record" value={`${r.record}:${r.record_id}`} />
                    {r.record === "expense" && r.category_id ? (
                      <SelectField
                        name={`edits.${i}.category_id`}
                        label="البند"
                        options={withCurrent(categoryOptions, r.category_id, r.label)}
                        defaultValue={r.category_id}
                      />
                    ) : (
                      <p className="self-center text-sm font-medium">{r.label}</p>
                    )}
                    <TextField
                      name={`edits.${i}.amount`}
                      label="المبلغ"
                      inputMode="decimal"
                      defaultValue={r.amount}
                    />
                    {r.record === "expense" ? (
                      <SelectField
                        name={`edits.${i}.scope`}
                        label="على"
                        options={options(SCOPE_LABELS)}
                        defaultValue={r.scope}
                      />
                    ) : null}
                    {r.driver ? null : (
                      <SelectField
                        name={`edits.${i}.driver_id`}
                        label="السائق"
                        options={drivers}
                        placeholder="اختر السائق"
                      />
                    )}
                    {r.record === "revenue" ? null : (
                      <CheckboxField name={`edits.${i}.reject`} label="استبعاد هذا البند" />
                    )}
                  </fieldset>
                ))}
              </div>
              <h3 className="text-sm font-semibold">بنود ناقصة</h3>
              <NewLines
                fuels={fuelTypes.map((t) => ({ value: t.id, label: t.name_ar }))}
                categories={categoryOptions}
                scopes={options(SCOPE_LABELS)}
                cashBy={options(PAID_BY_LABELS)}
                drivers={drivers}
              />
              {["edits", "lines", "scope", "category_id", "driver_id"].map((name) => (
                <FieldError key={name} name={name} />
              ))}
              <div className="grid gap-4 sm:grid-cols-2">
                <SelectField
                  name="day_status"
                  label="حالة اليوم"
                  options={options(DAY_STATUS_LABELS)}
                  defaultValue={day.day_status}
                />
                <TextField name="reason" label="سبب التعديل" required />
              </div>
              <CheckboxField name="keep_open" label="حفظ فقط، دون اعتماد اليوم الآن" />
            </ActionForm>
          </CardBody>
        </Card>
      ) : null}
      {can(me, "audit:read") ? (
        <div className="mt-6">
          <AuditTrail entityType="vehicle_day_log" entityId={id} />
        </div>
      ) : null}
    </>
  );
}
