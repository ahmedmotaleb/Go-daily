"""Per-shift GPS summaries computed in SQL and stored (performance work).

The SQL path and the stored rows must give exactly what the Python track
analysis gives from the raw points.
"""

from __future__ import annotations

import random
import uuid
from dataclasses import asdict
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.time import local_today, utcnow
from app.models.shift import Shift
from app.models.tracking import GpsPoint, PointQuality, ShiftTrackSummary
from app.services import tracking
from app.services.odometer_reconciliation import reconcile, reconcile_stats
from app.services.track_analysis import TrackPoint, find_gaps, gap_seconds, summarize
from tests.factories import make_completed_shift, make_driver, make_driver_account, make_vehicle
from tests.test_tracking import BASE, DA, _point, _start, _upload


def _insert_points(db: Session, shift: Shift, n: int, seed: int) -> list[TrackPoint]:
    """Random walk with some long gaps and some non-VALID points; returns the VALID ones."""
    rng = random.Random(seed)  # noqa: S311 - test data, not security
    assert shift.started_at is not None
    t = shift.started_at + timedelta(seconds=rng.randint(0, 900))
    lat, lng = BASE
    valid: list[TrackPoint] = []
    for _ in range(n):
        t += timedelta(seconds=rng.choice([5, 10, 30, 299, 300, 301, 900]), microseconds=7)
        lat += (rng.random() - 0.5) * 0.004
        lng += (rng.random() - 0.5) * 0.004
        quality = rng.choice([PointQuality.VALID] * 5 + [PointQuality.LOW_ACCURACY])
        db.add(
            GpsPoint(
                shift_id=shift.id,
                driver_id=shift.driver_id,
                vehicle_id=shift.vehicle_id,
                client_point_id=uuid.uuid4(),
                recorded_at=t,
                received_at=t,
                latitude=lat,
                longitude=lng,
                source="GPS",
                quality=quality,
            )
        )
        if quality is PointQuality.VALID:
            valid.append(TrackPoint(t, lat, lng))
    db.commit()
    return valid


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_sql_summary_matches_python_analysis(db: Session, seed: int) -> None:
    shift = make_completed_shift(
        db,
        make_driver(db),
        make_vehicle(db),
        day=local_today() - timedelta(days=2),
        minutes=600,
        end_odometer_km=1_090,
    )
    valid = _insert_points(db, shift, 120, seed)
    gap = get_settings().gps_gap_seconds
    expected = summarize(valid, max_gap_seconds=gap)

    got = tracking.track_stats(db, [shift.id], max_gap_seconds=gap)[shift.id]
    assert got.points == expected.points
    assert got.first_at == expected.first_at and got.last_at == expected.last_at
    assert got.inner_gap_seconds == expected.inner_gap_seconds
    assert got.distance_m == pytest.approx(expected.distance_m, rel=1e-9)

    assert shift.started_at is not None and shift.ended_at is not None
    window = {"window_start": shift.started_at, "window_end": shift.ended_at}
    assert gap_seconds(got, max_gap_seconds=gap, **window) == sum(
        g.seconds for g in find_gaps(valid, max_gap_seconds=gap, **window)
    )
    settings = get_settings()
    assert asdict(reconcile_stats(shift, got, settings)) == asdict(
        reconcile(shift, valid, settings)
    )
    # A stored summary gives the same figures.
    tracking.store_track_summary(db, shift.id)
    assert tracking.track_stats(db, [shift.id], max_gap_seconds=gap)[shift.id] == got


def test_shift_without_points_has_an_empty_summary(db: Session) -> None:
    shift = make_completed_shift(db, make_driver(db), make_vehicle(db), day=local_today())
    got = tracking.track_stats(db, [shift.id], max_gap_seconds=300)[shift.id]
    assert (got.points, got.distance_m, got.first_at) == (0, 0.0, None)
    assert tracking.gps_distance_km(db, [shift.id]) == {shift.id: 0.0}


def test_ending_a_shift_stores_its_summary_and_late_batches_update_it(
    client: TestClient, db: Session
) -> None:
    _, _, h, vehicle = make_driver_account(client, db)
    shift = _start(client, h, vehicle.id)
    sid = uuid.UUID(shift["id"])
    t0 = utcnow()
    first = [
        _point(t0, BASE[0], BASE[1]),
        _point(t0 + timedelta(seconds=10), BASE[0] + 0.0009, BASE[1]),
    ]
    assert _upload(client, h, shift["id"], first).json()["accepted"] == 2
    # Still active: nothing is stored yet.
    assert db.get(ShiftTrackSummary, sid) is None

    res = client.post(f"{DA}/shifts/{shift['id']}/end", headers=h, json={"end_odometer_km": 50_010})
    assert res.status_code == 200, res.text
    stored = db.scalars(select(ShiftTrackSummary).where(ShiftTrackSummary.shift_id == sid)).one()
    assert stored.points == 2
    assert stored.distance_m == pytest.approx(100, rel=0.01)

    late = [_point(t0 + timedelta(seconds=20), BASE[0] + 0.0018, BASE[1])]
    assert _upload(client, h, shift["id"], late).json()["accepted"] == 1
    db.expire_all()
    stored = db.scalars(select(ShiftTrackSummary).where(ShiftTrackSummary.shift_id == sid)).one()
    assert stored.points == 3
    assert stored.distance_m == pytest.approx(200, rel=0.01)
    assert tracking.gps_distance_km(db, [sid])[sid] == pytest.approx(0.2, rel=0.01)


def test_pruning_raw_points_keeps_the_shift_figures(db: Session) -> None:
    shift = make_completed_shift(
        db, make_driver(db), make_vehicle(db), day=local_today() - timedelta(days=400)
    )
    _insert_points(db, shift, 40, seed=7)
    before = tracking.gps_distance_km(db, [shift.id])[shift.id]
    assert before > 0
    assert tracking.prune_old_points(db, older_than_days=180) > 0
    assert db.scalar(select(GpsPoint.id).where(GpsPoint.shift_id == shift.id)) is None
    assert tracking.gps_distance_km(db, [shift.id])[shift.id] == pytest.approx(before)


def test_backfill_stores_missing_summaries(db: Session) -> None:
    shift = make_completed_shift(
        db, make_driver(db), make_vehicle(db), day=local_today() - timedelta(days=3)
    )
    _insert_points(db, shift, 30, seed=11)
    assert tracking.refresh_track_summaries(db) >= 1
    assert db.get(ShiftTrackSummary, shift.id) is not None
    # Nothing left to do on a second run.
    assert tracking.refresh_track_summaries(db) == 0


def _mark_stale(db: Session, shift_id: uuid.UUID) -> None:
    """Pretend the stored row was computed under another GPS_GAP_SECONDS."""
    row = db.get(ShiftTrackSummary, shift_id)
    assert row is not None
    row.max_gap_seconds = get_settings().gps_gap_seconds + 1
    row.distance_m = 123.0
    db.commit()


def test_backfill_rewrites_a_summary_stored_under_another_gap(db: Session) -> None:
    shift = make_completed_shift(
        db, make_driver(db), make_vehicle(db), day=local_today() - timedelta(days=3)
    )
    _insert_points(db, shift, 30, seed=13)
    gap = get_settings().gps_gap_seconds
    expected = tracking.track_stats(db, [shift.id], max_gap_seconds=gap)[shift.id]
    tracking.store_track_summary(db, shift.id)
    _mark_stale(db, shift.id)

    assert tracking.refresh_track_summaries(db) >= 1
    db.expire_all()
    row = db.get(ShiftTrackSummary, shift.id)
    assert row is not None and row.max_gap_seconds == gap
    assert row.distance_m == pytest.approx(expected.distance_m)
    assert tracking.refresh_track_summaries(db) == 0


def test_pruning_rewrites_a_stale_summary_before_deleting_points(db: Session) -> None:
    shift = make_completed_shift(
        db, make_driver(db), make_vehicle(db), day=local_today() - timedelta(days=400)
    )
    _insert_points(db, shift, 40, seed=17)
    before = tracking.gps_distance_km(db, [shift.id])[shift.id]
    tracking.store_track_summary(db, shift.id)
    _mark_stale(db, shift.id)

    assert tracking.prune_old_points(db, older_than_days=180) > 0
    db.expire_all()
    # Read with the current threshold: the figures survived the pruning.
    assert tracking.gps_distance_km(db, [shift.id])[shift.id] == pytest.approx(before)


def test_a_stale_summary_without_points_is_never_overwritten_with_zeros(db: Session) -> None:
    shift = make_completed_shift(
        db, make_driver(db), make_vehicle(db), day=local_today() - timedelta(days=3)
    )
    _insert_points(db, shift, 20, seed=19)
    tracking.store_track_summary(db, shift.id)
    _mark_stale(db, shift.id)
    db.execute(delete(GpsPoint).where(GpsPoint.shift_id == shift.id))
    db.commit()

    tracking.refresh_track_summaries(db)
    tracking.prune_old_points(db, older_than_days=1)
    db.expire_all()
    row = db.get(ShiftTrackSummary, shift.id)
    assert row is not None and row.distance_m == 123.0
