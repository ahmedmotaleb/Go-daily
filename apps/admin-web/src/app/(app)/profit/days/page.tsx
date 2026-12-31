import type { Metadata } from "next";
import Link from "next/link";
import { openDayAction } from "@/app/(app)/profit/actions";
import { FilterBar } from "@/components/finance/filters";
import { ActionForm } from "@/components/forms/action-form";
import { SelectField, TextField } from "@/components/forms/fields";
import { DayLogBadge, Money } from "@/components/profit/parts";
import { Card, CardBody, CardHeader } from "@/components/ui/card";
import { EmptyState } from "@/components/ui/empty-state";
import { PageHeader } from "@/components/ui/page-header";
import { Pagination } from "@/components/ui/pagination";
import { Table, TD, TH, THead, TR } from "@/components/ui/table";
import { api } from "@/lib/api";
import { can, requirePermission } from "@/lib/auth";
import { options } from "@/lib/finance-labels";
import { fleetOptions } from "@/lib/finance-refs";
import { formatDate } from "@/lib/format";
import { DAY_LOG_STATUS_LABELS, DAY_STATUS_LABELS } from "@/lib/profit";
import type { DayLog } from "@/lib/profit-types";
import { spDate, spEnum, spPage, spUuid } from "@/lib/search";
import type { Page } from "@/lib/types";

export const metadata: Metadata = { title: "مراجعة الأيام" };

const STATUSES = ["PENDING_REVIEW", "APPROVED", "REJECTED"] as const;

export default async function DayLogsPage({ searchParams }: PageProps<"/profit/days">) {
  const me = await requirePermission("revenue:read");
  const sp = await searchParams;
  const filters = {
    status: spEnum(sp, "status", STATUSES),
    vehicle_id: spUuid(sp, "vehicle_id"),
    driver_id: spUuid(sp, "driver_id"),
    date_from: spDate(sp, "date_from"),
    date_to: spDate(sp, "date_to"),
  };
  const [data, fleet] = await Promise.all([
    api.get<Page<DayLog>>("/profit/day-logs", { ...filters, page: spPage(sp), page_size: 25 }),
    fleetOptions(),
  ]);
  return (
    <>
      <PageHeader
        title="مراجعة الأيام"
        description="كل مركبة ويوم مرة واحدة، بكل وردياته. لا يدخل اليوم في أي تسوية قبل اعتماده"
      />
      <Card>
        <FilterBar
          basePath="/profit/days"
          values={filters}
          fields={[
            {
              type: "select",
              name: "status",
              label: "الحالة",
              options: options(DAY_LOG_STATUS_LABELS),
            },
            { type: "select", name: "vehicle_id", label: "المركبة", options: fleet.vehicles },
            { type: "select", name: "driver_id", label: "السائق", options: fleet.drivers },
            { type: "date", name: "date_from", label: "من" },
            { type: "date", name: "date_to", label: "إلى" },
          ]}
        />
        {data.items.length === 0 ? (
          <EmptyState title="لا توجد أيام مطابقة" />
        ) : (
          <Table>
            <THead>
              <tr>
                <TH>اليوم</TH>
                <TH>المركبة</TH>
                <TH>السائق</TH>
                <TH>الإيراد</TH>
                <TH>المصروفات المشتركة</TH>
                <TH>باقي التشغيل</TH>
                <TH>الحالة</TH>
              </tr>
            </THead>
            <tbody>
              {data.items.map((d) => (
                <TR key={d.id}>
                  <TD>
                    <Link
                      href={`/profit/days/${d.id}`}
                      className="font-semibold text-primary hover:underline"
                    >
                      {formatDate(d.service_date)}
                    </Link>
                    <span className="block text-xs text-ink-muted">
                      {DAY_STATUS_LABELS[d.day_status]}
                    </span>
                  </TD>
                  <TD className="ltr-nums">{d.vehicle.name}</TD>
                  <TD>{d.drivers.map((x) => x.name).join("، ") || "—"}</TD>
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
                    <DayLogBadge status={d.status} />
                  </TD>
                </TR>
              ))}
            </tbody>
          </Table>
        )}
        <Pagination
          page={data.page}
          pageSize={data.page_size}
          total={data.total}
          basePath="/profit/days"
          params={filters}
        />
      </Card>
      {can(me, "revenue:approve") ? (
        <Card className="mt-6">
          <CardHeader
            title="تسجيل يوم من المكتب"
            description="ليوم عمل بلا وردية مسجلة، أو دخلت سجلاته من المكتب. بعد فتحه أضف إيراده ومصروفاته ثم اعتمده"
          />
          <CardBody>
            <ActionForm action={openDayAction} submitLabel="فتح اليوم" variant="secondary">
              <div className="grid gap-4 sm:grid-cols-3">
                <SelectField
                  name="vehicle_id"
                  label="المركبة"
                  options={fleet.vehicles}
                  placeholder="اختر المركبة"
                  defaultValue={filters.vehicle_id}
                  required
                />
                <TextField
                  name="service_date"
                  label="اليوم"
                  type="date"
                  defaultValue={filters.date_from === filters.date_to ? filters.date_from : null}
                  required
                />
                <SelectField
                  name="day_status"
                  label="حالة اليوم"
                  options={options(DAY_STATUS_LABELS)}
                  defaultValue="WORK_SHIFT"
                />
              </div>
            </ActionForm>
          </CardBody>
        </Card>
      ) : null}
    </>
  );
}
