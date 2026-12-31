"""One-time re-grade of past shifts graded before G1 (`python -m app.cli regrade-gps`)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta

import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app import cli
from app.core.geo import haversine_m
from app.core.time import local_today
from app.models.shift import Shift, ShiftStatus
from app.models.tracking import GpsPoint, PointQuality, ShiftTrackSummary
from app.services import tracking
from tests.factories import make_completed_shift, make_driver, make_vehicle

BASE = (30.0444, 31.2357)
V, J = PointQuality.VALID, PointQuality.IMPLAUSIBLE_SPEED


def _add(db: Session, shift: Shift, t: datetime, lat: float, quality: PointQuality) -> None:
    db.add(
        GpsPoint(
            shift_id=shift.id,
            driver_id=shift.driver_id,
            vehicle_id=shift.vehicle_id,
            client_point_id=uuid.uuid4(),
            recorded_at=t,
            received_at=t,
            latitude=lat,
            longitude=BASE[1],
            accuracy_m=8,
            source="GPS",
            quality=quality,
        )
    )


def _poisoned_shift(db: Session, days_ago: int = 5, real: int = 60) -> Shift:
    """A shift as the old ingest stored it: a wrong first fix kept as VALID, and
    the real track after it graded as impossible jumps until it became reachable."""
    shift = make_completed_shift(
        db, make_driver(db), make_vehicle(db), day=local_today() - timedelta(days=days_ago)
    )
    assert shift.started_at is not None
    t0 = shift.started_at
    _add(db, shift, t0 + timedelta(seconds=5), BASE[0] + 0.3, V)  # 33 km off
    for i in range(real):
        _add(db, shift, t0 + timedelta(seconds=15 + 10 * i), BASE[0] + 0.0009 * i, J)
    db.commit()
    tracking.store_track_summary(db, shift.id)
    db.commit()
    return shift


def _clean_shift(db: Session) -> Shift:
    shift = make_completed_shift(
        db, make_driver(db), make_vehicle(db), day=local_today() - timedelta(days=4)
    )
    assert shift.started_at is not None
    for i in range(20):
        _add(db, shift, shift.started_at + timedelta(seconds=10 * i), BASE[0] + 0.0009 * i, V)
    db.commit()
    tracking.store_track_summary(db, shift.id)
    db.commit()
    return shift


def _qualities(db: Session, shift: Shift) -> list[PointQuality]:
    return list(
        db.scalars(
            select(GpsPoint.quality)
            .where(GpsPoint.shift_id == shift.id)
            .order_by(GpsPoint.recorded_at)
        )
    )


def _stored_km(db: Session, shift: Shift) -> float:
    row = db.get(ShiftTrackSummary, shift.id, populate_existing=True)
    assert row is not None
    return row.distance_m / 1000


REAL_KM = haversine_m(BASE[0], BASE[1], BASE[0] + 0.0009 * 59, BASE[1]) / 1000


def test_dry_run_reports_the_change_and_writes_nothing(db: Session) -> None:
    poisoned = _poisoned_shift(db)
    clean = _clean_shift(db)
    before = _qualities(db, poisoned)

    report = tracking.regrade_shifts(db, dry_run=True)

    assert report.dry_run is True
    assert report.shifts_checked >= 2
    assert [c.shift_id for c in report.changed] == [poisoned.id]
    change = report.changed[0]
    assert (change.points_to_valid, change.points_to_jump) == (60, 1)
    assert change.km_before == pytest.approx(0, abs=0.001)
    assert change.km_after == pytest.approx(REAL_KM, abs=0.01)
    assert report.km_delta == pytest.approx(REAL_KM, abs=0.01)
    # Nothing was written.
    assert _qualities(db, poisoned) == before
    assert _stored_km(db, poisoned) == pytest.approx(0, abs=0.001)
    assert clean.id not in {c.shift_id for c in report.changed}


def test_the_real_run_regrades_and_rewrites_the_summary_once(db: Session) -> None:
    poisoned = _poisoned_shift(db)

    report = tracking.regrade_shifts(db, dry_run=False)

    assert [c.shift_id for c in report.changed] == [poisoned.id]
    assert _qualities(db, poisoned) == [J] + [V] * 60
    assert _stored_km(db, poisoned) == pytest.approx(REAL_KM, abs=0.01)
    # Safe to repeat: nothing left to change.
    again = tracking.regrade_shifts(db, dry_run=False)
    assert again.changed == []


def test_an_active_shift_is_regraded_without_a_stored_summary(db: Session) -> None:
    poisoned = _poisoned_shift(db)
    db.execute(delete(ShiftTrackSummary).where(ShiftTrackSummary.shift_id == poisoned.id))
    poisoned.status = ShiftStatus.ACTIVE
    poisoned.ended_at = None
    db.commit()

    tracking.regrade_shifts(db, dry_run=False)

    assert _qualities(db, poisoned) == [J] + [V] * 60
    assert db.get(ShiftTrackSummary, poisoned.id) is None


def test_cli_dry_run_prints_the_counts(
    db: Session, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    @contextmanager
    def _session() -> Iterator[Session]:
        yield db

    monkeypatch.setattr(cli, "SessionLocal", _session)
    poisoned = _poisoned_shift(db)

    assert cli.main(["regrade-gps", "--dry-run"]) == 0

    out = capsys.readouterr().out
    assert "DRY RUN" in out
    assert "shifts that would change: 1" in out
    assert "points that would count again: 60" in out
    assert "points that would become jumps: 1" in out
    assert f"+{REAL_KM:.2f} km" in out
    assert str(poisoned.id) in out
    assert _qualities(db, poisoned) == [V] + [J] * 60
