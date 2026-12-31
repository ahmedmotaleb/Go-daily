import type { Metadata } from "next";
import {
  addPoolVehicleAction,
  createPoolAction,
  endTermsAction,
  removePoolVehicleAction,
  saveShareholderAction,
  setOwnershipAction,
  setTermsAction,
} from "@/app/(app)/profit/actions";
import { ActionForm } from "@/components/forms/action-form";
import { CheckboxField, SelectField, TextField } from "@/components/forms/fields";
import { FilterBar } from "@/components/finance/filters";
import { OwnershipForm } from "@/components/profit/ownership-form";
import { Money } from "@/components/profit/parts";
import { Alert } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Card, CardBody, CardHeader } from "@/components/ui/card";
import { PageHeader } from "@/components/ui/page-header";
import { api } from "@/lib/api";
import { can, requirePermission } from "@/lib/auth";
import { options } from "@/lib/finance-labels";
import { fleetOptions, type Option } from "@/lib/finance-refs";
import { formatDate } from "@/lib/format";
import { isZero, monthStart, REVENUE_SOURCE_LABELS } from "@/lib/profit";
import type { Ownership, Pool, ProfitTerms, Shareholder } from "@/lib/profit-types";
import { cairoToday, spUuid } from "@/lib/search";

export const metadata: Metadata = { title: "الملاك ومجموعات المركبات" };

const until = (day: string | null) => (day ? `حتى ${formatDate(day)}` : "سارية");

export default async function OwnersPage({ searchParams }: PageProps<"/profit/owners">) {
  const me = await requirePermission("ownership:read");
  const sp = await searchParams;
  const vehicleId = spUuid(sp, "vehicle_id");
  const poolId = vehicleId ? undefined : spUuid(sp, "pool_id");
  const [holders, pools, fleet, terms, ownership] = await Promise.all([
    api.get<Shareholder[]>("/shareholders"),
    api.get<Pool[]>("/vehicle-pools"),
    fleetOptions(),
    vehicleId ? api.get<ProfitTerms[]>(`/vehicles/${vehicleId}/profit-terms`) : null,
    vehicleId || poolId
      ? api.get<Ownership>("/profit/ownership", { vehicle_id: vehicleId, pool_id: poolId })
      : null,
  ]);
  const manage = can(me, "ownership:manage");
  const holderOptions = holders
    .filter((h) => h.is_active)
    .map((h) => ({ value: h.id, label: h.full_name }));
  const unitName = vehicleId
    ? fleet.vehicles.find((v) => v.value === vehicleId)?.label
    : pools.find((p) => p.id === poolId)?.name;
  return (
    <>
      <PageHeader
        title="الملاك ومجموعات المركبات"
        description="شروط التوزيع لكل مركبة، ونسب الملاك، والدمج. كل تغيير له تاريخ بداية ولا يمس شهرًا مقفلًا"
      />
      <Card className="mb-6">
        <CardHeader title="إعداد مركبة أو مجموعة" description="اختر واحدة لعرض شروطها وملاكها" />
        <FilterBar
          basePath="/profit/owners"
          values={{ vehicle_id: vehicleId, pool_id: poolId }}
          fields={[
            { type: "select", name: "vehicle_id", label: "المركبة", options: fleet.vehicles },
            {
              type: "select",
              name: "pool_id",
              label: "أو المجموعة",
              options: pools.map((p) => ({ value: p.id, label: p.name })),
            },
          ]}
        />
        {ownership ? (
          <CardBody className="grid gap-6 lg:grid-cols-2">
            {vehicleId ? <Terms vehicleId={vehicleId} terms={terms ?? []} manage={manage} /> : null}
            <Owners
              unit={vehicleId ? { vehicle_id: vehicleId } : { pool_id: poolId }}
              name={unitName ?? ""}
              ownership={ownership}
              holders={holderOptions}
              manage={manage}
            />
          </CardBody>
        ) : null}
      </Card>
      <div className="grid gap-6 lg:grid-cols-2">
        <Pools pools={pools} vehicles={fleet.vehicles} manage={manage} />
        <Card>
          <CardHeader title="المساهمون" />
          <CardBody className="space-y-3">
            {holders.map((h) => (
              <details key={h.id} className="border-b border-line pb-3">
                <summary className="cursor-pointer text-sm font-semibold">
                  {h.full_name} {h.is_active ? null : <Badge>غير مفعل</Badge>}
                </summary>
                {manage ? (
                  <ActionForm
                    action={saveShareholderAction.bind(null, h.id)}
                    submitLabel="حفظ"
                    variant="secondary"
                    className="mt-3"
                    version={JSON.stringify(h)}
                  >
                    <HolderFields holder={h} />
                    <CheckboxField name="is_active" label="مفعل" defaultChecked={h.is_active} />
                  </ActionForm>
                ) : (
                  <p className="mt-2 text-sm text-ink-muted">{h.phone ?? "—"}</p>
                )}
              </details>
            ))}
            {manage ? (
              <details>
                <summary className="cursor-pointer text-sm font-medium text-primary">
                  إضافة مساهم
                </summary>
                <ActionForm
                  action={saveShareholderAction.bind(null, null)}
                  submitLabel="إضافة"
                  className="mt-3"
                  version={String(holders.length)}
                >
                  <HolderFields />
                </ActionForm>
              </details>
            ) : null}
          </CardBody>
        </Card>
      </div>
    </>
  );
}

function HolderFields({ holder }: { holder?: Shareholder }) {
  return (
    <div className="grid gap-3 sm:grid-cols-2">
      <TextField name="full_name" label="الاسم" defaultValue={holder?.full_name} required />
      <TextField name="phone" label="الهاتف" type="tel" defaultValue={holder?.phone} />
      <TextField
        name="notes"
        label="ملاحظات"
        defaultValue={holder?.notes}
        className="sm:col-span-2"
      />
    </div>
  );
}

function Terms({
  vehicleId,
  terms,
  manage,
}: {
  vehicleId: string;
  terms: ProfitTerms[];
  manage: boolean;
}) {
  const live = terms.find((t) => t.effective_to === null);
  return (
    <section className="space-y-3">
      <h3 className="font-bold">شروط التوزيع</h3>
      {terms.length === 0 ? (
        <p className="text-sm text-ink-muted">
          بدون شروط: المركبة تعمل كالمعتاد ولا تدخل في توزيع الأرباح.
        </p>
      ) : (
        <ul className="space-y-1 text-sm">
          {terms.map((t) => (
            <li key={t.id}>
              من {formatDate(t.effective_from)} ({until(t.effective_to)}): نصيب السائق{" "}
              <span className="ltr-nums">
                {t.driver_numerator}/{t.driver_denominator}
              </span>
              ، الإيراد من {REVENUE_SOURCE_LABELS[t.revenue_source]}
              {t.daily_target ? (
                <>
                  ، هدف اليوم <Money value={t.daily_target} />
                </>
              ) : null}
            </li>
          ))}
        </ul>
      )}
      {manage ? (
        <>
          <ActionForm
            action={setTermsAction.bind(null, vehicleId)}
            submitLabel={live ? "شروط جديدة من تاريخ" : "بدء توزيع الأرباح"}
            version={live?.id}
          >
            <div className="grid gap-3 sm:grid-cols-2">
              <TextField name="effective_from" label="من تاريخ" type="date" required />
              <SelectField
                name="revenue_source"
                label="مصدر الإيراد"
                options={options(REVENUE_SOURCE_LABELS)}
                defaultValue={live?.revenue_source ?? "DRIVER_ENTERED"}
              />
              <TextField
                name="driver_numerator"
                label="نصيب السائق (البسط)"
                inputMode="numeric"
                defaultValue={live?.driver_numerator ?? 1}
                required
              />
              <TextField
                name="driver_denominator"
                label="من (المقام)"
                inputMode="numeric"
                defaultValue={live?.driver_denominator ?? 3}
                required
              />
              <TextField
                name="daily_target"
                label="هدف اليوم (اختياري)"
                inputMode="decimal"
                hint="للمعلومة فقط، لا يدخل في الحساب"
                defaultValue={live?.daily_target}
              />
            </div>
          </ActionForm>
          {live ? (
            <details>
              <summary className="cursor-pointer text-sm font-medium text-danger">
                إنهاء توزيع الأرباح لهذه المركبة
              </summary>
              <ActionForm
                action={endTermsAction.bind(null, vehicleId)}
                submitLabel="إنهاء"
                variant="danger"
                className="mt-3"
              >
                <TextField name="last_day" label="آخر يوم" type="date" required />
              </ActionForm>
            </details>
          ) : null}
        </>
      ) : null}
    </section>
  );
}

function Owners({
  unit,
  name,
  ownership,
  holders,
  manage,
}: {
  unit: { vehicle_id?: string; pool_id?: string };
  name: string;
  ownership: Ownership;
  holders: Option[];
  manage: boolean;
}) {
  const live = ownership.versions.find((v) => v.effective_to === null);
  return (
    <section className="space-y-3">
      <h3 className="font-bold">ملاك {name}</h3>
      {isZero(ownership.outstanding_loss) ? null : (
        <Alert tone="warning">
          خسارة مرحلة من آخر شهر مقفل: <Money value={ownership.outstanding_loss} />. تُخصم من أرباح
          هذه الوحدة نفسها، ولا تنتقل إذا تغيرت المجموعة.
        </Alert>
      )}
      <ul className="space-y-1 text-sm">
        {ownership.versions.map((v) => (
          <li key={v.id}>
            من {formatDate(v.effective_from)} ({until(v.effective_to)}، أتعاب{" "}
            <span className="ltr-nums">{v.management_fee_percent}%</span>):{" "}
            {v.shares.map((s) => `${s.shareholder.name} ${s.percentage}%`).join("، ")}
          </li>
        ))}
        {ownership.versions.length === 0 ? (
          <li className="text-ink-muted">لم تُسجل نسب ملكية بعد.</li>
        ) : null}
      </ul>
      {manage ? (
        <OwnershipForm
          action={setOwnershipAction.bind(null, unit)}
          holders={holders}
          current={(live?.shares ?? []).map((s) => ({
            shareholder: s.shareholder.id,
            percentage: s.percentage,
          }))}
          feePercent={live?.management_fee_percent ?? "10.00"}
          month={monthStart(cairoToday())}
        />
      ) : null}
    </section>
  );
}

function Pools({
  pools,
  vehicles,
  manage,
}: {
  pools: Pool[];
  vehicles: Option[];
  manage: boolean;
}) {
  return (
    <Card>
      <CardHeader
        title="مجموعات المركبات (دمج)"
        description="تُجمع أرباح مركبات المجموعة وتُوزع مرة واحدة"
      />
      <CardBody className="space-y-4">
        {pools.map((p) => (
          <details key={p.id} className="border-b border-line pb-3">
            <summary className="cursor-pointer text-sm font-semibold">
              {p.name}{" "}
              <span className="font-normal text-ink-muted">
                ({p.members.filter((m) => m.effective_to === null).length} مركبة)
              </span>
            </summary>
            <ul className="mt-3 space-y-3 text-sm">
              {p.members.map((m) => (
                <li key={`${m.vehicle.id}-${m.effective_from}`}>
                  <span className="ltr-nums font-medium">{m.vehicle.name}</span> من{" "}
                  {formatDate(m.effective_from)} ({until(m.effective_to)})
                  {manage && m.effective_to === null ? (
                    <details>
                      <summary className="cursor-pointer text-xs text-danger">
                        إخراج من المجموعة
                      </summary>
                      <ActionForm
                        action={removePoolVehicleAction.bind(null, p.id, m.vehicle.id)}
                        submitLabel="إخراج"
                        variant="danger"
                        className="mt-2"
                      >
                        <TextField name="from_month" label="ابتداءً من شهر" type="month" required />
                      </ActionForm>
                    </details>
                  ) : null}
                </li>
              ))}
            </ul>
            {manage ? (
              <ActionForm
                action={addPoolVehicleAction.bind(null, p.id)}
                submitLabel="إضافة للمجموعة"
                variant="secondary"
                className="mt-3"
                version={String(p.members.length)}
              >
                <div className="grid gap-3 sm:grid-cols-2">
                  <SelectField
                    name="vehicle_id"
                    label="المركبة"
                    options={vehicles}
                    placeholder="اختر المركبة"
                    required
                  />
                  <TextField name="effective_from" label="من شهر" type="month" required />
                </div>
              </ActionForm>
            ) : null}
          </details>
        ))}
        {manage ? (
          <ActionForm
            action={createPoolAction}
            submitLabel="إنشاء مجموعة"
            version={String(pools.length)}
          >
            <TextField name="name" label="اسم مجموعة جديدة" required />
          </ActionForm>
        ) : null}
      </CardBody>
    </Card>
  );
}
