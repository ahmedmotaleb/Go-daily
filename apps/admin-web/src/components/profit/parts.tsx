import clsx from "clsx";
import Link from "next/link";
import { Badge, type Tone } from "@/components/ui/badge";
import { Alert } from "@/components/ui/alert";
import { formatMoney } from "@/lib/format";
import { DAY_LOG_STATUS_LABELS, isNegative, issueLink } from "@/lib/profit";
import type { DayLogStatus, Issue } from "@/lib/profit-types";

const TONES: Record<DayLogStatus, Tone> = {
  PENDING_REVIEW: "warning",
  APPROVED: "success",
  REJECTED: "danger",
};

export function DayLogBadge({ status }: { status: DayLogStatus }) {
  return <Badge tone={TONES[status]}>{DAY_LOG_STATUS_LABELS[status]}</Badge>;
}

/** An amount; a loss is red and keeps its minus sign. */
export function Money({ value, strong }: { value: string; strong?: boolean }) {
  return (
    <span
      className={clsx(
        "ltr-nums whitespace-nowrap",
        strong && "font-bold",
        isNegative(value) && "text-danger",
      )}
    >
      {formatMoney(value)}
    </span>
  );
}

/** The steps from one amount to the next, as on a paper statement. */
export function Waterfall({
  lines,
}: {
  lines: { label: string; value: string; sign?: "−" | "="; note?: string }[];
}) {
  return (
    <dl className="divide-y divide-line text-sm">
      {lines.map((l) => (
        <div
          key={l.label}
          className={clsx("flex justify-between gap-3 py-1.5", l.sign === "=" && "font-bold")}
        >
          <dt className={l.sign === "=" ? "text-ink" : "text-ink-muted"}>
            {l.sign ? <span className="me-1.5 inline-block w-3">{l.sign}</span> : null}
            {l.label}
            {l.note ? <span className="ms-1 text-xs font-normal">({l.note})</span> : null}
          </dt>
          <dd>
            <Money value={l.value} />
          </dd>
        </div>
      ))}
    </dl>
  );
}

export function Issues({ issues }: { issues: Issue[] }) {
  if (issues.length === 0) return null;
  return (
    <Alert tone="warning" title="قبل الإقفال">
      <ul className="list-inside list-disc space-y-0.5">
        {issues.slice(0, 12).map((i) => {
          const href = issueLink(i);
          return (
            <li key={`${i.code}-${i.message}`}>
              {href ? (
                <Link href={href} className="underline underline-offset-2">
                  {i.message}
                </Link>
              ) : (
                i.message
              )}
            </li>
          );
        })}
        {issues.length > 12 ? <li>و{issues.length - 12} نقطة أخرى</li> : null}
      </ul>
    </Alert>
  );
}
