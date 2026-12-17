import type { Metadata } from "next";
import Link from "next/link";
import {
  createPartnerAction,
  togglePartnerAction,
  voidVersionAction,
} from "@/app/(app)/finance/partners/actions";
import { OwnershipVersionForm } from "@/components/finance/ownership-version-form";
import { ActionForm } from "@/components/forms/action-form";
import { TextField } from "@/components/forms/fields";
import { Notice } from "@/components/notice";
import { Badge } from "@/components/ui/badge";
import { Card, CardBody, CardHeader } from "@/components/ui/card";
import { EmptyState } from "@/components/ui/empty-state";
import { PageHeader } from "@/components/ui/page-header";
import { Table, TD, TH, THead, TR } from "@/components/ui/table";
import { api } from "@/lib/api";
import { can, requirePermission } from "@/lib/auth";
import { fleetOptions } from "@/lib/finance-refs";
import { formatDate, formatMoney } from "@/lib/format";
import {
  type OwnershipVersion,
  type Partner,
  poolTotal,
  rowsFromVersion,
  versionOn,
} from "@/lib/partners";

export const metadata: Metadata = { title: "نسب الملكية" };

function pct(value: string): string {
  return `${Number(value).toLocaleString("ar-EG-u-nu-latn", { maximumFractionDigits: 4 })}%`;
}

function VersionCard({ v, manage }: { v: OwnershipVersion; manage: boolean }) {
  const pool = v.stakes.filter((s) => s.vehicle === null);
  const direct = v.stakes.filter((s) => s.vehicle !== null);
  return (
    <Card className={v.voided_at ? "opacity-60" : undefined}>
      <CardHeader
        title={`تسري من ${formatDate(v.effective_from)}`}
        description={`نصيب السائق ${pct(v.driver_share_percent)} · رسوم الإدارة ${pct(v.management_fee_percent)}`}
        actions={v.voided_at ? <Badge tone="danger">ملغاة</Badge> : null}
      />
      <CardBody className="space-y-4 text-sm">
        {v.voided_at ? <p className="text-ink-muted">سبب الإلغاء: {v.void_reason}</p> : null}
        <div className="grid gap-4 md:grid-cols-3">
          <div>
            <p className="mb-1 font-semibold">المجموع ({pct(poolTotal(v.stakes))})</p>
            <ul className="space-y-0.5">
              {pool.map((s) => (
                <li key={s.partner.id} className="flex justify-between gap-2">
                  <span>{s.partner.name}</span>
                  <span className="ltr-nums">
                    {pct(s.percent)}
                    {s.contribution ? ` · ${formatMoney(s.contribution)}` : ""}
                  </span>
                </li>
              ))}
            </ul>
          </div>
          <div>
            <p className="mb-1 font-semibold">ملكية مباشرة</p>
            {direct.length === 0 ? (
              <p className="text-ink-muted">لا يوجد</p>
            ) : (
              <ul className="space-y-0.5">
                {direct.map((s) => (
                  <li
                    key={`${s.partner.id}-${s.vehicle?.id}`}
                    className="flex justify-between gap-2"
                  >
                    <span>
                      {s.partner.name} في {s.vehicle?.name}
                    </span>
                    <span className="ltr-nums">{pct(s.percent)}</span>
                  </li>
                ))}
              </ul>
            )}
          </div>
          <div>
            <p className="mb-1 font-semibold">رسوم الإدارة</p>
            <ul className="space-y-0.5">
              {v.fixed_fees.map((f) => (
                <li key={f.partner.id} className="flex justify-between gap-2">
                  <span>{f.partner.name}</span>
                  <span className="ltr-nums">{formatMoney(f.monthly_amount)} / شهر</span>
                </li>
              ))}
              <li className="flex justify-between gap-2">
                <span>الباقي</span>
                <span>{v.fee_remainder_partner?.name ?? "غير محدد"}</span>
              </li>
            </ul>
          </div>
        </div>
        {v.notes ? <p className="text-ink-muted">{v.notes}</p> : null}
        {manage && !v.voided_at ? (
          <details>
            <summary className="cursor-pointer text-sm text-danger">إلغاء هذه النسخة</summary>
            <ActionForm
              action={voidVersionAction.bind(null, v.id)}
              submitLabel="إلغاء النسخة"
              variant="danger"
              confirm="تُلغى النسخة وتبقى محفوظة في السجل. متابعة؟"
              className="mt-3 max-w-md"
            >
              <TextField name="reason" label="سبب الإلغاء" required />
            </ActionForm>
          </details>
        ) : null}
      </CardBody>
    </Card>
  );
}

export default async function OwnershipVersionsPage({
  searchParams,
}: PageProps<"/finance/partners/versions">) {
  const me = await requirePermission("partners:read");
  const { notice } = await searchParams;
  const manage = can(me, "partners:manage");
  const [partners, versions, fleet] = await Promise.all([
    api.get<Partner[]>("/partners"),
    api.get<OwnershipVersion[]>("/partners/ownership-versions"),
    manage ? fleetOptions() : Promise.resolve({ vehicles: [], drivers: [] }),
  ]);
  const active = partners.filter((p) => p.is_active);
  // The latest live version, the starting point of the next change.
  const current = versionOn(versions, "9999-12-31");
  return (
    <>
      <PageHeader
        title="الشركاء ونسب الملكية"
        description="كل تغيير في النسب يُحفظ كنسخة جديدة من تاريخ سريانها؛ النسخ القديمة تبقى للحساب التاريخي"
        actions={
          <Link href="/finance/partners" className="text-sm text-primary hover:underline">
            تقرير التوزيع
          </Link>
        }
      />
      <Notice code={notice} />
      <Card className="mb-6">
        <CardHeader title="الشركاء" />
        {partners.length === 0 ? (
          <EmptyState title="لا يوجد شركاء مسجلون" />
        ) : (
          <Table>
            <THead>
              <tr>
                <TH>الاسم</TH>
                <TH>ملاحظات</TH>
                <TH>الحالة</TH>
                {manage ? <TH>إجراء</TH> : null}
              </tr>
            </THead>
            <tbody>
              {partners.map((p) => (
                <TR key={p.id}>
                  <TD className="font-semibold">{p.name}</TD>
                  <TD>{p.notes ?? "—"}</TD>
                  <TD>{p.is_active ? <Badge tone="success">نشط</Badge> : <Badge>موقوف</Badge>}</TD>
                  {manage ? (
                    <TD>
                      <ActionForm
                        action={togglePartnerAction.bind(null, p.id, !p.is_active)}
                        submitLabel={p.is_active ? "إيقاف" : "تفعيل"}
                        variant="ghost"
                      />
                    </TD>
                  ) : null}
                </TR>
              ))}
            </tbody>
          </Table>
        )}
        {manage ? (
          <CardBody className="border-t border-line">
            <ActionForm action={createPartnerAction} submitLabel="إضافة شريك" variant="secondary">
              <div className="grid gap-4 sm:grid-cols-2">
                <TextField name="name" label="اسم الشريك" required />
                <TextField name="notes" label="ملاحظات" />
              </div>
            </ActionForm>
          </CardBody>
        ) : null}
      </Card>
      {manage && active.length > 0 ? (
        <Card className="mb-6">
          <CardHeader
            title="تسجيل نسب جديدة"
            description="مجموع نسب المجموع يجب أن يكون 100%. الملكية المباشرة تُخصم من المركبة أولًا ثم يدخل الباقي في المجموع."
          />
          <CardBody>
            <OwnershipVersionForm
              partners={active}
              vehicles={fleet.vehicles}
              rows={rowsFromVersion(active, current)}
              defaults={{
                driverShare: current?.driver_share_percent ?? "33.3333",
                managementFee: current?.management_fee_percent ?? "10",
                remainder: current?.fee_remainder_partner?.id ?? "",
              }}
            />
          </CardBody>
        </Card>
      ) : null}
      <h2 className="mb-3 text-lg font-bold">سجل النسخ</h2>
      {versions.length === 0 ? (
        <Card>
          <EmptyState title="لم تُسجل نسب ملكية بعد" />
        </Card>
      ) : (
        <div className="space-y-4">
          {versions.map((v) => (
            <VersionCard key={v.id} v={v} manage={manage} />
          ))}
        </div>
      )}
    </>
  );
}
