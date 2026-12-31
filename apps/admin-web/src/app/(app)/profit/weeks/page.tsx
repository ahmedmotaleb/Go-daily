import type { Metadata } from "next";
import Link from "next/link";
import { closeWeekAction, payWeekAction, voidCloseAction } from "@/app/(app)/profit/actions";
import { ActionForm } from "@/components/forms/action-form";
import { SelectField, TextField } from "@/components/forms/fields";
import { Issues, Money, Waterfall } from "@/components/profit/parts";
import { Badge } from "@/components/ui/badge";
import { ButtonLink } from "@/components/ui/button";
import { Card, CardBody, CardHeader } from "@/components/ui/card";
import { EmptyState } from "@/components/ui/empty-state";
import { PageHeader } from "@/components/ui/page-header";
import { Table, TD, TH, THead, TR } from "@/components/ui/table";
import { api } from "@/lib/api";
import { can, requirePermission } from "@/lib/auth";
import { options, PAYMENT_METHOD_LABELS } from "@/lib/finance-labels";
import { formatDate } from "@/lib/format";
import { DAY_STATUS_LABELS, isNegative, isZero, shiftDay, weekStart } from "@/lib/profit";
import type { Week } from "@/lib/profit-types";
import { cairoToday, spDate } from "@/lib/search";

export const metadata: Metadata = { title: "التسوية الأسبوعية للسائقين" };

export default async function WeeksPage({ searchParams }: PageProps<"/profit/weeks">) {
  const me = await requirePermission("settlements:read");
  const sp = await searchParams;
  const current = weekStart(cairoToday());
  // The week that has just ended is the one to settle.
  const start = weekStart(spDate(sp, "week") ?? shiftDay(current, -7));
  const weeks = await api.get<Week[]>("/profit/weeks", { period_start: start });
  const canClose = can(me, "settlements:finalize");
  return (
    <>
      <PageHeader
        title="التسوية الأسبوعية للسائقين"
        description={`السبت ${formatDate(start)} — الجمعة ${formatDate(shiftDay(start, 6))}. نصيب السائق من باقي ورديته، ناقص ما عليه من مخالفات وحوادث دفعتها الشركة`}
        actions={
          <>
            <ButtonLink href={`/profit/weeks?week=${shiftDay(start, -7)}`}>
              الأسبوع السابق
            </ButtonLink>
            {start < current ? (
              <ButtonLink href={`/profit/weeks?week=${shiftDay(start, 7)}`}>
                الأسبوع التالي
              </ButtonLink>
            ) : null}
          </>
        }
      />
      {weeks.length === 0 ? (
        <EmptyState title="لا يوجد عمل على مركبات توزيع الأرباح في هذا الأسبوع" />
      ) : (
        <div className="space-y-6">
          {weeks.map((w) => (
            <WeekCard key={w.driver.id} week={w} canClose={canClose} />
          ))}
        </div>
      )}
      <p className="mt-6 text-sm">
        <Link href="/reports/driver_profit_settlement" className="text-primary hover:underline">
          كشف تسوية السائق لأي فترة، للطباعة أو Excel
        </Link>
      </p>
    </>
  );
}

function WeekCard({ week: w, canClose }: { week: Week; canClose: boolean }) {
  const closed = w.close_id !== null;
  return (
    <Card>
      <CardHeader
        title={w.driver.name}
        actions={
          <Badge tone={closed ? "success" : w.can_close ? "info" : "warning"}>
            {closed ? "مقفل" : w.can_close ? "جاهز للإقفال" : "غير مكتمل"}
          </Badge>
        }
      />
      <CardBody className="grid gap-6 lg:grid-cols-2">
        <div>
          <Waterfall
            lines={[
              { label: "الإيراد", value: w.gross_revenue },
              { label: "المصروفات المشتركة", value: w.shared_expenses, sign: "−" },
              { label: "باقي التشغيل", value: w.operating_remainder, sign: "=" },
              { label: "نصيب السائق", value: w.driver_share },
              { label: "مخالفات وحوادث دفعتها الشركة", value: w.driver_charges, sign: "−" },
              { label: "صافي السائق", value: w.net_amount, sign: "=" },
              { label: "نصيب الشركة", value: w.company_share },
            ]}
          />
          {!isZero(w.self_paid_charges) ? (
            <p className="mt-2 text-xs text-ink-muted">
              دفع السائق من ماله مخالفات أو حوادث <Money value={w.self_paid_charges} />، فلا تُخصم
              مرة ثانية.
            </p>
          ) : null}
          {isNegative(w.net_amount) ? (
            <p className="mt-2 text-xs text-ink-muted">
              الصافي السالب مديونية على السائق تُخصم من الأسابيع التالية.
            </p>
          ) : null}
        </div>
        <div className="space-y-4">
          <p className="text-sm">
            رصيد السائق الكلي الآن: <Money value={w.ledger_balance} strong />
            <span className="block text-xs text-ink-muted">
              بعد العهدة والسلف وكل الأسابيع المقفلة
            </span>
          </p>
          <Issues issues={w.issues} />
          {canClose && w.can_close ? (
            <ActionForm
              action={closeWeekAction.bind(null, w.driver.id, w.period_start)}
              submitLabel="إقفال الأسبوع"
              variant="accent"
              confirm="يُرحّل الصافي إلى حساب السائق وتُقفل أيام الأسبوع. متابعة؟"
            />
          ) : null}
          {w.close_id ? (
            <>
              <p className="text-sm">
                المصروف من هذا الأسبوع: <Money value={w.paid_amount} strong />
                {w.paid_on ? ` · آخر دفعة ${formatDate(w.paid_on)}` : ""}
              </p>
              {canClose && !isNegative(w.net_amount) ? (
                <details>
                  <summary className="cursor-pointer text-sm font-medium text-primary">
                    تسجيل دفعة للسائق
                  </summary>
                  <ActionForm
                    action={payWeekAction.bind(null, w.close_id)}
                    submitLabel="تسجيل الدفع"
                    className="mt-3"
                    version={w.paid_amount}
                  >
                    <div className="grid gap-3 sm:grid-cols-2">
                      <TextField name="amount" label="المبلغ" inputMode="decimal" required />
                      <TextField
                        name="paid_on"
                        label="تاريخ الدفع"
                        type="date"
                        defaultValue={cairoToday()}
                        required
                      />
                      <SelectField
                        name="method"
                        label="الطريقة"
                        options={options(PAYMENT_METHOD_LABELS, ["PLATFORM"])}
                        defaultValue="CASH"
                      />
                      <TextField name="reference" label="مرجع (اختياري)" />
                    </div>
                  </ActionForm>
                </details>
              ) : null}
              {canClose ? (
                <details>
                  <summary className="cursor-pointer text-sm font-medium text-danger">
                    إلغاء الإقفال
                  </summary>
                  <ActionForm
                    action={voidCloseAction.bind(null, "weeks", w.close_id)}
                    submitLabel="إلغاء إقفال الأسبوع"
                    variant="danger"
                    className="mt-3"
                    confirm="تُلغى قيود الأسبوع من حساب السائق وتبقى الدفعات المسجلة. متابعة؟"
                  >
                    <TextField name="reason" label="السبب" required />
                  </ActionForm>
                </details>
              ) : null}
            </>
          ) : null}
        </div>
      </CardBody>
      {w.days.length ? (
        <details className="border-t border-line">
          <summary className="cursor-pointer px-5 py-3 text-sm font-medium">تفصيل الأيام</summary>
          <Table>
            <THead>
              <tr>
                <TH>اليوم</TH>
                <TH>المركبة</TH>
                <TH>الإيراد</TH>
                <TH>المشترك</TH>
                <TH>الباقي</TH>
                <TH>على السائق</TH>
              </tr>
            </THead>
            <tbody>
              {w.days.map((d) => (
                <TR key={`${d.day}-${d.vehicle}`}>
                  <TD>
                    {formatDate(d.day)}
                    {d.day_status === "DAY_OFF" ? ` · ${DAY_STATUS_LABELS.DAY_OFF}` : ""}
                  </TD>
                  <TD className="ltr-nums">{d.vehicle}</TD>
                  <TD>
                    <Money value={d.gross_revenue} />
                  </TD>
                  <TD>
                    <Money value={d.shared_expenses} />
                  </TD>
                  <TD>
                    <Money value={d.operating_remainder} strong />
                  </TD>
                  <TD>
                    <Money value={d.driver_charges} />
                  </TD>
                </TR>
              ))}
            </tbody>
          </Table>
        </details>
      ) : null}
    </Card>
  );
}
