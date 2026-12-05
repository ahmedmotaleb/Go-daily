"""GPS tracking schemas."""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, Field, field_validator

from app.models.tracking import PointQuality, PointSource, TrackingEventType
from app.services.gps_quality import QualityGrade
from app.services.odometer_reconciliation import ReconciliationStatus

MAX_EVENT_DETAIL_KEYS = 20
MAX_EVENT_DETAILS_CHARS = 2_000


class PointIn(BaseModel):
    client_point_id: uuid.UUID
    recorded_at: AwareDatetime
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    accuracy_m: float | None = Field(default=None, ge=0, le=100_000)
    speed_mps: float | None = Field(default=None, ge=0, le=200)
    heading_deg: float | None = Field(default=None, ge=0, le=360)
    altitude_m: float | None = Field(default=None, ge=-500, le=10_000)
    source: PointSource = PointSource.UNKNOWN
    is_mock: bool = False


class DeviceInfo(BaseModel):
    app_version: str | None = Field(default=None, max_length=40)
    battery_level: int | None = Field(default=None, ge=0, le=100)
    # Stored in a 32-bit column; a phone never queues anywhere near this many.
    pending_points: int | None = Field(default=None, ge=0, le=10_000_000)
    # The phone's clock when sending; compared with the server's to spot clock changes.
    device_time: AwareDatetime | None = None


class PointBatchIn(BaseModel):
    batch_id: uuid.UUID
    shift_id: uuid.UUID
    points: list[PointIn] = Field(min_length=1, max_length=500)
    device: DeviceInfo | None = None


class RejectedPoint(BaseModel):
    client_point_id: uuid.UUID
    reason: Literal["outside_shift", "future_timestamp", "invalid_location"]


class PointBatchResult(BaseModel):
    batch_id: uuid.UUID
    accepted: int
    duplicates: int
    rejected: list[RejectedPoint]
    replayed: bool = False


class TrackingEventIn(BaseModel):
    client_event_id: uuid.UUID
    event_type: TrackingEventType
    occurred_at: AwareDatetime
    shift_id: uuid.UUID | None = None
    details: dict[str, Any] | None = None

    @field_validator("details")
    @classmethod
    def _small_details(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        # The app sends a few short keys (reason, boot count); anything bigger
        # is not a tracking event and is not stored (security audit 2, S2-2).
        if value is not None and (
            len(value) > MAX_EVENT_DETAIL_KEYS
            or len(json.dumps(value, ensure_ascii=False)) > MAX_EVENT_DETAILS_CHARS
        ):
            raise ValueError("تفاصيل الحدث أكبر من المسموح")
        return value


class TrackingEventsIn(BaseModel):
    events: list[TrackingEventIn] = Field(min_length=1, max_length=200)


class TrackingEventsResult(BaseModel):
    accepted: int
    duplicates: int


TrackingState = Literal["ONLINE", "STALE", "OFFLINE", "NOT_IN_SHIFT"]


class DriverTrackingStatus(BaseModel):
    shift_id: uuid.UUID | None
    state: TrackingState
    last_point_recorded_at: datetime | None
    last_point_received_at: datetime | None
    last_event: TrackingEventType | None
    last_event_at: datetime | None


class LivePosition(BaseModel):
    vehicle_id: uuid.UUID
    vehicle_code: str
    plate_number: str
    driver_id: uuid.UUID
    driver_name: str
    shift_id: uuid.UUID
    state: TrackingState
    latitude: float | None
    longitude: float | None
    accuracy_m: float | None
    speed_kmh: float | None
    heading_deg: float | None
    last_recorded_at: datetime | None
    last_received_at: datetime | None
    current_operation: str | None
    last_event: TrackingEventType | None


class TrackPointOut(BaseModel):
    t: datetime
    lat: float
    lng: float
    acc: float | None
    spd: float | None
    q: PointQuality


class GapOut(BaseModel):
    start: datetime
    end: datetime
    seconds: int
    displacement_m: float | None


class StopOut(BaseModel):
    start: datetime
    end: datetime
    seconds: int
    latitude: float
    longitude: float


class TimelineItem(BaseModel):
    at: datetime
    kind: Literal[
        "SHIFT_STARTED",
        "SHIFT_ENDED",
        "SESSION_STARTED",
        "SESSION_ENDED",
        "STOP",
        "GAP",
        "DEVICE_EVENT",
    ]
    label: str
    until: datetime | None = None


class QualityCheckOut(BaseModel):
    code: Literal[
        "COVERAGE",
        "LONGEST_GAP",
        "MEDIAN_ACCURACY",
        "LOW_ACCURACY_SHARE",
        "IMPOSSIBLE_JUMPS",
        "MOCK_POINTS",
        "STALE_SHARE",
    ]
    value: float
    unit: str
    excellent: float
    good: float
    higher_is_better: bool
    grade: QualityGrade


class QualityMetricsOut(BaseModel):
    duration_minutes: int
    points: int
    valid_points: int
    low_accuracy_points: int
    impossible_jumps: int
    mock_points: int
    coverage_pct: float | None
    gaps: int
    longest_gap_minutes: float
    median_accuracy_m: float | None
    stale_points: int
    median_sync_delay_s: float | None
    p95_sync_delay_s: float | None


class GpsQualityOut(BaseModel):
    grade: QualityGrade
    metrics: QualityMetricsOut
    checks: list[QualityCheckOut]
    insufficient_reason: Literal["NOT_STARTED", "TOO_SHORT", "TOO_FEW_POINTS"] | None
    partial: bool


class OdometerReconciliationOut(BaseModel):
    status: ReconciliationStatus
    odometer_km: int | None
    gps_km: float | None
    difference_km: float | None
    abs_difference_km: float | None
    difference_pct: float | None
    allowed_km: float | None
    gps_coverage_pct: float | None
    tolerance_pct: float
    tolerance_km: float
    min_gps_coverage_pct: float
    missing: list[Literal["ODOMETER", "GPS"]]
    odometer_corrected: bool
    original_start_odometer_km: int | None
    original_end_odometer_km: int | None


class ShiftTrackOut(BaseModel):
    shift_id: uuid.UUID
    vehicle_id: uuid.UUID
    driver_id: uuid.UUID
    window_start: datetime | None
    window_end: datetime | None
    points: list[TrackPointOut]
    counts: dict[str, int]
    gps_distance_km: float
    odometer_distance_km: int | None
    gaps: list[GapOut]
    stops: list[StopOut]
    timeline: list[TimelineItem]
    quality: GpsQualityOut
    odometer_reconciliation: OdometerReconciliationOut
