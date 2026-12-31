"""Driver account ledger: postings, voids, balances and statements.

Balance = what the company owes the driver (negative: the driver owes the
company, e.g. cash collected but not yet handed over). Entries are never
edited or deleted; a mistake is voided and re-entered.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import ConflictError, NotFoundError, field_error
from app.core.time import utcnow
from app.models.driver import Driver
from app.models.finance import (
    CREDIT_TYPES,
    DEBIT_TYPES,
    POSTED_SETTLEMENTS,
    DriverLedgerEntry,
    DriverSettlement,
    LedgerEntryType,
    LedgerSource,
)
from app.models.fleet import Vehicle
from app.models.user import AuthSession, User
from app.schemas.finance import LedgerEntryIn
from app.services import audit, period_locks, reauth
from app.services import finance_common as fc

ZERO = Decimal("0")


def signed_amount(
    entry_type: LedgerEntryType,
    amount: Decimal,
    direction: Literal["CREDIT", "DEBIT"] | None = None,
) -> Decimal:
    if amount <= 0:
        raise ValueError("ledger amounts are positive magnitudes")
    if entry_type in CREDIT_TYPES:
        return amount
    if entry_type in DEBIT_TYPES:
        return -amount
    return amount if direction == "CREDIT" else -amount


def post(
    db: Session,
    *,
    driver_id: uuid.UUID,
    entry_type: LedgerEntryType,
    amount: Decimal,
    occurred_on: date,
    description: str,
    actor: User | None,
    source_type: LedgerSource = LedgerSource.MANUAL,
    source_id: uuid.UUID | None = None,
    settlement_id: uuid.UUID | None = None,
    vehicle_id: uuid.UUID | None = None,
    period: tuple[date, date] | None = None,
    reason: str | None = None,
    direction: Literal["CREDIT", "DEBIT"] | None = None,
) -> DriverLedgerEntry:
    """Add an entry (caller commits). `amount` is a positive magnitude."""
    entry = DriverLedgerEntry(
        driver_id=driver_id,
        entry_type=entry_type,
        amount=signed_amount(entry_type, amount, direction),
        occurred_on=occurred_on,
        description=description[:300],
        reason=reason,
        source_type=source_type,
        source_id=source_id,
        settlement_id=settlement_id,
        vehicle_id=vehicle_id,
        period_start=period[0] if period else None,
        period_end=period[1] if period else None,
        created_by_id=actor.id if actor else None,
    )
    db.add(entry)
    db.flush()
    audit.record(
        db,
        action="driver_ledger.posted",
        actor=actor,
        entity_type="driver",
        entity_id=driver_id,
        details={
            "entry_id": entry.id,
            "entry_type": entry_type.value,
            "amount": entry.amount,
            "source_type": source_type.value,
            "source_id": source_id,
        },
        reason=reason,
    )
    return entry


def _void(db: Session, entry: DriverLedgerEntry, actor: User | None, reason: str) -> None:
    entry.voided_at = utcnow()
    entry.voided_by_id = actor.id if actor else None
    entry.void_reason = reason
    audit.record(
        db,
        action="driver_ledger.voided",
        actor=actor,
        entity_type="driver",
        entity_id=entry.driver_id,
        details={
            "entry_id": entry.id,
            "entry_type": entry.entry_type.value,
            "amount": entry.amount,
        },
        reason=reason,
    )


def void_source(
    db: Session, source_type: LedgerSource, source_id: uuid.UUID, actor: User | None, reason: str
) -> None:
    """Void the live entry posted by a source record, if any (caller commits)."""
    entry = db.scalar(
        select(DriverLedgerEntry).where(
            DriverLedgerEntry.source_type == source_type,
            DriverLedgerEntry.source_id == source_id,
            DriverLedgerEntry.voided_at.is_(None),
        )
    )
    if entry is not None:
        _void(db, entry, actor, reason)


def ensure_source_open(db: Session, source_type: LedgerSource, source_id: uuid.UUID) -> None:
    """Refuse to void a record whose ledger entry lies in a settled period.

    A cash collection, a receipt held by the driver, or an approved driver-paid
    fuel or expense record posted an entry to the driver's account. Voiding it
    after that day was finalized would change balances the driver was already
    settled on (security audit 2, S2-10). Settlement voids are not checked here:
    they void the settlement's own entry.
    """
    entry = db.scalar(
        select(DriverLedgerEntry).where(
            DriverLedgerEntry.source_type == source_type,
            DriverLedgerEntry.source_id == source_id,
            DriverLedgerEntry.voided_at.is_(None),
        )
    )
    if entry is None:
        return
    lock_driver(db, entry.driver_id)
    _ensure_open_period(db, entry.driver_id, entry.occurred_on)


# Entry types the office may post by hand. The others come only from their own
# flow, which carries its controls: EARNING and PAYMENT from settlements (review,
# finalize, re-auth), CASH_HANDOVER from cash collections (over-collection
# check, cash board), REIMBURSEMENT from approved fuel and expenses
# (expenses:approve) and CASH_COLLECTED from revenue receipts and close-outs.
MANUAL_TYPES = frozenset(
    {
        LedgerEntryType.ADVANCE,
        LedgerEntryType.DEDUCTION,
        LedgerEntryType.BONUS,
        LedgerEntryType.ADJUSTMENT,
    }
)


def in_settled_period(db: Session, driver_id: uuid.UUID, day: date) -> bool:
    """Is this day inside a finalized or paid settlement, or a closed profit-share week?"""
    return period_locks.week_closed(db, driver_id, day) or (
        db.scalar(
            select(DriverSettlement.id)
            .where(
                DriverSettlement.driver_id == driver_id,
                DriverSettlement.status.in_(POSTED_SETTLEMENTS),
                DriverSettlement.period_start <= day,
                DriverSettlement.period_end >= day,
            )
            .limit(1)
        )
        is not None
    )


def lock_driver(db: Session, driver_id: uuid.UUID) -> bool:
    """Lock the driver row (id-only select: `Driver.user` is eager-joined). False if missing."""
    return db.scalar(select(Driver.id).where(Driver.id == driver_id).with_for_update()) is not None


def _ensure_open_period(db: Session, driver_id: uuid.UUID, day: date) -> None:
    """A finalized settlement froze its period's balances (security audit 2, S2-1).

    A hand-made entry dated inside it, or the void of one, would silently
    change a statement the driver was already settled and paid on.
    """
    if in_settled_period(db, driver_id, day):
        raise ConflictError(
            "هذا التاريخ داخل تسوية معتمدة للسائق؛ "
            "سجّل القيد بتاريخ بعد التسوية أو ألغِ التسوية أولًا",
            code="period_settled",
        )


def create_manual(
    db: Session,
    *,
    actor: User,
    driver_id: uuid.UUID,
    data: LedgerEntryIn,
    session: AuthSession | None = None,
) -> DriverLedgerEntry:
    if data.entry_type not in MANUAL_TYPES:
        raise field_error(
            "entry_type",
            "هذا النوع يُسجل من مساره الخاص فقط (التسويات، التحصيل النقدي، أو اعتماد المصروفات)",
            code="ledger_type_not_manual",
        )
    fc.check_day(data.occurred_on, "occurred_on")
    # The driver row is locked so a settlement finalized at the same moment
    # cannot slip past the open-period check (finalize locks it too).
    if not lock_driver(db, driver_id):
        raise NotFoundError("السائق غير موجود")
    if data.vehicle_id is not None and db.get(Vehicle, data.vehicle_id) is None:
        raise NotFoundError("المركبة غير موجودة")
    if session is not None:
        reauth.require_for_amount(session, data.amount)
    _ensure_open_period(db, driver_id, data.occurred_on)
    entry = post(
        db,
        driver_id=driver_id,
        entry_type=data.entry_type,
        amount=data.amount,
        occurred_on=data.occurred_on,
        description=data.description,
        actor=actor,
        vehicle_id=data.vehicle_id,
        reason=data.reason,
        direction=data.direction,
    )
    db.commit()
    return entry


def void_manual(
    db: Session,
    *,
    actor: User,
    entry_id: uuid.UUID,
    reason: str,
    session: AuthSession | None = None,
) -> DriverLedgerEntry:
    entry = db.get(DriverLedgerEntry, entry_id, with_for_update=True)
    if entry is None:
        raise NotFoundError("القيد غير موجود")
    if entry.voided_at is not None:
        raise ConflictError("القيد ملغي بالفعل", code="invalid_state")
    if entry.source_type is not LedgerSource.MANUAL:
        raise ConflictError(
            "هذا القيد ناتج عن سجل آخر؛ ألغِ السجل الأصلي أو التسوية", code="system_entry"
        )
    if session is not None:
        reauth.require_for_amount(session, entry.amount)
    lock_driver(db, entry.driver_id)
    _ensure_open_period(db, entry.driver_id, entry.occurred_on)
    _void(db, entry, actor, reason)
    db.commit()
    return entry


def balance(db: Session, driver_id: uuid.UUID, *, before: date | None = None) -> Decimal:
    """Live balance, optionally of entries dated strictly before `before`."""
    stmt = select(func.coalesce(func.sum(DriverLedgerEntry.amount), 0)).where(
        DriverLedgerEntry.driver_id == driver_id, DriverLedgerEntry.voided_at.is_(None)
    )
    if before is not None:
        stmt = stmt.where(DriverLedgerEntry.occurred_on < before)
    return Decimal(db.scalar(stmt) or 0)


def entries(
    db: Session,
    driver_id: uuid.UUID,
    *,
    date_from: date | None = None,
    date_to: date | None = None,
    include_voided: bool = True,
) -> list[DriverLedgerEntry]:
    stmt = select(DriverLedgerEntry).where(DriverLedgerEntry.driver_id == driver_id)
    if date_from:
        stmt = stmt.where(DriverLedgerEntry.occurred_on >= date_from)
    if date_to:
        stmt = stmt.where(DriverLedgerEntry.occurred_on <= date_to)
    if not include_voided:
        stmt = stmt.where(DriverLedgerEntry.voided_at.is_(None))
    stmt = stmt.order_by(DriverLedgerEntry.occurred_on, DriverLedgerEntry.created_at)
    return list(db.scalars(stmt).all())


@dataclass
class StatementTotals:
    opening: Decimal
    by_type: dict[LedgerEntryType, Decimal]
    closing: Decimal
    entries: list[DriverLedgerEntry]


def statement(db: Session, driver_id: uuid.UUID, date_from: date, date_to: date) -> StatementTotals:
    opening = balance(db, driver_id, before=date_from)
    rows = entries(db, driver_id, date_from=date_from, date_to=date_to)
    by_type: dict[LedgerEntryType, Decimal] = defaultdict(lambda: ZERO)
    for e in rows:
        if e.voided_at is None:
            by_type[e.entry_type] += e.amount
    closing = opening + sum(by_type.values(), ZERO)
    return StatementTotals(opening=opening, by_type=dict(by_type), closing=closing, entries=rows)
