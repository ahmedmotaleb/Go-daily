import type { Metadata } from "next";
import Link from "next/link";
import { FilterBar, Stat } from "@/components/finance/filters";
import { Alert } from "@/components/ui/alert";
import { Card, CardBody, CardHeader } from "@/components/ui/card";
import { EmptyState } from "@/components/ui/empty-state";
import { PageHeader } from "@/components/ui/page-header";
import { Table, TD, TH, THead, TR } from "@/components/ui/table";
import { api } from "@/lib/api";
import { requirePermission } from "@/lib/auth";
import { formatDate, formatMoney } from "@/lib/format";
import type { Distribution, DistributionPeriod } from "@/lib/partners";
import { cairoToday, firstOfMonth, spDate } from "@/lib/search";

export const metadata: Metadata = { title: "توزيع الأرباح" };

function Money({ value, strong }: { value: string | null | undefined; strong?: boolean }) {
  const negative = value != null && Number(value) < 0;
  return (
    <span className={`ltr-nums ${strong ? "font-bold" : ""} ${negative ? "text-danger" : ""}`}>
      {formatMoney(value ?? "0")}
    </span>
  );
}

function Period({ p }: { p: DistributionPeriod }) {
  return (
    <Card>
      <CardHeader
        title={`${formatDate(p.start)} — ${formatDate(p.end)}`}
        description={
          p.version_effective_from
            ? `نسب سارية من ${formatDate(p.version_effective_from)} · نصيب السائق ${Number(p.driver_share_percent)}% · رسوم الإدارة ${Number(p.management_fee_percent)}%`
            : "لا توجد نسب ملكية سارية"
        }
        actions={<Money value={p.distributable} strong />}
      />
      <CardBody className="space-y-4">
        {p.warnings.length ? (
          <Alert tone="warning">
            <ul className="list-inside list-disc space-y-0.5 text-sm">
              {p.warnings.map((w) => (
                <li key={w}>{w}</li>
              ))}
            </ul>
          </Alert>
        ) : null}
        <Table>
          <THead>
            <tr>
              <TH>المركبة</TH>
              <TH>الإيراد</TH>
              <TH>الوقود</TH>
              <TH>مصروفات أخرى</TH>
              <TH>الصافي بعد المصروفات</TH>
              <TH>نصيب السائق</TH>
              <TH>الصيانة</TH>
              <TH>صافي الدخل</TH>
              <TH>ملكية مباشرة</TH>
              <TH>إلى المجموع</TH>
            </tr>
          </THead>
          <tbody>
            {p.vehicles.map((v) => (
              <TR key={v.vehicle.id}>
                <TD className="font-semibold">{v.vehicle.name}</TD>
                <TD>
                  <Money value={v.revenue} />
                </TD>
                <TD>
                  <Money value={v.fuel} />
                </TD>
                <TD>
                  <Money value={v.other_expenses} />
                </TD>
                <TD>
                  <Money value={v.net_after_expenses} />
                </TD>
                <TD>
                  <Money value={v.driver_share} />
                </TD>
                <TD>
                  <Money value={v.maintenance} />
                </TD>
                <TD>
                  <Money value={v.net_income} strong />
                </TD>
                <TD>
                  {v.direct.length === 0
                    ? "—"
                    : v.direct.map((d) => (
                        <span key={d.partner.id} className="block">
                          {d.partner.name}: <Money value={d.amount} />
                        </span>
                      ))}
                </TD>
                <TD>
                  <Money value={v.to_pool} />
                </TD>
              </TR>
            ))}
          </tbody>
        </Table>
        <div className="grid gap-4 md:grid-cols-2">
          <dl className="space-y-1 text-sm">
            <div className="flex justify-between">
              <dt>المجموع</dt>
              <dd>
                <Money value={p.pool} />
              </dd>
            </div>
            <div className="flex justify-between">
              <dt>رسوم الإدارة</dt>
              <dd>
                <Money value={p.management_fee} />
              </dd>
            </div>
            {p.fixed_fees.map((f) => (
              <div key={f.partner.id} className="flex justify-between ps-4 text-ink-muted">
                <dt>{f.partner.name} (مبلغ ثابت)</dt>
                <dd>
                  <Money value={f.amount} />
                </dd>
              </div>
            ))}
            {p.fee_remainder ? (
              <div className="flex justify-between ps-4 text-ink-muted">
                <dt>{p.fee_remainder.partner.name} (باقي الرسوم)</dt>
                <dd>
                  <Money value={p.fee_remainder.amount} />
                </dd>
              </div>
            ) : null}
            <div className="flex justify-between border-t border-line pt-1 font-semibold">
              <dt>القابل للتوزيع</dt>
              <dd>
                <Money value={p.distributable} strong />
              </dd>
            </div>
          </dl>
          <dl className="space-y-1 text-sm">
            {p.partners.map((s) => (
              <div key={s.partner.id} className="flex justify-between">
                <dt>
                  {s.partner.name}
                  {s.percent ? (
                    <span className="ltr-nums text-ink-muted"> ({Number(s.percent)}%)</span>
                  ) : null}
                </dt>
                <dd>
                  <Money value={s.amount} />
                </dd>
              </div>
            ))}
          </dl>
        </div>
      </CardBody>
    </Card>
  );
}

export default async function DistributionPage({ searchParams }: PageProps<"/finance/partners">) {
  await requirePermission("partners:read");
  const sp = await searchParams;
  const filters = {
    date_from: spDate(sp, "date_from") ?? firstOfMonth(),
    date_to: spDate(sp, "date_to") ?? cairoToday(),
  };
  const data = await api.get<Distribution>("/partners/distribution", filters);
  const t = data.totals;
  return (
    <>
      <PageHeader
        title="الشركاء وتوزيع الأرباح"
        description="مثل الشيت: الإيراد − الوقود والمصروفات = الصافي، ثم نصيب السائق، ثم الصيانة = صافي الدخل. الملكية المباشرة أولًا، ثم رسوم الإدارة، ثم التوزيع بنسب المجموع. من السجلات المعتمدة فقط."
        actions={
          <Link href="/finance/partners/versions" className="text-sm text-primary hover:underline">
            الشركاء ونسب الملكية
          </Link>
        }
      />
      <Card className="mb-4">
        <FilterBar
          basePath="/finance/partners"
          values={filters}
          fields={[
            { type: "date", name: "date_from", label: "من" },
            { type: "date", name: "date_to", label: "إلى" },
          ]}
        />
      </Card>
      <div className="mb-6 grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
        <Stat label="الإيراد" value={formatMoney(t.revenue ?? "0")} />
        <Stat label="الصافي بعد المصروفات" value={formatMoney(t.net_after_expenses ?? "0")} />
        <Stat label="نصيب السائقين" value={formatMoney(t.driver_share ?? "0")} />
        <Stat label="رسوم الإدارة" value={formatMoney(t.management_fee ?? "0")} />
        <Stat
          label="القابل للتوزيع"
          value={formatMoney(t.distributable ?? "0")}
          tone={Number(t.distributable ?? 0) < 0 ? "danger" : "success"}
        />
      </div>
      <Card className="mb-6">
        <CardHeader title="المستحق لكل شريك في الفترة" />
        {data.partners.length === 0 ? (
          <EmptyState title="لا توجد مبالغ موزعة في الفترة" />
        ) : (
          <Table>
            <THead>
              <tr>
                <TH>الشريك</TH>
                <TH>أرباح المجموع</TH>
                <TH>ملكية مباشرة</TH>
                <TH>رسوم الإدارة</TH>
                <TH>الإجمالي</TH>
              </tr>
            </THead>
            <tbody>
              {data.partners.map((p) => (
                <TR key={p.partner.id}>
                  <TD className="font-semibold">{p.partner.name}</TD>
                  <TD>
                    <Money value={p.dividends} />
                  </TD>
                  <TD>
                    <Money value={p.direct} />
                  </TD>
                  <TD>
                    <Money value={p.management_fee} />
                  </TD>
                  <TD>
                    <Money value={p.total} strong />
                  </TD>
                </TR>
              ))}
            </tbody>
          </Table>
        )}
      </Card>
      <div className="space-y-4">
        {data.periods.map((p) => (
          <Period key={p.start} p={p} />
        ))}
      </div>
    </>
  );
}
