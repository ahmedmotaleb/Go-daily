"""Readiness checks for GPS ingestion: impossible points, ordering, distance on known routes."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.geo import haversine_m
from app.core.permissions import UserRole
from app.core.time import utcnow
from app.models.tracking import GpsPoint, PointQuality
from app.services.gps_grading import GradePoint, grade_speed
from app.services.track_analysis import TrackPoint, recorded_distance_m
from tests.factories import login_as, make_driver_account

DA = "/api/v1/driver"
BASE = (30.0444, 31.2357)  # Tahrir Square, Cairo


def _point(t: datetime, lat: float, lng: float, **kw: object) -> dict[str, object]:
    return {
        "client_point_id": str(uuid.uuid4()),
        "recorded_at": t.isoformat(),
        "latitude": lat,
        "longitude": lng,
        "accuracy_m": 8,
        "speed_mps": 10,
        "source": "GPS",
        **kw,
    }


def _upload(client: TestClient, h: dict[str, str], shift_id: str, points: list[Any]) -> Any:
    return client.post(
        f"{DA}/tracking/points",
        headers=h,
        json={"batch_id": str(uuid.uuid4()), "shift_id": shift_id, "points": points},
    )


def _shift(
    client: TestClient, db: Session, started: datetime
) -> tuple[dict[str, str], dict[str, str], dict[str, Any]]:
    driver, _, h, vehicle = make_driver_account(client, db)
    _, staff = login_as(client, db, UserRole.OPERATIONS)
    shift = client.post(
        "/api/v1/shifts",
        headers=staff,
        json={
            "driver_id": str(driver.id),
            "vehicle_id": str(vehicle.id),
            "start_now": True,
            "start_odometer_km": 50_000,
            "started_at": started.isoformat(),
        },
    ).json()
    return h, staff, shift


def test_null_island_point_is_never_stored_as_a_real_position(
    client: TestClient, db: Session
) -> None:
    t0 = utcnow() - timedelta(minutes=10)
    h, _, shift = _shift(client, db, t0)
    pts = [_point(t0 + timedelta(seconds=5), 0.0, 0.0)]
    pts += [
        _point(t0 + timedelta(seconds=15 + 10 * i), BASE[0] + 0.0005 * i, BASE[1]) for i in range(5)
    ]
    res = _upload(client, h, shift["id"], pts)
    assert res.status_code == 200, res.text
    stored = db.execute(
        select(GpsPoint.latitude, GpsPoint.longitude, GpsPoint.quality).where(
            GpsPoint.shift_id == shift["id"]
        )
    ).all()
    assert all(not (lat == 0 and lng == 0) for lat, lng, _ in stored)
    # The real points that follow are not poisoned by the (0, 0) fix.
    assert [q for *_, q in stored] == [PointQuality.VALID] * 5
    assert {r["reason"] for r in res.json()["rejected"]} == {"invalid_location"}


def test_out_of_order_and_duplicate_batches_give_the_same_track(
    client: TestClient, db: Session
) -> None:
    t0 = utcnow() - timedelta(minutes=20)
    h, staff, shift = _shift(client, db, t0)
    pts = [_point(t0 + timedelta(seconds=10 * i), BASE[0] + 0.0009 * i, BASE[1]) for i in range(60)]
    second, first = pts[30:], pts[:30]
    assert _upload(client, h, shift["id"], second).json()["accepted"] == 30
    assert _upload(client, h, shift["id"], first).json()["accepted"] == 30
    dup = _upload(client, h, shift["id"], first + second)
    assert dup.json()["accepted"] == 0 and dup.json()["duplicates"] == 60
    end = client.post(
        f"/api/v1/shifts/{shift['id']}/end",
        headers=staff,
        json={"end_odometer_km": 50_006, "ended_at": (t0 + timedelta(seconds=600)).isoformat()},
    )
    assert end.status_code == 200, end.text
    body = client.get(f"/api/v1/shifts/{shift['id']}/track", headers=staff).json()
    expected_km = haversine_m(BASE[0], BASE[1], BASE[0] + 0.0009 * 59, BASE[1]) / 1000
    assert abs(body["gps_distance_km"] - expected_km) < 0.01
    assert body["counts"]["VALID"] == 60


def test_points_timestamps_are_stored_in_utc(client: TestClient, db: Session) -> None:
    t0 = utcnow() - timedelta(minutes=5)
    h, _, shift = _shift(client, db, t0)
    cairo = t0.astimezone(UTC).replace(tzinfo=None)
    local = (cairo + timedelta(hours=2, seconds=30)).isoformat() + "+02:00"
    p = _point(t0, BASE[0], BASE[1])
    p["recorded_at"] = local
    assert _upload(client, h, shift["id"], [p]).json()["accepted"] == 1
    stored = db.scalar(select(GpsPoint.recorded_at).where(GpsPoint.shift_id == shift["id"]))
    assert stored is not None and stored.utcoffset() == timedelta(0)
    assert abs((stored - (t0 + timedelta(seconds=30))).total_seconds()) < 1e-3


def test_naive_timestamps_are_refused(client: TestClient, db: Session) -> None:
    t0 = utcnow() - timedelta(minutes=5)
    h, _, shift = _shift(client, db, t0)
    p = _point(t0, BASE[0], BASE[1])
    p["recorded_at"] = t0.replace(tzinfo=None).isoformat()
    assert _upload(client, h, shift["id"], [p]).status_code == 422


def test_known_route_distances() -> None:
    """Haversine on known city pairs and a known route (within 0.5 %)."""
    # Cairo (Tahrir) -> Alexandria (Raml station): ~179.5 km great-circle.
    d = haversine_m(30.0444, 31.2357, 31.2001, 29.9187) / 1000
    assert 178 < d < 181
    # One degree of latitude is ~111.2 km everywhere.
    assert abs(haversine_m(30.0, 31.0, 31.0, 31.0) / 1000 - 111.195) < 0.05
    # A 2 km square loop sampled every 10 s at 36 km/h (100 m per fix).
    t0 = datetime(2026, 3, 1, 8, 0, tzinfo=UTC)
    step_lat = 100 / 111_195
    step_lng = 100 / (111_195 * 0.86603)  # cos(30 deg)
    pts: list[TrackPoint] = []
    lat, lng = 30.0, 31.0
    moves = (
        [(step_lat, 0.0)] * 5
        + [(0.0, step_lng)] * 5
        + [(-step_lat, 0.0)] * 5
        + [(0.0, -step_lng)] * 5
    )
    pts.append(TrackPoint(t0, lat, lng))
    for i, (dl, dg) in enumerate(moves, start=1):
        lat, lng = lat + dl, lng + dg
        pts.append(TrackPoint(t0 + timedelta(seconds=10 * i), lat, lng))
    total = recorded_distance_m(pts, max_gap_seconds=300)
    assert abs(total - 2000) < 10
    # The same loop with a 10-minute hole in the middle: the leg across the hole is not counted.
    holed = pts[:10] + [
        TrackPoint(p.recorded_at + timedelta(minutes=10), p.latitude, p.longitude) for p in pts[10:]
    ]
    assert abs(recorded_distance_m(holed, max_gap_seconds=300) - 1900) < 10


def _qualities(db: Session, shift_id: str) -> list[PointQuality]:
    return list(
        db.scalars(
            select(GpsPoint.quality)
            .where(GpsPoint.shift_id == shift_id)
            .order_by(GpsPoint.recorded_at)
        ).all()
    )


def _real(t0: datetime, n: int, start: int = 0) -> list[dict[str, object]]:
    return [
        _point(
            t0 + timedelta(seconds=15 + 10 * (start + i)), BASE[0] + 0.0009 * (start + i), BASE[1]
        )
        for i in range(n)
    ]


def _real_km(n: int) -> float:
    return haversine_m(BASE[0], BASE[1], BASE[0] + 0.0009 * (n - 1), BASE[1]) / 1000


def _end(client: TestClient, staff: dict[str, str], shift_id: str, at: datetime) -> None:
    res = client.post(
        f"/api/v1/shifts/{shift_id}/end",
        headers=staff,
        json={"end_odometer_km": 50_006, "ended_at": at.isoformat()},
    )
    assert res.status_code == 200, res.text


def test_a_wrong_first_fix_does_not_erase_the_shift_distance(
    client: TestClient, db: Session
) -> None:
    """G1: one wrong first fix (33 km off, claimed 8 m accuracy) used to turn the
    following real points into "impossible jumps" and the shift read 0.8 km."""
    t0 = utcnow() - timedelta(minutes=20)
    h, staff, shift = _shift(client, db, t0)
    outlier = _point(t0 + timedelta(seconds=5), BASE[0] + 0.3, BASE[1])
    assert _upload(client, h, shift["id"], [outlier]).json()["accepted"] == 1
    assert _upload(client, h, shift["id"], _real(t0, 60)).json()["accepted"] == 60
    assert (
        _qualities(db, shift["id"]) == [PointQuality.IMPLAUSIBLE_SPEED] + [PointQuality.VALID] * 60
    )
    _end(client, staff, shift["id"], t0 + timedelta(seconds=700))
    body = client.get(f"/api/v1/shifts/{shift['id']}/track", headers=staff).json()
    assert abs(body["gps_distance_km"] - _real_km(60)) < 0.01


def test_arrival_order_does_not_change_the_grading(client: TestClient, db: Session) -> None:
    t0 = utcnow() - timedelta(minutes=20)
    h, _, shift = _shift(client, db, t0)
    # The real track arrives first; the earlier wrong fix arrives last.
    assert _upload(client, h, shift["id"], _real(t0, 30)).json()["accepted"] == 30
    outlier = _point(t0 + timedelta(seconds=5), BASE[0] + 0.3, BASE[1])
    assert _upload(client, h, shift["id"], [outlier]).json()["accepted"] == 1
    assert (
        _qualities(db, shift["id"]) == [PointQuality.IMPLAUSIBLE_SPEED] + [PointQuality.VALID] * 30
    )


def test_a_late_batch_that_regrades_points_rewrites_the_stored_summary(
    client: TestClient, db: Session
) -> None:
    t0 = utcnow() - timedelta(minutes=20)
    h, staff, shift = _shift(client, db, t0)
    outlier = _point(t0 + timedelta(seconds=5), BASE[0] + 0.3, BASE[1])
    # Only two real points so far: not yet enough to overrule the first fix.
    _upload(client, h, shift["id"], [outlier, *_real(t0, 2)])
    _end(client, staff, shift["id"], t0 + timedelta(seconds=700))
    before = client.get(f"/api/v1/shifts/{shift['id']}/track", headers=staff).json()
    assert before["gps_distance_km"] == 0
    # The phone's queued points arrive after the shift ended.
    assert _upload(client, h, shift["id"], _real(t0, 38, start=2)).json()["accepted"] == 38
    assert (
        _qualities(db, shift["id"]) == [PointQuality.IMPLAUSIBLE_SPEED] + [PointQuality.VALID] * 40
    )
    after = client.get(f"/api/v1/shifts/{shift['id']}/track", headers=staff).json()
    assert abs(after["gps_distance_km"] - _real_km(40)) < 0.01


def test_the_live_position_follows_the_regraded_track(client: TestClient, db: Session) -> None:
    t0 = utcnow() - timedelta(minutes=20)
    h, staff, shift = _shift(client, db, t0)
    real = _real(t0, 6)
    outlier = _point(t0 + timedelta(seconds=5), BASE[0] + 0.3, BASE[1])
    _upload(client, h, shift["id"], [outlier])
    _upload(client, h, shift["id"], real[4:])  # newest real points: still "jumps"
    _upload(client, h, shift["id"], real[:4])  # the middle arrives last and confirms them
    assert (
        _qualities(db, shift["id"]) == [PointQuality.IMPLAUSIBLE_SPEED] + [PointQuality.VALID] * 6
    )
    live = client.get("/api/v1/tracking/live", headers=staff).json()
    mine = next(x for x in live if x["shift_id"] == shift["id"])
    assert (mine["latitude"], mine["longitude"]) == (real[-1]["latitude"], real[-1]["longitude"])


def test_batch_by_batch_grades_equal_a_full_replay(client: TestClient, db: Session) -> None:
    """The ingest fast path (resume after the last VALID point) must store the
    same grades as grading the whole shift at once."""
    t0 = utcnow() - timedelta(minutes=30)
    h, _, shift = _shift(client, db, t0)
    pts = _real(t0, 80)
    for i in (0, 7, 8, 30, 55, 56, 57):  # wrong fixes, alone and in small clusters
        pts[i] = {**pts[i], "latitude": BASE[0] + 0.3}
    for k in range(0, 80, 10):
        assert _upload(client, h, shift["id"], pts[k : k + 10]).status_code == 200
    rows = db.execute(
        select(GpsPoint.recorded_at, GpsPoint.latitude, GpsPoint.longitude, GpsPoint.quality)
        .where(GpsPoint.shift_id == shift["id"])
        .order_by(GpsPoint.recorded_at, GpsPoint.id)
    ).all()
    full = grade_speed(
        [GradePoint(r.recorded_at, r.latitude, r.longitude) for r in rows],
        max_speed_kmh=200,
        confirm_points=3,
    )
    assert [r.quality is PointQuality.VALID for r in rows] == full
    # The real track won; every wrong fix is a jump.
    assert [r.quality for r in rows].count(PointQuality.IMPLAUSIBLE_SPEED) == 7
