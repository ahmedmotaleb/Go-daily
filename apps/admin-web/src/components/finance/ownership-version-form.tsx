import { createVersionAction } from "@/app/(app)/finance/partners/actions";
import { ActionForm } from "@/components/forms/action-form";
import { FieldError, SelectField, TextareaField, TextField } from "@/components/forms/fields";
import type { Option } from "@/lib/finance-refs";
import type { Partner, PartnerRow } from "@/lib/partners";

/**
 * One row per active partner: pool %, an optional direct stake in one vehicle,
 * the capital paid, and a fixed monthly share of the management fee.
 * Prefilled from the version in force so a change only edits what moved.
 */
export function OwnershipVersionForm({
  partners,
  vehicles,
  rows,
  defaults,
}: {
  partners: Partner[];
  vehicles: Option[];
  rows: Record<string, PartnerRow>;
  defaults: { driverShare: string; managementFee: string; remainder: string };
}) {
  return (
    <ActionForm
      action={createVersionAction.bind(
        null,
        partners.map((p) => p.id),
      )}
      submitLabel="حفظ النسب الجديدة"
    >
      <div className="grid gap-4 sm:grid-cols-3">
        <TextField
          name="effective_from"
          label="تسري من تاريخ"
          type="date"
          required
          hint="النسخة السابقة تبقى سارية لما قبل هذا التاريخ"
        />
        <TextField
          name="driver_share_percent"
          label="نصيب السائق %"
          inputMode="decimal"
          className="ltr-nums"
          defaultValue={defaults.driverShare}
          required
          hint="من صافي الإيراد بعد الوقود والمصروفات (الشيت: 33.33)"
        />
        <TextField
          name="management_fee_percent"
          label="رسوم الإدارة %"
          inputMode="decimal"
          defaultValue={defaults.managementFee}
          required
          hint="تُخصم من مجموع الحصة قبل التوزيع على الشركاء"
        />
      </div>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[720px] text-sm">
          <thead>
            <tr className="text-start text-xs text-ink-muted">
              <th className="p-2 text-start font-medium">الشريك</th>
              <th className="p-2 text-start font-medium">نسبته في المجموع %</th>
              <th className="p-2 text-start font-medium">رأس المال المدفوع</th>
              <th className="p-2 text-start font-medium">ملكية مباشرة في مركبة</th>
              <th className="p-2 text-start font-medium">نسبة المركبة %</th>
              <th className="p-2 text-start font-medium">مبلغ ثابت شهريًا من الرسوم</th>
            </tr>
          </thead>
          <tbody>
            {partners.map((p) => {
              const row = rows[p.id];
              return (
                <tr key={p.id} className="border-t border-line align-top">
                  <td className="p-2 pt-5 font-semibold">{p.name}</td>
                  <td className="p-2">
                    <TextField
                      name={`pool:${p.id}`}
                      label={`نسبة ${p.name} في المجموع`}
                      inputMode="decimal"
                      defaultValue={row?.pool}
                      className="[&_label]:sr-only"
                    />
                  </td>
                  <td className="p-2">
                    <TextField
                      name={`contribution:${p.id}`}
                      label={`رأس مال ${p.name}`}
                      inputMode="decimal"
                      defaultValue={row?.contribution}
                      className="[&_label]:sr-only"
                    />
                  </td>
                  <td className="p-2">
                    <SelectField
                      name={`direct_vehicle:${p.id}`}
                      label={`مركبة ${p.name}`}
                      options={vehicles}
                      placeholder="لا يوجد"
                      defaultValue={row?.directVehicle}
                      className="[&_label]:sr-only"
                    />
                  </td>
                  <td className="p-2">
                    <TextField
                      name={`direct:${p.id}`}
                      label={`نسبة ${p.name} في المركبة`}
                      inputMode="decimal"
                      defaultValue={row?.direct}
                      className="[&_label]:sr-only"
                    />
                  </td>
                  <td className="p-2">
                    <TextField
                      name={`fee:${p.id}`}
                      label={`المبلغ الثابت لـ ${p.name}`}
                      inputMode="decimal"
                      defaultValue={row?.fee}
                      className="[&_label]:sr-only"
                    />
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <FieldError name="stakes" />
      <FieldError name="fixed_fees" />
      <div className="grid gap-4 sm:grid-cols-2">
        <SelectField
          name="fee_remainder_partner_id"
          label="باقي رسوم الإدارة يذهب إلى"
          options={partners.map((p) => ({ value: p.id, label: p.name }))}
          placeholder="غير محدد"
          defaultValue={defaults.remainder}
          hint="بعد دفع المبالغ الثابتة؛ المبلغ الثابت يُدفع مرة واحدة كل شهر"
        />
        <TextareaField name="notes" label="ملاحظات" rows={2} />
      </div>
    </ActionForm>
  );
}
