"""Profit-share arithmetic: pure functions, exact decimals, no database.

Every figure is money with two decimals, rounded half-up once, at the step
that produces it. The other side of each split is a subtraction, so the
parts always add up to the whole. Previews, reports and both closes use
these functions; nothing else computes a share.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal

ZERO = Decimal("0.00")
CENT = Decimal("0.01")
HUNDRED = Decimal("100")


def round_half_up(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class Ratio:
    """The driver's part, kept as whole numbers so that 1/3 stays exact."""

    numerator: int = 1
    denominator: int = 3

    def of(self, amount: Decimal) -> Decimal:
        # Multiply first: dividing 1/3 first would lose precision.
        return round_half_up(amount * self.numerator / self.denominator)


@dataclass(frozen=True)
class Split:
    gross_revenue: Decimal
    shared_expenses: Decimal
    operating_remainder: Decimal
    driver_share: Decimal
    company_share: Decimal


def split(gross_revenue: Decimal, shared_expenses: Decimal, ratio: Ratio) -> Split:
    """The remainder may be negative and is never clamped: a loss is shared too."""
    remainder = gross_revenue - shared_expenses
    driver = ratio.of(remainder)
    return Split(gross_revenue, shared_expenses, remainder, driver, remainder - driver)


@dataclass(frozen=True)
class MonthResult:
    company_gross_share: Decimal
    owner_maintenance: Decimal
    net_profit: Decimal
    loss_brought_forward: Decimal
    profit_after_loss: Decimal
    management_fee: Decimal
    distributable_profit: Decimal
    loss_carried_forward: Decimal


def month_result(
    company_gross_share: Decimal,
    owner_maintenance: Decimal,
    loss_brought_forward: Decimal,
    fee_percent: Decimal,
) -> MonthResult:
    """Net profit, less earlier losses, then the fee, then what is distributed.

    Losses are positive magnitudes. When nothing is left after them there is no
    fee and no distribution, and the whole shortfall moves to the next month.
    """
    if loss_brought_forward < 0:
        raise ValueError("a loss brought forward is a positive magnitude")
    net = company_gross_share - owner_maintenance
    after = net - loss_brought_forward
    fee = round_half_up(after * fee_percent / HUNDRED) if after > 0 else ZERO
    return MonthResult(
        company_gross_share=company_gross_share,
        owner_maintenance=owner_maintenance,
        net_profit=net,
        loss_brought_forward=loss_brought_forward,
        profit_after_loss=after,
        management_fee=fee,
        distributable_profit=after - fee if after > 0 else ZERO,
        loss_carried_forward=-after if after < 0 else ZERO,
    )


def distribute(amount: Decimal, percentages: Sequence[Decimal]) -> list[Decimal]:
    """Split `amount` by percentages that total 100, to the last piastre.

    Each part is rounded down, then the piastres left over go one by one to the
    parts that lost most by rounding (the earlier one on a tie).
    """
    if sum(percentages, Decimal(0)) != HUNDRED:
        raise ValueError("percentages must total 100")
    if amount < 0:
        raise ValueError("only a profit is distributed")
    exact = [amount * p / HUNDRED for p in percentages]
    parts = [e.quantize(CENT, rounding=ROUND_DOWN) for e in exact]
    left = int((amount - sum(parts, ZERO)) / CENT)
    order = sorted(range(len(parts)), key=lambda i: (-(exact[i] - parts[i]), i))
    for i in order[:left]:
        parts[i] += CENT
    return parts


def spread_daily(amount: Decimal, days: int) -> list[Decimal]:
    """Spread a period amount over its days; any run of days plus the rest is exact."""
    out: list[Decimal] = []
    before = ZERO
    for n in range(1, days + 1):
        upto = round_half_up(amount * n / days)
        out.append(upto - before)
        before = upto
    return out
