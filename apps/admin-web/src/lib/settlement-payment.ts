/**
 * What the payment form suggests for a settlement (U20, with the cap added by
 * the security audit): the part of the settlement's earnings not paid yet,
 * and never more than the driver's account shows in their favour. Amounts are
 * handled as whole piastres, never as floating-point pounds.
 */

function piastres(value: string | null | undefined): bigint | null {
  if (value === null || value === undefined) return null;
  const m = /^(-)?(\d+)(?:\.(\d{1,2}))?$/.exec(value.trim());
  if (!m) return null;
  const cents = BigInt(m[2] ?? "0") * 100n + BigInt((m[3] ?? "").padEnd(2, "0") || "0");
  return m[1] ? -cents : cents;
}

function pounds(cents: bigint): string {
  const whole = cents / 100n;
  const rest = (cents % 100n).toString().padStart(2, "0");
  return `${whole}.${rest}`;
}

export type PaymentSuggestion = {
  /** Still due under this settlement (earnings minus what was paid). */
  remaining: string;
  /** Pre-filled amount, or null when nothing should be suggested. */
  suggested: string | null;
  reason: "REMAINING" | "BALANCE_LOWER" | "NOTHING_DUE" | "BALANCE_NOT_IN_FAVOUR";
};

export function paymentSuggestion(
  earnings: string,
  paid: string | null | undefined,
  closingBalance: string | null | undefined,
): PaymentSuggestion {
  const earned = piastres(earnings) ?? 0n;
  const already = piastres(paid) ?? 0n;
  const remaining = earned - already > 0n ? earned - already : 0n;
  if (remaining === 0n) return { remaining: pounds(0n), suggested: null, reason: "NOTHING_DUE" };
  const balance = piastres(closingBalance);
  if (balance !== null && balance <= 0n) {
    return { remaining: pounds(remaining), suggested: null, reason: "BALANCE_NOT_IN_FAVOUR" };
  }
  if (balance !== null && balance < remaining) {
    return { remaining: pounds(remaining), suggested: pounds(balance), reason: "BALANCE_LOWER" };
  }
  return { remaining: pounds(remaining), suggested: pounds(remaining), reason: "REMAINING" };
}
