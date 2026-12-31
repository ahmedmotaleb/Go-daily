"""The one shape every report has: columns, rows, summaries, notes and filters."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy.orm import Session

from app.core.permissions import Permission
from app.core.time import local_day_bounds_utc
from app.models.user import User
from app.services import finance_common as fc
from app.services import fuel_efficiency

ColumnType = Literal["text", "number", "money", "date", "datetime", "minutes", "km"]


@dataclass(frozen=True)
class Column:
    key: str
    label: str
    type: ColumnType = "text"
    total: bool = False


@dataclass
class Table:
    columns: list[Column]
    rows: list[dict[str, Any]]

    def totals(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for c in self.columns:
            if not c.total:
                continue
            values: list[Any] = [r[c.key] for r in self.rows if r.get(c.key) is not None]
            if c.type == "money":
                out[c.key] = fc.money(sum((Decimal(v) for v in values), Decimal("0")))
            elif c.type == "km":
                out[c.key] = round(sum(float(v) for v in values), 2)
            else:
                out[c.key] = sum(values)
        return out


@dataclass
class ReportResult:
    table: Table
    summaries: list[tuple[str, Table]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


@dataclass
class Filters:
    date_from: date
    date_to: date
    vehicle_id: uuid.UUID | None = None
    driver_id: uuid.UUID | None = None
    operation_type_id: uuid.UUID | None = None
    route_id: uuid.UUID | None = None
    fuel_type_id: uuid.UUID | None = None
    category_id: uuid.UUID | None = None
    # Profit sharing.
    pool_id: uuid.UUID | None = None
    shareholder_id: uuid.UUID | None = None
    # Grouping for period-based reports (fuel efficiency).
    period: fuel_efficiency.Period = "week"
    # Who runs the report: rows outside their data permissions are left out.
    viewer: User | None = None

    @property
    def start(self) -> datetime:
        return local_day_bounds_utc(self.date_from)[0]

    @property
    def end(self) -> datetime:
        return local_day_bounds_utc(self.date_to)[1]


FilterName = Literal[
    "vehicle",
    "driver",
    "operation_type",
    "route",
    "fuel_type",
    "category",
    "period",
    "pool",
    "shareholder",
]


@dataclass(frozen=True)
class ReportDef:
    code: str
    title: str
    description: str
    permissions: tuple[Permission, ...]
    filters: tuple[FilterName, ...]
    build: Callable[[Session, Filters], ReportResult]
