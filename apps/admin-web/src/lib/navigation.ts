/**
 * Admin navigation. `permission` hides items the user cannot use; the API
 * still enforces access. Items with `soon: true` are modules not yet built.
 */
export type NavIcon =
  | "dashboard"
  | "fleet"
  | "drivers"
  | "operations"
  | "shifts"
  | "map"
  | "control"
  | "pilot"
  | "quality"
  | "security"
  | "collections"
  | "handover"
  | "rides"
  | "wallet"
  | "profit"
  | "expenses"
  | "fuel"
  | "maintenance"
  | "reports"
  | "alerts"
  | "review"
  | "users"
  | "settings";

export type NavItem = {
  href: string;
  label: string;
  icon: NavIcon;
  permission?: string;
  /** Every one is required (pages whose API needs several permissions). */
  allOf?: string[];
  soon?: boolean;
};

export const NAV_ITEMS: NavItem[] = [
  { href: "/", label: "لوحة التشغيل", icon: "dashboard" },
  { href: "/tracking", label: "التتبع المباشر", icon: "map", permission: "tracking:read" },
  { href: "/control", label: "مركز التحكم", icon: "control", permission: "tracking:read" },
  // GET /api/v1/pilot needs all three (apps/api/app/api/routes/pilot.py); so does the page.
  {
    href: "/pilot",
    label: "التجربة الميدانية",
    icon: "pilot",
    allOf: ["tracking:read", "revenue:read", "cash:read"],
  },
  { href: "/data-quality", label: "جودة البيانات", icon: "quality", permission: "reports:read" },
  { href: "/policies", label: "سياسات المراجعة", icon: "settings", permission: "exceptions:read" },
  { href: "/security", label: "أحداث الأمان", icon: "security", permission: "settings:manage" },
  { href: "/vehicles", label: "السيارات", icon: "fleet", permission: "vehicles:read" },
  { href: "/drivers", label: "السائقون", icon: "drivers", permission: "drivers:read" },
  { href: "/shifts", label: "الورديات", icon: "shifts", permission: "shifts:read" },
  { href: "/cash", label: "تحصيل نقدية السائقين", icon: "handover", permission: "cash:read" },
  {
    href: "/operations",
    label: "التشغيل والمسارات",
    icon: "operations",
    permission: "operations:read",
  },
  {
    href: "/finance/ride-hailing",
    label: "النقل الذكي",
    icon: "rides",
    permission: "revenue:read",
  },
  { href: "/finance/fuel", label: "الوقود والزيوت", icon: "fuel", permission: "fuel:read" },
  { href: "/finance/stations", label: "محطات الوقود", icon: "fuel", permission: "fuel:read" },
  {
    href: "/finance/revenue",
    label: "الإيرادات والتحصيل",
    icon: "collections",
    permission: "revenue:read",
  },
  {
    href: "/finance/expenses",
    label: "المصروفات",
    icon: "expenses",
    permission: "expenses:read",
  },
  {
    href: "/profit/days",
    label: "مراجعة الأيام",
    icon: "review",
    allOf: ["revenue:read", "expenses:read"],
  },
  {
    href: "/profit/weeks",
    label: "التسوية الأسبوعية للسائقين",
    icon: "wallet",
    permission: "settlements:read",
  },
  {
    href: "/profit/months",
    label: "توزيع أرباح المساهمين",
    icon: "profit",
    permission: "ownership:read",
  },
  {
    href: "/profit/owners",
    label: "الملاك ومجموعات المركبات",
    icon: "users",
    permission: "ownership:read",
  },
  {
    href: "/finance/settlements",
    label: "التسويات",
    icon: "wallet",
    permission: "settlements:read",
  },
  {
    href: "/finance/profitability",
    label: "ربحية المركبات",
    icon: "profit",
    permission: "profitability:read",
  },
  {
    href: "/maintenance",
    label: "الصيانة",
    icon: "maintenance",
    permission: "maintenance:read",
  },
  {
    href: "/exceptions",
    label: "مركز المراجعة",
    icon: "review",
    permission: "exceptions:read",
  },
  { href: "/reports", label: "التقارير", icon: "reports", permission: "reports:read" },
  {
    href: "/notifications",
    label: "التنبيهات",
    icon: "alerts",
    permission: "notifications:read",
  },
  { href: "/users", label: "المستخدمون", icon: "users", permission: "users:read" },
  {
    href: "/finance/settings",
    label: "البيانات الأساسية",
    icon: "settings",
    permission: "settings:manage",
  },
];

export function navForPermissions(permissions: string[]): NavItem[] {
  return NAV_ITEMS.filter(
    (item) =>
      (!item.permission || permissions.includes(item.permission)) &&
      (item.allOf ?? []).every((p) => permissions.includes(p)),
  );
}

export function isActivePath(pathname: string, href: string): boolean {
  if (href === "/") return pathname === "/";
  return pathname === href || pathname.startsWith(`${href}/`);
}
