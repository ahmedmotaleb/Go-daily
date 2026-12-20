/**
 * The tabs of the single «المالية» sidebar item. Each tab shows only with the
 * permission its page needs; the API still enforces access.
 */
export type FinanceTab = { href: string; label: string; permission: string };

export const FINANCE_TABS: FinanceTab[] = [
  { href: "/finance/movements", label: "الحركة المالية", permission: "*" },
  { href: "/finance/revenue", label: "الإيرادات", permission: "revenue:read" },
  { href: "/finance/fuel", label: "الوقود والزيوت", permission: "fuel:read" },
  { href: "/finance/expenses", label: "المصروفات", permission: "expenses:read" },
  { href: "/cash", label: "تحصيل النقدية", permission: "cash:read" },
  { href: "/finance/ride-hailing", label: "النقل الذكي", permission: "revenue:read" },
  { href: "/finance/settlements", label: "التسويات", permission: "settlements:read" },
  { href: "/finance/profitability", label: "الربحية", permission: "profitability:read" },
  { href: "/finance/stations", label: "محطات الوقود", permission: "fuel:read" },
  { href: "/finance/partners", label: "الشركاء والتوزيع", permission: "partners:read" },
];

/** Every permission that opens at least one finance tab. */
export const FINANCE_READ_PERMISSIONS = [
  ...new Set(FINANCE_TABS.map((t) => t.permission).filter((p) => p !== "*")),
];

const MOVEMENT_READ = ["revenue:read", "fuel:read", "expenses:read", "cash:read"];

export function financeTabsFor(permissions: string[]): FinanceTab[] {
  return FINANCE_TABS.filter((t) =>
    t.permission === "*"
      ? MOVEMENT_READ.some((p) => permissions.includes(p))
      : permissions.includes(t.permission),
  );
}

/** The tab for this page, or undefined outside the finance tabs (e.g. settings). */
export function activeFinanceTab(pathname: string, tabs: FinanceTab[]): FinanceTab | undefined {
  return tabs.find((t) => pathname === t.href || pathname.startsWith(`${t.href}/`));
}
