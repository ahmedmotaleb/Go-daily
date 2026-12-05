"""GPS ingestion and tracking queries."""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import any_, bindparam, delete, func, select, text, tuple_, update
from sqlalchemy.dialects.postgresql import ARRAY, insert
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import NotFoundError, ValidationFailed
from app.core.geo import EARTH_RADIUS_M, haversine_m
from app.core.time import utcnow
from app.models.driver import Driver
from app.models.shift import OperationSession, SessionStatus, Shift, ShiftStatus
from app.models.tracking import (
    GpsPoint,
    GpsUploadBatch,
    PointQuality,
    ShiftTrackSummary,
    TrackingEvent,
    VehicleLatestPosition,
)
from app.schemas.tracking import (
    DriverTrackingStatus,
    GapOut,
    GpsQualityOut,
    LivePosition,
    OdometerReconciliationOut,
    PointBatchIn,
    PointBatchResult,
    RejectedPoint,
    ShiftTrackOut,
    StopOut,
    TimelineItem,
    TrackingEventsIn,
    TrackingEventsResult,
    TrackingState,
    TrackPointOut,
)
from app.services import gps_quality, odometer_reconciliation, route_events, school_runs
from app.services.gps_grading import GradePoint, grade_after
from app.services.track_analysis import (
    TrackPoint,
    TrackStats,
    find_gaps,
    find_stops,
    recorded_distance_m,
)

WINDOW_TOLERANCE = timedelta(minutes=2)
EVENT_LABELS_AR = {
    "TRACKING_STARTED": "بدء التتبع على الجهاز",
    "TRACKING_STOPPED": "إيقاف التتبع على الجهاز",
    "PERMISSION_GRANTED": "تم منح إذن الموقع",
    "PERMISSION_DENIED": "رفض إذن الموقع",
    "BACKGROUND_PERMISSION_DENIED": "رفض إذن الموقع في الخلفية",
    "LOCATION_DISABLED": "خدمة الموقع مغلقة",
    "LOCATION_ENABLED": "تم تشغيل خدمة الموقع",
    "GPS_SIGNAL_LOST": "فقد إشارة GPS",
    "GPS_SIGNAL_RESTORED": "عودة إشارة GPS",
    "BATTERY_OPTIMIZATION_ENABLED": "تحسين البطارية مفعل",
    "SERVICE_RESTARTED": "إعادة تشغيل خدمة التتبع",
    "OFFLINE_QUEUE_BACKLOG": "نقاط بانتظار الإرسال",
}


def _own_tracked_shift(
    db: Session, driver: Driver, shift_id: uuid.UUID, *, lock: bool = False
) -> Shift:
    if lock:
        # FOR NO KEY UPDATE: batches of one shift run one at a time (re-grading
        # rewrites earlier points), and ending the shift (FOR UPDATE) waits for
        # a batch and vice versa, so the stored track summary always includes
        # it. Foreign-key checks (FOR KEY SHARE) on the shift are not blocked.
        shift = db.scalar(
            select(Shift)
            .where(Shift.id == shift_id)
            .with_for_update(key_share=True, of=Shift)
            .execution_options(populate_existing=True)
        )
    else:
        shift = db.get(Shift, shift_id)
    if shift is None or shift.driver_id != driver.id:
        raise NotFoundError("الوردية غير موجودة")
    if shift.started_at is None:
        raise ValidationFailed("الوردية لم تبدأ", code="shift_not_started")
    return shift


def _quality(point: Any, prev: tuple[datetime, float, float] | None) -> PointQuality:
    settings = get_settings()
    if point.is_mock:
        return PointQuality.MOCK
    if point.accuracy_m is not None and point.accuracy_m > settings.gps_max_accuracy_m:
        return PointQuality.LOW_ACCURACY
    if prev is not None:
        seconds = (point.recorded_at - prev[0]).total_seconds()
        if seconds > 0:
            dist = haversine_m(prev[1], prev[2], point.latitude, point.longitude)
            if dist / seconds * 3.6 > settings.gps_max_speed_kmh:
                return PointQuality.IMPLAUSIBLE_SPEED
    return PointQuality.VALID


@dataclass
class _Partition:
    rejected: list[RejectedPoint] = field(default_factory=list)
    candidates: list[Any] = field(default_factory=list)
    # Times only: locations from outside the shift are never kept.
    outside_times: list[datetime] = field(default_factory=list)
    future_seconds: list[int] = field(default_factory=list)


def _partition(
    data: PointBatchIn, window_start: datetime, window_end: datetime, now: datetime
) -> _Partition:
    """Split points into rejected ((0, 0) / future / outside the shift) and storable candidates."""
    out = _Partition()
    for p in data.points:
        if p.latitude == 0 and p.longitude == 0:
            # "Null island": a receiver's placeholder, never a real position. Stored
            # as VALID it would also mark every real point after it as a jump.
            out.rejected.append(
                RejectedPoint(client_point_id=p.client_point_id, reason="invalid_location")
            )
        elif p.recorded_at > now + WINDOW_TOLERANCE:
            out.rejected.append(
                RejectedPoint(client_point_id=p.client_point_id, reason="future_timestamp")
            )
            out.future_seconds.append(int((p.recorded_at - now).total_seconds()))
        elif not (window_start <= p.recorded_at <= window_end):
            # Never store locations from outside the work shift.
            out.rejected.append(
                RejectedPoint(client_point_id=p.client_point_id, reason="outside_shift")
            )
            out.outside_times.append(p.recorded_at)
        else:
            out.candidates.append(p)
    out.candidates.sort(key=lambda p: p.recorded_at)
    return out


def _refresh_derived(db: Session, shift_id: uuid.UUID, inserted_rows: list[dict[str, Any]]) -> None:
    """Re-run geofence detection (and school-run evaluation) for affected sessions."""
    if not inserted_rows:
        return
    affected = route_events.sessions_for_points(
        db,
        shift_id,
        min(r["recorded_at"] for r in inserted_rows),
        max(r["recorded_at"] for r in inserted_rows),
    )
    route_events.detect_safely(db, affected)
    for session_id in affected:
        session = db.get(OperationSession, session_id)
        if session is not None and session.ended_at is not None:
            school_runs.on_session_closed(db, session)


def ingest_points(db: Session, *, driver: Driver, data: PointBatchIn) -> PointBatchResult:
    existing = db.scalar(
        select(GpsUploadBatch).where(
            GpsUploadBatch.driver_id == driver.id, GpsUploadBatch.client_batch_id == data.batch_id
        )
    )
    if existing is not None:
        return PointBatchResult(
            batch_id=data.batch_id,
            accepted=existing.accepted,
            duplicates=existing.duplicates,
            rejected=[],
            replayed=True,
        )

    shift = _own_tracked_shift(db, driver, data.shift_id, lock=True)
    assert shift.started_at is not None  # noqa: S101
    now = utcnow()
    window_start = shift.started_at - WINDOW_TOLERANCE
    window_end = (shift.ended_at or now) + WINDOW_TOLERANCE

    part = _partition(data, window_start, window_end, now)
    rejected, candidates = part.rejected, part.candidates

    prev: tuple[datetime, float, float] | None = None
    if candidates:
        last_valid = db.execute(
            select(GpsPoint.recorded_at, GpsPoint.latitude, GpsPoint.longitude)
            .where(
                GpsPoint.shift_id == shift.id,
                GpsPoint.quality == PointQuality.VALID,
                GpsPoint.recorded_at < candidates[0].recorded_at,
            )
            .order_by(GpsPoint.recorded_at.desc())
            .limit(1)
        ).first()
        if last_valid is not None:
            prev = (last_valid[0], last_valid[1], last_valid[2])

    rows: list[dict[str, Any]] = []
    for p in candidates:
        quality = _quality(p, prev)
        if quality is PointQuality.VALID:
            prev = (p.recorded_at, p.latitude, p.longitude)
        rows.append(
            {
                "id": uuid.uuid4(),
                "shift_id": shift.id,
                "driver_id": driver.id,
                "vehicle_id": shift.vehicle_id,
                "client_point_id": p.client_point_id,
                "batch_id": data.batch_id,
                "recorded_at": p.recorded_at,
                "received_at": now,
                "latitude": p.latitude,
                "longitude": p.longitude,
                "accuracy_m": p.accuracy_m,
                "speed_mps": p.speed_mps,
                "heading_deg": p.heading_deg,
                "altitude_m": p.altitude_m,
                "source": p.source,
                "is_mock": p.is_mock,
                "quality": quality,
            }
        )

    inserted_ids: set[uuid.UUID] = set()
    if rows:
        result = db.execute(
            insert(GpsPoint)
            .values(rows)
            .on_conflict_do_nothing(index_elements=["shift_id", "client_point_id"])
            .returning(GpsPoint.id)
        )
        inserted_ids = {r[0] for r in result}

    regraded = _regrade(db, shift.id, inserted_ids) if inserted_ids else {}
    for r in rows:
        if r["id"] in regraded:
            r["quality"] = regraded[r["id"]][1]
    _refresh_derived(
        db,
        shift.id,
        [r for r in rows if r["id"] in inserted_ids]
        + [{"recorded_at": at} for at, _ in regraded.values()],
    )
    if (inserted_ids or regraded) and shift.status is not ShiftStatus.ACTIVE:
        # A late batch for an ended shift: keep its stored summary exact.
        store_track_summary(db, shift.id)
    if regraded:
        _refresh_latest_after_regrade(db, shift.id)

    newest = next(
        (
            r
            for r in reversed(rows)
            if r["id"] in inserted_ids
            and r["quality"] in (PointQuality.VALID, PointQuality.LOW_ACCURACY)
        ),
        None,
    )
    if newest is not None:
        _update_latest(db, newest)

    accepted = len(inserted_ids)
    batch = GpsUploadBatch(
        driver_id=driver.id,
        shift_id=shift.id,
        client_batch_id=data.batch_id,
        point_count=len(data.points),
        accepted=accepted,
        duplicates=len(rows) - accepted,
        rejected=len(rejected),
        app_version=data.device.app_version if data.device else None,
        battery_level=data.device.battery_level if data.device else None,
        pending_points=data.device.pending_points if data.device else None,
        device_time=data.device.device_time if data.device else None,
        first_recorded_at=candidates[0].recorded_at if candidates else None,
        last_recorded_at=candidates[-1].recorded_at if candidates else None,
        rejected_outside_shift=len(part.outside_times),
        outside_shift_first_at=min(part.outside_times, default=None),
        outside_shift_last_at=max(part.outside_times, default=None),
        rejected_future=len(part.future_seconds),
        future_max_seconds=max(part.future_seconds, default=None),
    )
    db.add(batch)
    db.commit()
    return PointBatchResult(
        batch_id=data.batch_id,
        accepted=accepted,
        duplicates=len(rows) - accepted,
        rejected=rejected,
    )


_GRADED = (PointQuality.VALID, PointQuality.IMPLAUSIBLE_SPEED)


def _regrade(
    db: Session, shift_id: uuid.UUID, inserted: set[uuid.UUID]
) -> dict[uuid.UUID, tuple[datetime, PointQuality]]:
    """Grade the shift's speed-checked points again, as one time-ordered track.

    Only VALID and IMPLAUSIBLE_SPEED points take part (mock and low-accuracy
    points never anchor the speed check). Returns the points whose grade
    changed, already updated: {id: (recorded_at, new quality)}.

    The usual batch only adds points after everything stored. Then grading
    resumes from the last stored VALID point (the VALID points are exactly the
    current segment), so a long shift is not read again on every batch;
    `grade_after` gives the same grades as a full replay. A batch that fills
    in earlier times replays the whole shift.
    """
    s = get_settings()
    graded = GpsPoint.quality.in_(_GRADED)
    new_first = db.scalar(
        select(func.min(GpsPoint.recorded_at)).where(GpsPoint.id.in_(inserted), graded)
    )
    if new_first is None:
        return {}
    stored = (GpsPoint.shift_id == shift_id) & graded & GpsPoint.id.not_in(inserted)
    appended = not db.scalar(
        select(GpsPoint.id).where(stored, GpsPoint.recorded_at >= new_first).limit(1)
    )
    cols = (GpsPoint.id, GpsPoint.recorded_at, GpsPoint.latitude, GpsPoint.longitude)
    anchor = None
    anchor_len = 0
    window = select(*cols, GpsPoint.quality).where(GpsPoint.shift_id == shift_id, graded)
    if appended:
        anchor = db.execute(
            select(*cols)
            .where(stored, GpsPoint.quality == PointQuality.VALID)
            .order_by(GpsPoint.recorded_at.desc(), GpsPoint.id.desc())
            .limit(1)
        ).first()
        if anchor is not None:
            window = window.where(
                tuple_(GpsPoint.recorded_at, GpsPoint.id) > tuple_(anchor.recorded_at, anchor.id)
            )
    rows = db.execute(window.order_by(GpsPoint.recorded_at, GpsPoint.id)).all()
    if anchor is not None:
        # A run inside the window has at most len(rows) points, so the segment
        # only needs counting up to len(rows) + 1: same decisions, no full scan.
        capped = (
            select(GpsPoint.id)
            .where(stored, GpsPoint.quality == PointQuality.VALID)
            .limit(len(rows) + 1)
            .subquery()
        )
        anchor_len = db.scalar(select(func.count()).select_from(capped)) or 0
    grades, prefix_demoted = grade_after(
        GradePoint(anchor.recorded_at, anchor.latitude, anchor.longitude) if anchor else None,
        anchor_len,
        [GradePoint(r.recorded_at, r.latitude, r.longitude) for r in rows],
        max_speed_kmh=s.gps_max_speed_kmh,
        confirm_points=s.gps_jump_confirm_points,
    )
    changed: dict[uuid.UUID, tuple[datetime, PointQuality]] = {}
    for r, ok in zip(rows, grades, strict=True):
        quality = PointQuality.VALID if ok else PointQuality.IMPLAUSIBLE_SPEED
        if quality is not r.quality:
            changed[r.id] = (r.recorded_at, quality)
    for quality in _GRADED:
        ids = [i for i, (_, q) in changed.items() if q is quality]
        if ids:
            db.execute(update(GpsPoint).where(GpsPoint.id.in_(ids)).values(quality=quality))
    if prefix_demoted and anchor is not None:
        # The stored segment was overruled by the new run: it becomes jumps.
        demoted = db.execute(
            update(GpsPoint)
            .where(
                stored,
                GpsPoint.quality == PointQuality.VALID,
                tuple_(GpsPoint.recorded_at, GpsPoint.id) <= tuple_(anchor.recorded_at, anchor.id),
            )
            .values(quality=PointQuality.IMPLAUSIBLE_SPEED)
            .returning(GpsPoint.id, GpsPoint.recorded_at)
        ).all()
        for d in demoted:
            changed[d.id] = (d.recorded_at, PointQuality.IMPLAUSIBLE_SPEED)
    return changed


def _refresh_latest_after_regrade(db: Session, shift_id: uuid.UUID) -> None:
    """Keep the vehicle's latest position on a point that counts after re-grading.

    A point just graded as a jump stops being the latest position; points that
    just became VALID can be newer than the current one.
    """
    latest = db.scalar(
        select(VehicleLatestPosition).where(VehicleLatestPosition.shift_id == shift_id)
    )
    if latest is not None:
        quality = db.scalar(select(GpsPoint.quality).where(GpsPoint.id == latest.point_id))
        if quality is PointQuality.IMPLAUSIBLE_SPEED:
            db.delete(latest)
            db.flush()
    newest = db.execute(
        select(GpsPoint)
        .where(
            GpsPoint.shift_id == shift_id,
            GpsPoint.quality.in_([PointQuality.VALID, PointQuality.LOW_ACCURACY]),
        )
        .order_by(GpsPoint.recorded_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    if newest is not None:
        # Upsert: only moves the position forward in time, as for any batch.
        _update_latest(
            db,
            {
                "vehicle_id": newest.vehicle_id,
                "shift_id": newest.shift_id,
                "driver_id": newest.driver_id,
                "id": newest.id,
                "recorded_at": newest.recorded_at,
                "received_at": newest.received_at,
                "latitude": newest.latitude,
                "longitude": newest.longitude,
                "accuracy_m": newest.accuracy_m,
                "speed_mps": newest.speed_mps,
                "heading_deg": newest.heading_deg,
            },
        )


def _update_latest(db: Session, row: dict[str, Any]) -> None:
    values = {
        "vehicle_id": row["vehicle_id"],
        "shift_id": row["shift_id"],
        "driver_id": row["driver_id"],
        "point_id": row["id"],
        "recorded_at": row["recorded_at"],
        "received_at": row["received_at"],
        "latitude": row["latitude"],
        "longitude": row["longitude"],
        "accuracy_m": row["accuracy_m"],
        "speed_mps": row["speed_mps"],
        "heading_deg": row["heading_deg"],
    }
    stmt = insert(VehicleLatestPosition).values(values)
    db.execute(
        stmt.on_conflict_do_update(
            index_elements=["vehicle_id"],
            set_={k: stmt.excluded[k] for k in values if k != "vehicle_id"},
            where=VehicleLatestPosition.recorded_at < stmt.excluded.recorded_at,
        )
    )


def record_events(db: Session, *, driver: Driver, data: TrackingEventsIn) -> TrackingEventsResult:
    rows = []
    for e in data.events:
        if e.shift_id is not None:
            _own_tracked_shift(db, driver, e.shift_id)
        rows.append(
            {
                "id": uuid.uuid4(),
                "driver_id": driver.id,
                "shift_id": e.shift_id,
                "client_event_id": e.client_event_id,
                "event_type": e.event_type,
                "occurred_at": e.occurred_at,
                "details": e.details,
            }
        )
    result = db.execute(
        insert(TrackingEvent)
        .values(rows)
        .on_conflict_do_nothing(index_elements=["driver_id", "client_event_id"])
        .returning(TrackingEvent.id)
    )
    accepted = len(list(result))
    db.commit()
    return TrackingEventsResult(accepted=accepted, duplicates=len(rows) - accepted)


def tracking_state(last_received: datetime | None, *, in_shift: bool) -> TrackingState:
    if not in_shift:
        return "NOT_IN_SHIFT"
    if last_received is None:
        return "OFFLINE"
    settings = get_settings()
    age = (utcnow() - last_received).total_seconds()
    if age <= settings.tracking_online_seconds:
        return "ONLINE"
    if age <= settings.tracking_stale_seconds:
        return "STALE"
    return "OFFLINE"


def driver_status(db: Session, *, driver: Driver) -> DriverTrackingStatus:
    shift = db.scalar(
        select(Shift).where(Shift.driver_id == driver.id, Shift.status == ShiftStatus.ACTIVE)
    )
    last_point = (
        db.execute(
            select(GpsPoint.recorded_at, GpsPoint.received_at)
            .where(GpsPoint.shift_id == shift.id)
            .order_by(GpsPoint.received_at.desc())
            .limit(1)
        ).first()
        if shift
        else None
    )
    last_event = db.scalar(
        select(TrackingEvent)
        .where(TrackingEvent.driver_id == driver.id)
        .order_by(TrackingEvent.occurred_at.desc())
        .limit(1)
    )
    return DriverTrackingStatus(
        shift_id=shift.id if shift else None,
        state=tracking_state(last_point[1] if last_point else None, in_shift=shift is not None),
        last_point_recorded_at=last_point[0] if last_point else None,
        last_point_received_at=last_point[1] if last_point else None,
        last_event=last_event.event_type if last_event else None,
        last_event_at=last_event.occurred_at if last_event else None,
    )


def live_positions(db: Session) -> list[LivePosition]:
    shifts = db.scalars(select(Shift).where(Shift.status == ShiftStatus.ACTIVE)).all()
    latest = {
        p.vehicle_id: p
        for p in db.scalars(
            select(VehicleLatestPosition).where(
                VehicleLatestPosition.vehicle_id.in_([s.vehicle_id for s in shifts])
            )
        ).all()
    }
    last_events: dict[uuid.UUID, TrackingEvent] = {}
    if shifts:
        for ev in db.scalars(
            select(TrackingEvent)
            .where(TrackingEvent.shift_id.in_([s.id for s in shifts]))
            .order_by(TrackingEvent.occurred_at)
        ).all():
            if ev.shift_id is not None:
                last_events[ev.shift_id] = ev
    out = []
    for s in shifts:
        pos = latest.get(s.vehicle_id)
        if pos is not None and pos.shift_id != s.id:
            pos = None  # position belongs to an earlier shift
        session = next((x for x in s.sessions if x.status is SessionStatus.ACTIVE), None)
        last_ev = last_events.get(s.id)
        out.append(
            LivePosition(
                vehicle_id=s.vehicle_id,
                vehicle_code=s.vehicle.internal_code,
                plate_number=s.vehicle.plate_number,
                driver_id=s.driver_id,
                driver_name=s.driver.full_name,
                shift_id=s.id,
                state=tracking_state(pos.received_at if pos else None, in_shift=True),
                latitude=pos.latitude if pos else None,
                longitude=pos.longitude if pos else None,
                accuracy_m=pos.accuracy_m if pos else None,
                speed_kmh=round(pos.speed_mps * 3.6, 1)
                if pos and pos.speed_mps is not None
                else None,
                heading_deg=pos.heading_deg if pos else None,
                last_recorded_at=pos.recorded_at if pos else None,
                last_received_at=pos.received_at if pos else None,
                current_operation=(
                    session.operation_type.name_ar
                    + (f" — {session.route.name}" if session.route else "")
                    if session
                    else None
                ),
                last_event=last_ev.event_type if last_ev else None,
            )
        )
    return out


def shift_points(db: Session, shift_id: uuid.UUID) -> list[GpsPoint]:
    return list(
        db.scalars(
            select(GpsPoint).where(GpsPoint.shift_id == shift_id).order_by(GpsPoint.recorded_at)
        ).all()
    )


def valid_track(points: list[GpsPoint]) -> list[TrackPoint]:
    return [
        TrackPoint(p.recorded_at, p.latitude, p.longitude, p.accuracy_m, p.speed_mps)
        for p in points
        if p.quality is PointQuality.VALID
    ]


def shift_track(db: Session, shift_id: uuid.UUID) -> ShiftTrackOut:
    # U47: the odometer comparison follows the current company policy.
    from app.services import policies  # noqa: PLC0415 - avoids an import cycle

    settings = policies.effective_settings(db)
    shift = db.get(Shift, shift_id)
    if shift is None:
        raise NotFoundError("الوردية غير موجودة")
    points = shift_points(db, shift.id)
    track = valid_track(points)
    counts: dict[str, int] = {q.value: 0 for q in PointQuality}
    for p in points:
        counts[p.quality.value] += 1

    window_start = shift.started_at
    window_end = shift.ended_at or (utcnow() if shift.status is ShiftStatus.ACTIVE else None)
    gaps = (
        find_gaps(
            track,
            window_start=window_start,
            window_end=window_end,
            max_gap_seconds=settings.gps_gap_seconds,
        )
        if window_start and window_end
        else []
    )
    stops = find_stops(
        track, radius_m=settings.gps_stop_radius_m, min_seconds=settings.gps_stop_min_seconds
    )

    timeline: list[TimelineItem] = []
    if shift.started_at:
        timeline.append(
            TimelineItem(at=shift.started_at, kind="SHIFT_STARTED", label="بدء الوردية")
        )
    for s in shift.sessions:
        name = s.operation_type.name_ar + (f" — {s.route.name}" if s.route else "")
        timeline.append(
            TimelineItem(
                at=s.started_at, kind="SESSION_STARTED", label=f"بدء {name}", until=s.ended_at
            )
        )
        if s.ended_at:
            timeline.append(
                TimelineItem(at=s.ended_at, kind="SESSION_ENDED", label=f"انتهاء {name}")
            )
    for st in stops:
        timeline.append(
            TimelineItem(
                at=st.start, kind="STOP", label=f"توقف {st.seconds // 60} دقيقة", until=st.end
            )
        )
    for g in gaps:
        timeline.append(
            TimelineItem(
                at=g.start,
                kind="GAP",
                label=f"انقطاع بيانات GPS لمدة {g.seconds // 60} دقيقة",
                until=g.end,
            )
        )
    for ev in db.scalars(
        select(TrackingEvent)
        .where(TrackingEvent.shift_id == shift.id)
        .order_by(TrackingEvent.occurred_at)
    ).all():
        timeline.append(
            TimelineItem(
                at=ev.occurred_at,
                kind="DEVICE_EVENT",
                label=EVENT_LABELS_AR.get(ev.event_type.value, ev.event_type.value),
            )
        )
    if shift.ended_at:
        timeline.append(TimelineItem(at=shift.ended_at, kind="SHIFT_ENDED", label="انتهاء الوردية"))
    timeline.sort(key=lambda t: t.at)

    return ShiftTrackOut(
        shift_id=shift.id,
        vehicle_id=shift.vehicle_id,
        driver_id=shift.driver_id,
        window_start=window_start,
        window_end=window_end,
        points=[
            TrackPointOut(
                t=p.recorded_at,
                lat=p.latitude,
                lng=p.longitude,
                acc=p.accuracy_m,
                spd=p.speed_mps,
                q=p.quality,
            )
            for p in points
        ],
        counts=counts,
        gps_distance_km=round(
            recorded_distance_m(track, max_gap_seconds=settings.gps_gap_seconds) / 1000, 2
        ),
        odometer_distance_km=shift.odometer_distance_km,
        gaps=[
            GapOut(start=g.start, end=g.end, seconds=g.seconds, displacement_m=g.displacement_m)
            for g in gaps
        ],
        stops=[
            StopOut(
                start=s.start,
                end=s.end,
                seconds=s.seconds,
                latitude=s.latitude,
                longitude=s.longitude,
            )
            for s in stops
        ],
        timeline=timeline,
        quality=GpsQualityOut.model_validate(
            asdict(
                gps_quality.assess(
                    points,
                    window_start=window_start,
                    window_end=window_end,
                    settings=settings,
                    partial=shift.ended_at is None,
                )
            )
        ),
        odometer_reconciliation=OdometerReconciliationOut.model_validate(
            asdict(odometer_reconciliation.reconcile(shift, track, settings))
        ),
    )


def prune_old_points(db: Session, *, older_than_days: int) -> int:
    """Delete raw points of finished shifts older than the retention period."""
    cutoff = utcnow() - timedelta(days=older_than_days)
    finished = select(Shift.id).where(
        Shift.status.in_([ShiftStatus.COMPLETED, ShiftStatus.CANCELLED]), Shift.ended_at < cutoff
    )
    # Keep each shift's distance and gap figures before its raw points go. A
    # summary stored under another gap threshold is ignored when read, so it
    # is rewritten too while the points still exist.
    for sid in db.scalars(
        finished.where(_summary_due(get_settings().gps_gap_seconds)).with_for_update(of=Shift)
    ).all():
        store_track_summary(db, sid)
    db.execute(delete(VehicleLatestPosition).where(VehicleLatestPosition.shift_id.in_(finished)))
    result = db.execute(delete(GpsPoint).where(GpsPoint.shift_id.in_(finished)))
    db.commit()
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


def valid_tracks(db: Session, shift_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[TrackPoint]]:
    """VALID points per shift in recording order, loaded in one query."""
    tracks: dict[uuid.UUID, list[TrackPoint]] = {sid: [] for sid in shift_ids}
    if not shift_ids:
        return tracks
    rows = db.execute(
        select(
            GpsPoint.shift_id,
            GpsPoint.recorded_at,
            GpsPoint.latitude,
            GpsPoint.longitude,
            GpsPoint.accuracy_m,
            GpsPoint.speed_mps,
        )
        .where(GpsPoint.shift_id.in_(shift_ids), GpsPoint.quality == PointQuality.VALID)
        .order_by(GpsPoint.shift_id, GpsPoint.recorded_at)
    ).all()
    for sid, at, lat, lng, acc, spd in rows:
        tracks[sid].append(TrackPoint(at, lat, lng, acc, spd))
    return tracks


# Per shift: VALID point count, first/last time, distance over consecutive
# points no further apart than the gap threshold, and the sum of the longer
# gaps. Same rules as track_analysis.summarize(), computed in the database so
# reports over thousands of shifts do not load every point (performance).
_TRACK_STATS_SQL = text(
    """
    WITH p AS (
        SELECT shift_id, recorded_at, latitude, longitude,
               lag(recorded_at) OVER w AS prev_at,
               lag(latitude) OVER w AS prev_lat,
               lag(longitude) OVER w AS prev_lng
        FROM gps_points
        WHERE shift_id = ANY(:ids) AND quality = 'VALID'
        WINDOW w AS (PARTITION BY shift_id ORDER BY recorded_at)
    ), d AS (
        SELECT *, EXTRACT(EPOCH FROM recorded_at - prev_at) AS dt FROM p
    )
    SELECT shift_id,
           count(*) AS points,
           min(recorded_at) AS first_at,
           max(recorded_at) AS last_at,
           COALESCE(sum(
               CASE WHEN prev_at IS NOT NULL AND dt <= :gap THEN
                   2 * :radius * asin(least(1.0, sqrt(
                       power(sin((radians(latitude) - radians(prev_lat)) / 2), 2)
                       + cos(radians(prev_lat)) * cos(radians(latitude))
                         * power(sin(radians(longitude - prev_lng) / 2), 2)
                   )))
               END
           ), 0) AS distance_m,
           COALESCE(sum(CASE WHEN trunc(dt) > :gap THEN trunc(dt) END), 0) AS inner_gap
    FROM d
    GROUP BY shift_id
    """
).bindparams(bindparam("ids", type_=ARRAY(PG_UUID(as_uuid=True))))
_UUID_ARRAY = ARRAY(PG_UUID(as_uuid=True))


def _compute_track_stats(
    db: Session, shift_ids: list[uuid.UUID], max_gap_seconds: int
) -> dict[uuid.UUID, TrackStats]:
    """TrackStats from the raw points (shifts without VALID points are left out)."""
    if not shift_ids:
        return {}
    rows = db.execute(
        _TRACK_STATS_SQL,
        {"ids": list(shift_ids), "gap": max_gap_seconds, "radius": EARTH_RADIUS_M},
    ).all()
    return {
        sid: TrackStats(
            points=points,
            distance_m=float(distance_m),
            first_at=first_at,
            last_at=last_at,
            inner_gap_seconds=int(inner_gap),
        )
        for sid, points, first_at, last_at, distance_m, inner_gap in rows
    }


_EMPTY_STATS = TrackStats(
    points=0, distance_m=0.0, first_at=None, last_at=None, inner_gap_seconds=0
)


def track_stats(
    db: Session, shift_ids: list[uuid.UUID], *, max_gap_seconds: int
) -> dict[uuid.UUID, TrackStats]:
    """TrackStats for each shift: stored summaries first, raw points for the rest.

    Shifts without VALID points get an empty summary.
    """
    out = dict.fromkeys(shift_ids, _EMPTY_STATS)
    if not shift_ids:
        return out
    missing = set(out)
    for sid, points, distance_m, first_at, last_at, inner_gap in db.execute(
        select(
            ShiftTrackSummary.shift_id,
            ShiftTrackSummary.points,
            ShiftTrackSummary.distance_m,
            ShiftTrackSummary.first_at,
            ShiftTrackSummary.last_at,
            ShiftTrackSummary.inner_gap_seconds,
        ).where(
            ShiftTrackSummary.shift_id == any_(bindparam("ids", type_=_UUID_ARRAY)),
            ShiftTrackSummary.max_gap_seconds == max_gap_seconds,
        ),
        {"ids": list(out)},
    ):
        out[sid] = TrackStats(
            points=points,
            distance_m=distance_m,
            first_at=first_at,
            last_at=last_at,
            inner_gap_seconds=inner_gap,
        )
        missing.discard(sid)
    out.update(_compute_track_stats(db, list(missing), max_gap_seconds))
    return out


def store_track_summary(db: Session, shift_id: uuid.UUID) -> None:
    """(Re)write the stored summary of a shift that is no longer active.

    Called when a shift ends and when a late batch adds points to an ended
    shift; the caller commits. The shift row is locked by both callers, so a
    batch and the end of its shift cannot interleave.
    """
    gap = get_settings().gps_gap_seconds
    st = _compute_track_stats(db, [shift_id], gap).get(shift_id, _EMPTY_STATS)
    values = {
        "max_gap_seconds": gap,
        "points": st.points,
        "distance_m": st.distance_m,
        "first_at": st.first_at,
        "last_at": st.last_at,
        "inner_gap_seconds": st.inner_gap_seconds,
        "computed_at": utcnow(),
    }
    db.execute(
        insert(ShiftTrackSummary)
        .values(shift_id=shift_id, **values)
        .on_conflict_do_update(index_elements=["shift_id"], set_=values)
    )


def _summary_due(max_gap_seconds: int) -> Any:
    """Shift whose stored summary is missing, or was computed with another gap
    threshold (track_stats() ignores such a row) while its points still exist.

    A row whose raw points are already pruned is never rewritten: computing it
    again from no points would replace real figures with zeros.
    """
    current = (
        select(ShiftTrackSummary.shift_id)
        .where(
            ShiftTrackSummary.shift_id == Shift.id,
            ShiftTrackSummary.max_gap_seconds == max_gap_seconds,
        )
        .exists()
    )
    any_row = select(ShiftTrackSummary.shift_id).where(ShiftTrackSummary.shift_id == Shift.id)
    has_points = select(GpsPoint.id).where(GpsPoint.shift_id == Shift.id).exists()
    return ~current & (~any_row.exists() | has_points)


def refresh_track_summaries(db: Session, *, batch_size: int = 200) -> int:
    """Store summaries for ended shifts that have none yet (CLI backfill).

    Also rewrites summaries stored under another GPS_GAP_SECONDS, as long as
    the shift's raw points still exist; once they are pruned the old row is
    kept, since rewriting it from nothing would lose the figures.
    """
    gap = get_settings().gps_gap_seconds
    done = 0
    while True:
        # FOR UPDATE conflicts with the shared lock a GPS batch takes on its
        # shift, so a late batch cannot land between computing and storing.
        ids = list(
            db.scalars(
                select(Shift.id)
                .where(
                    Shift.status.in_([ShiftStatus.COMPLETED, ShiftStatus.CANCELLED]),
                    Shift.started_at.is_not(None),
                    _summary_due(gap),
                )
                .limit(batch_size)
                .with_for_update(of=Shift)
            )
        )
        if not ids:
            return done
        for sid in ids:
            store_track_summary(db, sid)
        db.commit()
        done += len(ids)


def gps_distance_km(db: Session, shift_ids: list[uuid.UUID]) -> dict[uuid.UUID, float]:
    """Distance from consecutive VALID points per shift (gaps are not bridged)."""
    stats = track_stats(db, shift_ids, max_gap_seconds=get_settings().gps_gap_seconds)
    return {sid: st.distance_m / 1000 for sid, st in stats.items()}


@dataclass(frozen=True)
class ShiftRegrade:
    shift_id: uuid.UUID
    started_at: datetime | None
    points_to_valid: int
    points_to_jump: int
    km_before: float
    km_after: float


@dataclass
class RegradeReport:
    dry_run: bool
    shifts_checked: int = 0
    changed: list[ShiftRegrade] = field(default_factory=list)

    @property
    def points_to_valid(self) -> int:
        return sum(c.points_to_valid for c in self.changed)

    @property
    def points_to_jump(self) -> int:
        return sum(c.points_to_jump for c in self.changed)

    @property
    def km_before(self) -> float:
        return sum(c.km_before for c in self.changed)

    @property
    def km_after(self) -> float:
        return sum(c.km_after for c in self.changed)

    @property
    def km_delta(self) -> float:
        return self.km_after - self.km_before


def regrade_shifts(db: Session, *, dry_run: bool, batch_size: int = 100) -> RegradeReport:
    """Grade every shift that still has GPS points with the current rule (G1).

    For shifts stored before the G1 change: one wrong first fix could have left
    the real track graded as impossible jumps. Each shift is graded as one
    time-ordered track (`gps_grading.grade_speed`), exactly as ingest now does.

    `dry_run` reads only and reports what would change (rolled back, no locks
    kept). Otherwise each changed shift is updated under `FOR UPDATE` on its row
    (a GPS batch for it waits), its route events are re-detected for the
    affected times, an ended shift's stored summary is rewritten, and an active
    shift's live position is refreshed, one commit per shift. Shifts whose raw
    points were pruned are skipped: their stored figures are kept. Safe to repeat.
    """
    s = get_settings()
    gap = s.gps_gap_seconds
    report = RegradeReport(dry_run=dry_run)
    has_points = select(GpsPoint.id).where(GpsPoint.shift_id == Shift.id).exists()
    after: uuid.UUID | None = None
    while True:
        page = select(Shift.id).where(has_points).order_by(Shift.id).limit(batch_size)
        if after is not None:
            page = page.where(Shift.id > after)
        ids = list(db.scalars(page))
        if not ids:
            break
        after = ids[-1]
        for sid in ids:
            change = _regrade_one(db, sid, dry_run=dry_run, gap=gap)
            report.shifts_checked += 1
            if change is not None:
                report.changed.append(change)
    if dry_run:
        db.rollback()
    return report


def _regrade_one(
    db: Session, shift_id: uuid.UUID, *, dry_run: bool, gap: int
) -> ShiftRegrade | None:
    s = get_settings()
    # Columns only: a dry run over every shift keeps no ORM objects around.
    lock = select(Shift.status, Shift.started_at).where(Shift.id == shift_id)
    if not dry_run:
        lock = lock.with_for_update(of=Shift)
    shift = db.execute(lock).first()
    if shift is None:
        return None
    rows = db.execute(
        select(
            GpsPoint.id,
            GpsPoint.recorded_at,
            GpsPoint.latitude,
            GpsPoint.longitude,
            GpsPoint.quality,
        )
        .where(GpsPoint.shift_id == shift_id, GpsPoint.quality.in_(_GRADED))
        .order_by(GpsPoint.recorded_at, GpsPoint.id)
    ).all()
    grades = grade_after(
        None,
        0,
        [GradePoint(r.recorded_at, r.latitude, r.longitude) for r in rows],
        max_speed_kmh=s.gps_max_speed_kmh,
        confirm_points=s.gps_jump_confirm_points,
    )[0]
    to_valid = [
        r for r, ok in zip(rows, grades, strict=True) if ok and r.quality is not PointQuality.VALID
    ]
    to_jump = [
        r for r, ok in zip(rows, grades, strict=True) if not ok and r.quality is PointQuality.VALID
    ]
    if not to_valid and not to_jump:
        if not dry_run:
            db.commit()  # release the row lock
        return None

    def km(points: list[Any]) -> float:
        track = [TrackPoint(r.recorded_at, r.latitude, r.longitude) for r in points]
        return recorded_distance_m(track, max_gap_seconds=gap) / 1000

    change = ShiftRegrade(
        shift_id=shift_id,
        started_at=shift.started_at,
        points_to_valid=len(to_valid),
        points_to_jump=len(to_jump),
        km_before=km([r for r in rows if r.quality is PointQuality.VALID]),
        km_after=km([r for r, ok in zip(rows, grades, strict=True) if ok]),
    )
    if dry_run:
        return change
    for points, quality in (
        (to_valid, PointQuality.VALID),
        (to_jump, PointQuality.IMPLAUSIBLE_SPEED),
    ):
        if points:
            db.execute(
                update(GpsPoint)
                .where(GpsPoint.id.in_([r.id for r in points]))
                .values(quality=quality)
            )
    _refresh_derived(db, shift_id, [{"recorded_at": r.recorded_at} for r in to_valid + to_jump])
    if shift.status is ShiftStatus.ACTIVE:
        _refresh_latest_after_regrade(db, shift_id)
    else:
        store_track_summary(db, shift_id)
    db.commit()
    return change
