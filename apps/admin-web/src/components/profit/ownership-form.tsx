"use client";

import { Plus } from "lucide-react";
import { useState } from "react";
import { ActionForm, useActionFormState } from "@/components/forms/action-form";
import { FieldError, TextField } from "@/components/forms/fields";
import { Button } from "@/components/ui/button";
import { Input, Select } from "@/components/ui/field";
import type { FormState } from "@/lib/forms";

type Option = { value: string; label: string };
type Row = { shareholder: string; percentage: string };

function Rows({ holders, initial }: { holders: Option[]; initial: Row[] }) {
  const [rows, setRows] = useState<Row[]>(initial);
  const failed = useActionFormState().fieldErrors;
  // Whole hundredths, so 33.33 + 33.33 + 33.34 is exactly 100.
  const total = rows.reduce((sum, r) => sum + Math.round(Number(r.percentage || 0) * 100), 0);
  const set = (i: number, change: Partial<Row>) =>
    setRows(rows.map((r, n) => (n === i ? { ...r, ...change } : r)));
  return (
    <div className="space-y-2">
      {rows.map((r, i) => (
        <div key={i} className="flex gap-2">
          <Select
            name="shareholder_id"
            aria-label={`المساهم ${i + 1}`}
            value={r.shareholder}
            onChange={(e) => set(i, { shareholder: e.target.value })}
          >
            <option value="">اختر المساهم</option>
            {holders.map((h) => (
              <option key={h.value} value={h.value}>
                {h.label}
              </option>
            ))}
          </Select>
          <Input
            name="percentage"
            aria-label={`نسبة المساهم ${i + 1}`}
            inputMode="decimal"
            className="w-28"
            placeholder="%"
            value={r.percentage}
            onChange={(e) => set(i, { percentage: e.target.value })}
          />
        </div>
      ))}
      <div className="flex items-center justify-between text-sm">
        <Button
          variant="ghost"
          size="sm"
          onClick={() => setRows([...rows, { shareholder: "", percentage: "" }])}
        >
          <Plus className="size-4" aria-hidden="true" />
          مساهم آخر
        </Button>
        <span className={total === 10_000 ? "text-success" : "text-danger"} role="status">
          المجموع <span className="ltr-nums">{(total / 100).toFixed(2)}%</span> من 100%
        </span>
      </div>
      {failed ? <FieldError name="shares" /> : null}
    </div>
  );
}

export function OwnershipForm({
  action,
  holders,
  current,
  feePercent,
  month,
}: {
  action: (s: FormState, f: FormData) => Promise<FormState>;
  holders: Option[];
  current: Row[];
  feePercent: string;
  month: string;
}) {
  const rows = current.length ? current : [{ shareholder: "", percentage: "" }];
  return (
    <ActionForm action={action} submitLabel="حفظ الملكية" version={JSON.stringify(current)}>
      <div className="grid gap-3 sm:grid-cols-2">
        <TextField
          name="effective_from"
          label="من شهر"
          type="month"
          defaultValue={month.slice(0, 7)}
          required
        />
        <TextField
          name="management_fee_percent"
          label="أتعاب الإدارة %"
          inputMode="decimal"
          defaultValue={feePercent}
          required
        />
      </div>
      <Rows holders={holders} initial={rows} />
    </ActionForm>
  );
}
