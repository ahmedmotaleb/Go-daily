import { Plus } from "lucide-react";
import type { Metadata } from "next";
import Link from "next/link";
import { redirect } from "next/navigation";
import { FilterBar, Stat } from "@/components/finance/filters";
import { Badge } from "@/components/ui/badge";
import { ButtonLink } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { EmptyState } from "@/components/ui/empty-state";
import { PageHeader } from "@/components/ui/page-header";
import { Pagination } from "@/components/ui/pagination";
import { Table, TD, TH, THead, TR } from "@/components/ui/table";
import { api } from "@/lib/api";
import { can, getCurrentUser } from "@/lib/auth";
import { options } from "@/lib/finance-labels";
import { fleetOptions } from "@/lib/finance-refs";
import { formatDate, formatMoney, formatNumber } from "@/lib/format";
import {
  inOut,
  MOVEMENT_KIND_LABELS,
  MOVEMENT_KINDS,
  MOVEMENT_NEW_PATH,
  MOVEMENT_STATUS_LABELS,
  MOVEMENT_STATUSES,
  MOVEMENT_WRITE_PERMISSION,
  type MovementPage,
  movementCounts,
  movementDetail,
  movementHref,
  totalFor,
} from "@/lib/movements";
import { spDate, spEnum, spPage, spUuid } from "@/lib/search";

export const metadata: Metadata = { title: "الحركة المالية" };

const READ = ["revenue:read", "fuel:read", "expenses:read", "cash:read"];
const ADD_LABELS = {
  revenue: "إيراد",
  fuel: "وقود",
  expense: "مصروف",
  cash_collection: "تحصيل نقدية",
} as const;

export default async function MovementsPage({ searchParams }: PageProps<"/finance/movements">) {
  const me = await getCurrentUser();
  if (!READ.some((p) => can(me, p))) redirect("/forbidden");
  const sp = await searchParams;
  const filters = {
    kind: spEnum(sp, "kind", MOVEMENT_KINDS),
    vehicle_id: spUuid(sp, "vehicle_id"),
    driver_id: spUuid(sp, "driver_id"),
    status: spEnum(sp, "status", MOVEMENT_STATUSES),
    date_from: spDate(sp, "date_from"),
    date_to: spDate(sp, "date_to"),
  };
  const page = spPage(sp);
  const [data, fleet] = await Promise.all([
    api.get<MovementPage>("/finance/movements", { ...filters, page, page_size: 50 }),
    fleetOptions(),
  ]);

  const kindOptions = Object.fromEntries(data.kinds.map((k) => [k, MOVEMENT_KIND_LABELS[k]]));
  const pending = data.totals.reduce((n, t) => n + t.pending_count, 0);
  const cash = totalFor(data, "cash_collection");
  const addable = MOVEMENT_KINDS.filter((k) => can(me, MOVEMENT_WRITE_PERMISSION[k]));

  return (
    <>
      <PageHeader
        title="الحركة المالية"
        description="الإيرادات والوقود والمصروفات وتحصيل نقدية السائقين في جدول واحد. الإجماليات تحسب المعتمد فقط."
        actions={
          addable.length ? (
            <div className="flex flex-wrap gap-2">
              {addable.map((k) => (
                <ButtonLink
                  key={k}
                  href={MOVEMENT_NEW_PATH[k]}
                  variant={k === "revenue" ? "accent" : "secondary"}
                >
                  <Plus className="size-4" aria-hidden="true" />
                  {ADD_LABELS[k]}
                </ButtonLink>
              ))}
            </div>
          ) : null
        }
      />
      <div className="mb-4 grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
        {data.money_in !== null ? (
          <Stat label="داخل (إيراد معتمد)" value={formatMoney(data.money_in)} tone="success" />
        ) : null}
        <Stat label="خارج (وقود + مصروفات)" value={formatMoney(data.money_out)} tone="danger" />
        {data.balance !== null ? (
          <Stat
            label="الرصيد"
            value={formatMoney(data.balance)}
            tone={Number(data.balance) < 0 ? "danger" : undefined}
            hint="الإيراد ناقص الوقود والمصروفات، قبل نصيب السائق"
          />
        ) : null}
        <Stat label="منها صيانة" value={formatMoney(data.maintenance)} hint="ضمن الخارج" />
        {cash ? (
          <Stat
            label="نقدية مُسلّمة من السائقين"
            value={formatMoney(cash.amount)}
            hint="عهدة عائدة، لا تُضاف للإيراد"
          />
        ) : null}
      </div>
      {pending ? (
        <p className="mb-3 text-sm text-warning">
          {formatNumber(pending)} حركة بانتظار المراجعة ولا تدخل في الإجماليات بعد
        </p>
      ) : null}
      <Card>
        <FilterBar
          basePath="/finance/movements"
          values={filters}
          fields={[
            { type: "select", name: "kind", label: "النوع", options: options(kindOptions) },
            { type: "select", name: "vehicle_id", label: "المركبة", options: fleet.vehicles },
            { type: "select", name: "driver_id", label: "السائق", options: fleet.drivers },
            {
              type: "select",
              name: "status",
              label: "الحالة",
              options: options(MOVEMENT_STATUS_LABELS),
            },
            { type: "date", name: "date_from", label: "من" },
            { type: "date", name: "date_to", label: "إلى" },
          ]}
        />
        {data.items.length === 0 ? (
          <EmptyState title="لا توجد حركات مطابقة" />
        ) : (
          <Table>
            <THead>
              <tr>
                <TH>التاريخ</TH>
                <TH>النوع</TH>
                <TH>البيان</TH>
                <TH>السيارة / السائق</TH>
                <TH>داخل</TH>
                <TH>خارج</TH>
                <TH>الحالة</TH>
                <TH>سجّله</TH>
              </tr>
            </THead>
            <tbody>
              {data.items.map((r) => {
                const money = inOut(r);
                const muted = movementCounts(r.status) ? "" : " text-ink-muted line-through";
                return (
                  <TR key={`${r.kind}-${r.id}`}>
                    <TD>
                      <Link
                        href={movementHref(r)}
                        className="font-semibold text-primary hover:underline"
                      >
                        {formatDate(r.day)}
                      </Link>
                    </TD>
                    <TD>{MOVEMENT_KIND_LABELS[r.kind]}</TD>
                    <TD>
                      {movementDetail(r)}
                      {r.quantity ? (
                        <span className="ltr-nums block text-xs text-ink-muted">
                          {formatNumber(r.quantity)}
                        </span>
                      ) : null}
                    </TD>
                    <TD>
                      <span className="ltr-nums">{r.vehicle_plate ?? "—"}</span>
                      {r.driver_name ? (
                        <span className="block text-xs text-ink-muted">{r.driver_name}</span>
                      ) : null}
                    </TD>
                    <TD className={`ltr-nums font-medium text-success${money.in ? muted : ""}`}>
                      {money.in ? formatMoney(money.in) : ""}
                    </TD>
                    <TD className={`ltr-nums font-medium text-danger${money.out ? muted : ""}`}>
                      {money.out ? formatMoney(money.out) : ""}
                    </TD>
                    <TD>
                      <Badge
                        tone={
                          movementCounts(r.status)
                            ? "success"
                            : r.status === "SUBMITTED"
                              ? "warning"
                              : "neutral"
                        }
                      >
                        {MOVEMENT_STATUS_LABELS[r.status]}
                      </Badge>
                    </TD>
                    <TD className="text-xs text-ink-muted">{r.created_by_name ?? "—"}</TD>
                  </TR>
                );
              })}
            </tbody>
          </Table>
        )}
        <Pagination
          page={data.page}
          pageSize={data.page_size}
          total={data.total}
          basePath="/finance/movements"
          params={filters}
        />
      </Card>
    </>
  );
}
