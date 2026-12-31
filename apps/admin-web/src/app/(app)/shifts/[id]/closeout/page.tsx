import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { closeOutShiftAction } from "@/app/(app)/shifts/actions";
import { ActionForm } from "@/components/forms/action-form";
import { CheckboxField, TextareaField, TextField } from "@/components/forms/fields";
import { Card, CardBody } from "@/components/ui/card";
import { EmptyState } from "@/components/ui/empty-state";
import { PageHeader } from "@/components/ui/page-header";
import { api } from "@/lib/api";
import { requirePermission } from "@/lib/auth";
import { formatDateTime, formatNumber } from "@/lib/format";
import type { Shift } from "@/lib/types";

export const metadata: Metadata = { title: "تقفيل نيابة عن السائق" };

export default async function OfficeCloseoutPage({ params }: PageProps<"/shifts/[id]/closeout">) {
  await requirePermission("cash:collect");
  const { id } = await params;
  if (!/^[0-9a-f-]{36}$/.test(id)) notFound();
  const shift = await api.get<Shift | null>(`/shifts/${id}`, undefined, { allow404: true });
  if (!shift) notFound();
  const started = shift.status === "ACTIVE" || shift.status === "COMPLETED";
  return (
    <>
      <PageHeader
        title="تقفيل نيابة عن السائق"
        description={`${shift.driver.full_name} · ${shift.vehicle.internal_code} · بدأت ${formatDateTime(shift.started_at)}`}
        breadcrumb={<Link href={`/shifts/${id}`}>الوردية</Link>}
      />
      <Card>
        {started ? (
          <CardBody>
            <p className="mb-4 text-sm text-ink-muted">
              من واقع الإيصالات، إذا نسي السائق التقفيل أو تعذّر عليه. اكتب 0 لما لم يحدث. باقي
              المصروفات تُضاف من مراجعة اليوم.
              {shift.status === "ACTIVE"
                ? " الوردية ما زالت مفتوحة: التقفيل ينهيها الآن. إن كانت انتهت من قبل فأنهِها أولًا بوقتها الصحيح."
                : ""}
            </p>
            <ActionForm
              action={closeOutShiftAction.bind(null, id)}
              submitLabel="تسجيل التقفيل"
              variant="accent"
              confirm="يُسجَّل التقفيل باسمك نيابة عن السائق ويدخل عهدته. متابعة؟"
            >
              <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
                <TextField
                  name="end_odometer_km"
                  label="قراءة العداد عند الانتهاء (كم)"
                  inputMode="numeric"
                  defaultValue={shift.end_odometer_km}
                  hint={`قراءة البداية: ${formatNumber(shift.start_odometer_km)}`}
                  required
                />
                <TextField
                  name="collection_amount"
                  label="إجمالي التحصيل"
                  inputMode="decimal"
                  required
                />
                <TextField
                  name="ride_hailing_amount"
                  label="منه نقل ذكي"
                  inputMode="decimal"
                  hint="فقط إذا كان في الوردية نقل ذكي مع تشغيل آخر"
                />
                <TextField name="gas_amount" label="الغاز (ج.م)" inputMode="decimal" />
                <TextField name="gas_quantity" label="كمية الغاز (م³)" inputMode="decimal" />
                <span className="hidden lg:block" />
                <TextField name="gasoline_amount" label="البنزين (ج.م)" inputMode="decimal" />
                <TextField
                  name="gasoline_quantity"
                  label="كمية البنزين (لتر)"
                  inputMode="decimal"
                />
                <span className="hidden lg:block" />
                <TextField
                  name="toll_amount"
                  label="الكارتة"
                  inputMode="decimal"
                  defaultValue="0"
                  required
                />
              </div>
              <CheckboxField name="day_off" label="اليوم إجازة للمركبة" />
              <TextareaField name="notes" label="ملاحظات" rows={2} />
            </ActionForm>
          </CardBody>
        ) : (
          <EmptyState title="لا يمكن تقفيل وردية لم تبدأ أو ملغاة" />
        )}
      </Card>
    </>
  );
}
