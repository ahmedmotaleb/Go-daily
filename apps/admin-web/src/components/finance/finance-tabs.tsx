"use client";

import clsx from "clsx";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { activeFinanceTab, type FinanceTab } from "@/lib/finance-tabs";

/** Tab strip shared by every finance page (one «المالية» item in the sidebar). */
export function FinanceTabs({ tabs }: { tabs: FinanceTab[] }) {
  const pathname = usePathname();
  const active = activeFinanceTab(pathname, tabs);
  if (!active) return null;
  return (
    <nav aria-label="أقسام المالية" className="mb-5 overflow-x-auto border-b border-line">
      <ul className="flex min-w-max gap-1">
        {tabs.map((t) => {
          const current = t.href === active.href;
          return (
            <li key={t.href}>
              <Link
                href={t.href}
                aria-current={current ? "page" : undefined}
                className={clsx(
                  "-mb-px inline-flex min-h-11 items-center border-b-2 px-3 text-sm whitespace-nowrap",
                  current
                    ? "border-primary font-semibold text-primary"
                    : "border-transparent text-ink-muted hover:text-ink",
                )}
              >
                {t.label}
              </Link>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}
