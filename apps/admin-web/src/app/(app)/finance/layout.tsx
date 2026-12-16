import { FinanceTabs } from "@/components/finance/finance-tabs";
import { getCurrentUser } from "@/lib/auth";
import { financeTabsFor } from "@/lib/finance-tabs";

export default async function FinanceLayout({ children }: LayoutProps<"/finance">) {
  const user = await getCurrentUser();
  return (
    <>
      <FinanceTabs tabs={financeTabsFor(user.permissions)} />
      {children}
    </>
  );
}
