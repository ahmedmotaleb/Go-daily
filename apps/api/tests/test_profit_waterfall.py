"""Profit-sharing arithmetic: exact piastres, no drift, losses never clamped."""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.services import profit_waterfall as wf

D = Decimal
THIRD = wf.Ratio(1, 3)


@pytest.mark.parametrize(
    ("gross", "shared", "driver", "company"),
    [
        ("900.00", "300.00", "200.00", "400.00"),
        ("1000.00", "0.00", "333.33", "666.67"),
        ("1000.01", "0.00", "333.34", "666.67"),
        ("0.01", "0.00", "0.00", "0.01"),
        ("100.00", "400.00", "-100.00", "-200.00"),
        ("0.00", "0.02", "-0.01", "-0.01"),
        ("0.00", "0.00", "0.00", "0.00"),
    ],
)
def test_the_split_is_exact_and_keeps_negative_remainders(
    gross: str, shared: str, driver: str, company: str
) -> None:
    s = wf.split(D(gross), D(shared), THIRD)
    assert (s.driver_share, s.company_share) == (D(driver), D(company))
    assert s.driver_share + s.company_share == s.operating_remainder == D(gross) - D(shared)


def test_no_piastre_is_lost_over_many_amounts() -> None:
    for piastres in range(-500, 500):
        s = wf.split(D(piastres) / 100, D("0.00"), THIRD)
        assert s.driver_share + s.company_share == D(piastres) / 100


@pytest.mark.parametrize(
    ("company", "maintenance", "loss", "fee", "distributable", "carried"),
    [
        ("6000.00", "1000.00", "0.00", "500.00", "4500.00", "0.00"),
        ("1000.00", "1000.00", "0.00", "0.00", "0.00", "0.00"),
        ("1000.00", "1500.00", "0.00", "0.00", "0.00", "500.00"),
        # A past loss comes off before the fee and the distribution.
        ("6000.00", "1000.00", "2000.00", "300.00", "2700.00", "0.00"),
        ("1000.00", "0.00", "2500.00", "0.00", "0.00", "1500.00"),
        ("-300.00", "200.00", "100.00", "0.00", "0.00", "600.00"),
    ],
)
def test_fee_only_on_profit_after_past_losses(
    company: str, maintenance: str, loss: str, fee: str, distributable: str, carried: str
) -> None:
    r = wf.month_result(
        company_gross_share=D(company),
        owner_maintenance=D(maintenance),
        loss_brought_forward=D(loss),
        fee_percent=D("10"),
    )
    assert r.net_profit == D(company) - D(maintenance)
    assert (r.management_fee, r.distributable_profit) == (D(fee), D(distributable))
    assert r.loss_carried_forward == D(carried)


def test_distribution_always_adds_up() -> None:
    thirds = [D("33.33"), D("33.33"), D("33.34")]
    for piastres in (0, 1, 2, 99, 100, 10_000, 1_234_567):
        amount = D(piastres) / 100
        parts = wf.distribute(amount, thirds)
        assert sum(parts) == amount
        assert all(p >= 0 for p in parts)
    assert wf.distribute(D("1000.00"), [D("50"), D("30"), D("20")]) == [
        D("500.00"),
        D("300.00"),
        D("200.00"),
    ]


def test_spreading_over_days_adds_up() -> None:
    days = wf.spread_daily(D("100.00"), 7)
    assert len(days) == 7 and sum(days) == D("100.00")
    assert max(days) - min(days) <= D("0.01")
