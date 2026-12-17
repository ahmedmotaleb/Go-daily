"use client";

import type { ReactNode } from "react";
import { useActionFormState } from "./action-form";

/**
 * Optional fields, folded away so a quick entry asks only what matters. Opens
 * by itself when editing, or when the last submit came back with an error.
 */
export function MoreFields({ open, children }: { open?: boolean; children: ReactNode }) {
  const state = useActionFormState();
  const failed =
    Boolean(state.message && !state.ok) || Object.keys(state.fieldErrors ?? {}).length > 0;
  return (
    <details
      open={open || failed}
      className="rounded-[var(--radius-control)] border border-line px-4 py-3"
    >
      <summary className="cursor-pointer text-sm font-semibold text-primary">
        تفاصيل إضافية (اختياري)
      </summary>
      <div className="mt-4 space-y-4">{children}</div>
    </details>
  );
}
