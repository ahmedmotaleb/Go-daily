import type { NextRequest } from "next/server";
import { downloadReport } from "@/lib/report-download";

export async function GET(request: NextRequest, ctx: RouteContext<"/reports/[code]/xlsx">) {
  return downloadReport(request, (await ctx.params).code, "xlsx");
}
