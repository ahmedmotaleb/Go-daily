import { checkbox, compact, decimal, text } from "./parse";

/** «البند»: what a missing line is, in one choice: `revenue`, `fuel:<type>` or `expense:<category>`. */
const LINE_KIND = /^(revenue|fuel|expense)(?::([0-9a-f-]{36}))?$/;

/** The rows of the day's existing records; the API records only what really changed. */
export function dayEdits(formData: FormData) {
  return formData.getAll("record").map((value, i) => {
    const [record, recordId] = String(value).split(":");
    const row = { record, record_id: recordId };
    if (checkbox(formData, `edits.${i}.reject`)) return { ...row, reject: true };
    return compact({
      ...row,
      amount: decimal(formData, `edits.${i}.amount`),
      scope: text(formData, `edits.${i}.scope`),
      category_id: text(formData, `edits.${i}.category_id`),
      driver_id: text(formData, `edits.${i}.driver_id`),
    });
  });
}

/** Lines nobody recorded. Rows left without a kind are ignored. */
export function newDayLines(formData: FormData) {
  const lines = [];
  for (let i = 0; formData.has(`lines.${i}.kind`); i++) {
    const [, record, id] = LINE_KIND.exec(text(formData, `lines.${i}.kind`) ?? "") ?? [];
    if (!record) continue;
    lines.push(
      compact({
        record,
        fuel_type_id: record === "fuel" ? id : undefined,
        category_id: record === "expense" ? id : undefined,
        // Empty stays empty, so the API asks for it by name.
        amount: decimal(formData, `lines.${i}.amount`) ?? "",
        quantity: record === "fuel" ? decimal(formData, `lines.${i}.quantity`) : undefined,
        scope: record === "expense" ? text(formData, `lines.${i}.scope`) : undefined,
        cash_by: text(formData, `lines.${i}.cash_by`),
        driver_id: text(formData, `lines.${i}.driver_id`),
        notes: text(formData, `lines.${i}.notes`),
      }),
    );
  }
  return lines;
}
