"use client";

import { Plus } from "lucide-react";
import { useState } from "react";
import { useActionFormState } from "@/components/forms/action-form";
import { FieldError, SelectField, TextField } from "@/components/forms/fields";
import { Button } from "@/components/ui/button";
import { Field, Select } from "@/components/ui/field";

type Option = { value: string; label: string };

function NewLine({
  index,
  fuels,
  categories,
  scopes,
  cashBy,
  drivers,
}: { index: number } & Omit<Props, "index">) {
  const name = (field: string) => `lines.${index}.${field}`;
  const kept = useActionFormState().values;
  const [kind, setKind] = useState(kept?.[name("kind")] ?? "");
  return (
    <fieldset className="grid gap-3 border-b border-line pb-4 sm:grid-cols-2 lg:grid-cols-4">
      <legend className="sr-only">بند مضاف {index + 1}</legend>
      <Field label="البند" htmlFor={name("kind")}>
        <Select
          id={name("kind")}
          name={name("kind")}
          value={kind}
          onChange={(e) => setKind(e.target.value)}
        >
          <option value="">بدون</option>
          <option value="revenue">إيراد</option>
          <optgroup label="وقود">
            {fuels.map((o) => (
              <option key={o.value} value={`fuel:${o.value}`}>
                {o.label}
              </option>
            ))}
          </optgroup>
          <optgroup label="مصروف">
            {categories.map((o) => (
              <option key={o.value} value={`expense:${o.value}`}>
                {o.label}
              </option>
            ))}
          </optgroup>
        </Select>
      </Field>
      {kind ? (
        <>
          <TextField name={name("amount")} label="المبلغ" inputMode="decimal" required />
          {kind.startsWith("fuel:") ? (
            <TextField name={name("quantity")} label="الكمية" inputMode="decimal" required />
          ) : null}
          {kind.startsWith("expense:") ? (
            <SelectField
              name={name("scope")}
              label="على"
              options={scopes}
              placeholder="حسب التصنيف"
            />
          ) : null}
          <SelectField
            name={name("cash_by")}
            label={kind === "revenue" ? "استلمه" : "دفعه"}
            options={cashBy}
            defaultValue="DRIVER"
          />
          <SelectField
            name={name("driver_id")}
            label="السائق"
            options={drivers}
            placeholder="سائق اليوم"
          />
          <TextField name={name("notes")} label="ملاحظات" />
        </>
      ) : null}
      <FieldError name={`lines.${index}`} />
    </fieldset>
  );
}

type Props = {
  index?: number;
  fuels: Option[];
  categories: Option[];
  scopes: Option[];
  cashBy: Option[];
  drivers: Option[];
};

/** «+ بند ناقص»: what the driver or the office forgot to record. */
export function NewLines(props: Props) {
  const kept = useActionFormState().values ?? {};
  const [count, setCount] = useState(
    Math.max(1, Object.keys(kept).filter((k) => /^lines\.\d+\.kind$/.test(k)).length),
  );
  return (
    <div className="space-y-4">
      {Array.from({ length: count }, (_, i) => (
        <NewLine key={i} {...props} index={i} />
      ))}
      {count < 20 ? (
        <Button variant="ghost" size="sm" onClick={() => setCount(count + 1)}>
          <Plus className="size-4" aria-hidden="true" />
          بند آخر
        </Button>
      ) : null}
    </div>
  );
}
