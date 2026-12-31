import type { Metadata } from "next";
import Link from "next/link";
import { allocateAction, closeMonthAction, voidCloseAction } from "@/app/(app)/profit/actions";
import { Stat } from "@/components/finance/filters";
import { ActionForm } from "@/components/forms/action-form";
import { TextField } from "@/components/forms/fields";
import { Issues, Money, Waterfall } from "@/components/profit/parts";
import { Badge } from "@/components/ui/badge";
import { ButtonLink } from "@/components/ui/button";
import { Card, CardBody, CardHeader } from "@/components/ui/card";
import { EmptyState } from "@/components/ui/empty-state";
import { PageHeader } from "@/components/ui/page-header";
import { Table, TD, TH, THead, TR } from "@/components/ui/table";
import { api } from "@/lib/api";
import { can, requirePermission } from "@/lib/auth";
import { formatMoney } from "@/lib/format";
import { isZero, monthStart, parseMonth, shiftMonth } from "@/lib/profit";
import type { Distribution, Month, ReinvestmentSummary } from "@/lib/profit-types";
import { cairoToday, spString } from "@/lib/search";

export const metadata: Metadata = { title: "توزيع أرباح المساهمين" };

export default async function MonthsPage({ searchParams }: PageProps<"/profit/months">) {
  const me = await requirePermission("ownership:read");
  const sp = await searchParams;
  const current = monthStart(cairoToday());
  // The month that has just ended is the one to distribute.
  const month = parseMonth(spString(sp, "month")) ?? shiftMonth(current, -1);
  const [months, invested] = await Promise.all([
    api.get<Month[]>("/profit/months", { month }),
    api.get<ReinvestmentSummary>("/profit/reinvestment", { month }),
  ]);
  const canDistribute = can(me, "profit:distribute");
  return (
    <>
      <PageHeader
        title="توزيع أرباح المساهمين"
        description={`شهر ${month.slice(0, 7)} — يُحسب من الأيام المعتمدة في الشهر نفسه، مستقلًا عن تسويات السائقين الأسبوعية`}
        actions={
          <>
            <ButtonLink href={`/profit/months?month=${shiftMonth(month, -1)}`}>
              الشهر السابق
            </ButtonLink>
            {month < current ? (
              <ButtonLink href={`/profit/months?month=${shiftMonth(month, 1)}`}>
                الشهر التالي
              </ButtonLink>
            ) : null}
          </>
        }
      />
      <div className="mb-6 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <Stat
          label="المعاد استثماره هذا الشهر"
          value={formatMoney(invested.month_reinvested)}
          hint="من الشهور المقفلة فقط"
        />
        <Stat label="إجمالي ما تم صرفه" value={formatMoney(invested.total_paid_out)} />
        <Stat
          label="إجمالي الرقم المستثمر"
          value={formatMoney(invested.total_reinvested)}
          tone="success"
        />
        <Stat
          label="لم يُحدد مصيره هذا الشهر"
          value={formatMoney(invested.month_unallocated)}
          tone={isZero(invested.month_unallocated) ? undefined : "warning"}
        />
      </div>
      {months.length === 0 ? (
        <EmptyState title="لا توجد مركبات بشروط توزيع أرباح في هذا الشهر" />
      ) : (
        <div className="space-y-6">
          {months.map((m) => (
            <MonthCard key={m.pool_id ?? m.vehicle_id} month={m} canDistribute={canDistribute} />
          ))}
        </div>
      )}
      {invested.shareholders.length ? (
        <Card className="mt-6">
          <CardHeader
            title="المساهمون"
            actions={
              <Link
                href="/reports/shareholder_statement"
                className="text-sm text-primary hover:underline"
              >
                كشف حساب المساهم
              </Link>
            }
          />
          <Table>
            <THead>
              <tr>
                <TH>المساهم</TH>
                <TH>نصيب الشهر</TH>
                <TH>صُرف هذا الشهر</TH>
                <TH>استُثمر هذا الشهر</TH>
                <TH>إجمالي المصروف</TH>
                <TH>إجمالي الرقم المستثمر</TH>
              </tr>
            </THead>
            <tbody>
              {invested.shareholders.map((s) => (
                <TR key={s.shareholder.id}>
                  <TD className="font-semibold">{s.shareholder.name}</TD>
                  <TD>
                    <Money value={s.month_distributable} />
                  </TD>
                  <TD>
                    <Money value={s.month_paid_out} />
                  </TD>
                  <TD>
                    <Money value={s.month_reinvested} />
                  </TD>
                  <TD>
                    <Money value={s.total_paid_out} />
                  </TD>
                  <TD>
                    <Money value={s.total_reinvested} strong />
                  </TD>
                </TR>
              ))}
            </tbody>
          </Table>
        </Card>
      ) : null}
    </>
  );
}

function MonthCard({ month: m, canDistribute }: { month: Month; canDistribute: boolean }) {
  const closed = m.close_id !== null;
  const unit = m.pool_id ? { pool_id: m.pool_id } : { vehicle_id: m.vehicle_id ?? undefined };
  return (
    <Card>
      <CardHeader
        title={m.unit_name}
        description={m.pool_id ? "مجموعة مركبات (دمج)" : "مركبة مستقلة"}
        actions={
          <Badge tone={closed ? "success" : m.can_close ? "info" : "warning"}>
            {closed ? "مقفل" : m.can_close ? "جاهز للإقفال" : "معاينة"}
          </Badge>
        }
      />
      <CardBody className="grid gap-6 lg:grid-cols-2">
        <Waterfall
          lines={[
            { label: "الإيراد", value: m.gross_revenue },
            { label: "المصروفات المشتركة", value: m.shared_expenses, sign: "−" },
            { label: "باقي التشغيل", value: m.operating_remainder, sign: "=" },
            { label: "نصيب السائقين", value: m.driver_share, sign: "−" },
            { label: "نصيب الشركة", value: m.company_gross_share, sign: "=" },
            { label: "صيانة على المالك", value: m.owner_maintenance, sign: "−" },
            { label: "صافي ربح الشهر", value: m.net_profit, sign: "=" },
            { label: "خسارة مرحلة من قبل", value: m.loss_brought_forward, sign: "−" },
            {
              label: "أتعاب الإدارة",
              value: m.management_fee,
              sign: "−",
              note: `${m.management_fee_percent}%`,
            },
            { label: "القابل للتوزيع", value: m.distributable_profit, sign: "=" },
            ...(isZero(m.loss_carried_forward)
              ? []
              : [{ label: "خسارة تُرحّل للشهر التالي", value: m.loss_carried_forward }]),
          ]}
        />
        <div className="space-y-4">
          <Issues issues={m.issues} />
          {canDistribute && m.can_close ? (
            <ActionForm
              action={closeMonthAction.bind(null, unit, m.month)}
              submitLabel="إقفال الشهر"
              variant="accent"
              confirm="تُثبت أرقام الشهر ونسب الملاك وتُقفل سجلاته. متابعة؟"
            />
          ) : null}
          {m.distributions.map((d) => (
            <Share key={d.shareholder.id} line={d} canDistribute={canDistribute} />
          ))}
          {canDistribute && m.close_id ? (
            <details>
              <summary className="cursor-pointer text-sm font-medium text-danger">
                إلغاء إقفال الشهر
              </summary>
              <ActionForm
                action={voidCloseAction.bind(null, "months", m.close_id)}
                submitLabel="إلغاء الإقفال"
                variant="danger"
                className="mt-3"
              >
                <TextField name="reason" label="السبب" required />
              </ActionForm>
            </details>
          ) : null}
        </div>
      </CardBody>
    </Card>
  );
}

function Share({ line: d, canDistribute }: { line: Distribution; canDistribute: boolean }) {
  const amount = d.distributable_amount;
  return (
    <div className="rounded-[var(--radius-control)] border border-line p-3">
      <p className="flex justify-between text-sm font-semibold">
        <span>
          {d.shareholder.name} <span className="ltr-nums text-ink-muted">{d.percentage}%</span>
        </span>
        <Money value={amount} />
      </p>
      {d.allocated_at ? (
        <p className="mt-1 text-sm text-ink-muted">
          تم صرفه <Money value={d.paid_out_amount ?? "0"} /> · إعادة استثمار{" "}
          <Money value={d.reinvested_amount ?? "0"} />
          {d.note ? ` · ${d.note}` : ""}
        </p>
      ) : null}
      {d.id && canDistribute && !isZero(amount) ? (
        <div className="mt-3 space-y-3">
          <div className="flex flex-wrap gap-2">
            {d.allocated_at ? (
              <ActionForm
                action={allocateAction.bind(null, d.id, "undo", amount)}
                submitLabel="إلغاء التسجيل"
                variant="ghost"
              />
            ) : (
              <>
                <ActionForm
                  action={allocateAction.bind(null, d.id, "payout", amount)}
                  submitLabel="صرف الكل"
                  variant="secondary"
                />
                <ActionForm
                  action={allocateAction.bind(null, d.id, "reinvest", amount)}
                  submitLabel="استثمار الكل"
                  variant="secondary"
                />
              </>
            )}
          </div>
          <details>
            <summary className="cursor-pointer text-sm text-primary">
              صرف جزء واستثمار الباقي
            </summary>
            <ActionForm
              action={allocateAction.bind(null, d.id, "split", amount)}
              submitLabel="حفظ التقسيم"
              className="mt-2"
            >
              <TextField
                name="paid_out_amount"
                label="المبلغ المصروف"
                inputMode="decimal"
                hint="الباقي يُسجل إعادة استثمار"
                defaultValue={d.paid_out_amount}
                required
              />
              <TextField name="note" label="ملاحظة (اختياري)" defaultValue={d.note} />
            </ActionForm>
          </details>
        </div>
      ) : null}
    </div>
  );
}
