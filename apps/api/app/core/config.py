"""Application settings loaded from environment variables.

All configuration comes from the environment (or a local `.env` file in
development). Never hardcode credentials here.
"""

from __future__ import annotations

from decimal import Decimal
from functools import lru_cache
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        # `VAR=` (as compose passes unset values) means "not set", not "".
        env_ignore_empty=True,
    )

    app_name: str = "Go Daily API"
    app_env: Literal["development", "test", "staging", "production"] = "development"
    app_timezone: str = "Africa/Cairo"
    app_currency: str = "EGP"

    database_url: str = Field(
        default="postgresql+psycopg://godaily:godaily@localhost:5432/godaily",
        description="SQLAlchemy URL. Use the psycopg (v3) driver.",
    )
    database_pool_size: int = 5
    database_max_overflow: int = 10
    database_echo: bool = False

    # Comma-separated list of allowed browser origins.
    cors_origins: str = "http://localhost:3000"

    log_level: str = "INFO"
    # Bearer token for GET /metrics (Prometheus). Unset = endpoint disabled.
    metrics_token: SecretStr | None = None
    # Road-aware routing (U07). "straight_line" (default) draws routes as
    # straight lines between stops. "osrm" asks a routing server speaking the
    # OSRM route API at ROUTING_URL (self-hosted or a licensed provider); on
    # any failure or timeout the straight lines are used and the case says so.
    routing_provider: Literal["straight_line", "osrm"] = "straight_line"
    routing_url: str | None = None
    routing_timeout_seconds: float = 5.0
    routing_profile: str = "driving"
    # Hardware GPS trackers (U05): HMAC secret for the provider webhook.
    # Unset: tracker ingestion is off (no tracker is in use yet).
    tracker_webhook_secret: SecretStr | None = None
    # Tracker events older than this (by their own time) are quarantined.
    tracker_max_event_age_days: int = 30
    log_json: bool = True

    # Opaque session tokens (see docs/ARCHITECTURE.md -> Authentication).
    session_ttl_hours_admin: int = 12
    session_ttl_hours_driver: int = 24 * 30
    session_idle_timeout_hours: int = 72
    login_max_failed_attempts: int = 5
    login_lockout_minutes: int = 15
    # Two-factor login (U31). When enforced, users of the roles below must
    # turn it on before they can use anything beyond their own account.
    # Driver app versions (U44), as Android versionCode. Below the minimum a
    # NEW shift cannot start (running shifts are never interrupted); below
    # the recommended one the app shows an update notice. 0 = no policy.
    driver_app_min_version: int = 0
    driver_app_recommended_version: int = 0
    # Sensitive actions (U35) need a login or re-confirmation this recent.
    reauth_window_minutes: int = 10
    # Finalizing a settlement of at least this amount (EGP) is sensitive.
    reauth_settlement_amount: Decimal = Decimal("10000")
    # Segregation of duties (opt-in, security audit H3): the person who reviewed
    # a settlement cannot finalize it; the person who finalized cannot pay it.
    settlement_require_separate_finalizer: bool = False
    settlement_require_separate_payer: bool = False
    # Opt-in (security audit M7): whoever entered a fuel, expense, maintenance,
    # revenue or statement record cannot approve it (approve_now included) when
    # its amount is at least this. Unset = no restriction.
    finance_block_self_approval_above: Decimal | None = None
    # What counts as a paid day for daily-wage plans (security audit L2). By
    # default every completed shift is a day; these opt-in rules tighten it.
    daily_wage_min_shift_minutes: int = 0
    daily_wage_require_closeout: bool = False
    # Close-out amounts (security audit L11): a line at or above this amount, or
    # deductions above the collection, opens a review case (CLOSEOUT_AMOUNTS).
    closeout_review_amount: Decimal = Decimal("5000")
    # Opt-in hard cap: a driver close-out line or fuel entry above this is
    # refused (amount_above_limit). Unset = no cap.
    closeout_max_line_amount: Decimal | None = None
    # Opt-in (security audit L10): a driver password set by staff must be
    # changed by the driver before any driver-app write.
    driver_force_password_change: bool = False
    twofa_enforce: bool = False
    twofa_required_roles: str = "SUPER_ADMIN,ADMIN"
    # Minutes allowed between the password step and the code step.
    twofa_challenge_minutes: int = 5
    # Login attempts per client IP per window (all accounts). Office users get
    # their own address only when BFF_SHARED_SECRET is set (S2-7); without it
    # every admin login shares the admin web server's address.
    login_rate_limit: int = 60
    login_rate_window_seconds: int = 300
    # Login attempts per account (phone number) per window, from any address.
    login_account_rate_limit: int = 20
    login_account_rate_window_seconds: int = 300
    # Shared with the admin web: it signs the office user's real address with
    # it (app.core.client_ip). Random 32+ characters; never sent to browsers.
    bff_shared_secret: SecretStr | None = None
    # Password change, 2FA enable/disable and new recovery codes, per user (U32).
    sensitive_rate_limit: int = 10
    sensitive_rate_window_seconds: int = 900
    # Redis-compatible store shared by all API workers for rate limits (U32).
    # Unset: limits are per process (fine for one worker / development).
    redis_url: SecretStr | None = None

    # Fernet key (urlsafe base64, 32 bytes) for encrypting sensitive personal
    # data such as national IDs. Required in staging/production.
    data_encryption_key: SecretStr | None = None

    # Show "expiring soon" warnings this many days before a document expires.
    expiry_warning_days: int = 30

    # GPS tracking (see docs/ARCHITECTURE.md -> Tracking).
    gps_max_accuracy_m: float = 100.0
    gps_max_speed_kmh: float = 200.0
    # A run of at least this many points that agree with one another (and
    # outnumber the track before it) overrules that earlier track: the earlier
    # points become impossible jumps instead (G1, app/services/gps_grading.py).
    gps_jump_confirm_points: int = Field(default=3, ge=2, le=50)
    gps_gap_seconds: int = 300
    gps_stop_min_seconds: int = 180
    gps_stop_radius_m: float = 60.0
    # GPS quality score (U03): below these a shift is "insufficient data".
    gps_quality_min_minutes: int = 15
    gps_quality_min_points: int = 10
    # Points reaching the server later than this count as stale.
    gps_quality_stale_minutes: int = 10
    tracking_online_seconds: int = 120
    tracking_stale_seconds: int = 600
    gps_retention_days: int = 180
    gps_max_batch_points: int = 500

    # Attachments (receipts, statements, invoices). Objects are private: they
    # are only served through the API after a permission check.
    storage_backend: Literal["local", "s3", "gcs"] = "local"
    storage_local_root: str = "./var/attachments"
    storage_s3_bucket: str | None = None
    storage_s3_prefix: str = ""
    storage_s3_region: str | None = None
    # For S3-compatible services (Cloudflare R2, MinIO, DigitalOcean Spaces...).
    storage_s3_endpoint_url: str | None = None
    # Leave unset to use the standard AWS credential chain (env, role, profile).
    storage_s3_access_key_id: str | None = None
    storage_s3_secret_access_key: SecretStr | None = None
    # Google Cloud Storage, signed in with the platform's identity (no key).
    storage_gcs_bucket: str | None = None
    storage_gcs_prefix: str = ""
    attachment_max_bytes: int = 10 * 1024 * 1024

    # Exception detection (Task 20). Thresholds are review hints, not verdicts.
    exception_lookback_days: int = 3
    exception_gps_disabled_minutes: int = 5
    exception_gps_gap_minutes: int = 15
    exception_gps_gap_moved_m: float = 1000.0
    # GPS integrity (U02).
    exception_tracking_interrupted_minutes: int = 10
    exception_late_upload_hours: int = 12
    exception_clock_skew_minutes: int = 5
    exception_backwards_minutes: int = 2
    exception_long_stop_minutes: int = 45
    # Corridor around the straight lines joining a route's stops (not roads).
    # Fixed-route leg and loop detection (U09).
    route_max_accuracy_m: float = 50.0
    route_dwell_seconds: int = 20
    route_min_points: int = 2
    route_min_leg_minutes: int = 3
    # Driver workflows: a start photo of the odometer is required from the app.
    driver_start_photo_required: bool = True
    # The photo must have been uploaded at most this long before the start.
    driver_start_photo_max_age_minutes: int = 120
    # Exception engine V2 (U26).
    cash_handover_days: int = 2
    # Severity from current evidence (U27): money involved and duration.
    severity_info_amount: Decimal = Decimal("50")
    severity_medium_amount: Decimal = Decimal("500")
    severity_high_amount: Decimal = Decimal("2000")
    severity_long_minutes: int = 120
    # A HIGH case still OPEN this long notifies reviewers (U27).
    escalation_hours: int = 24
    exception_incomplete_legs: int = 2
    # School run verification (U12).
    school_late_grace_minutes: int = 10
    school_min_gps_coverage_pct: float = 60.0
    exception_route_corridor_m: float = 2000.0
    exception_route_min_minutes: int = 5
    # "lat,lng,radius_km;lat,lng,radius_km". Empty disables the operating-area rule.
    exception_operating_areas: str = ""
    exception_outside_area_minutes: int = 5
    exception_moved_between_shifts_km: int = 5
    exception_max_avg_speed_kmh: float = 120.0
    exception_odometer_tolerance_pct: float = 25.0
    exception_odometer_tolerance_km: float = 5.0
    exception_odometer_min_gps_coverage_pct: float = 80.0
    exception_fuel_ratio: float = 1.6
    exception_fuel_min_week_km: int = 150
    exception_fuel_history_weeks: int = 8
    # Refuelling plausibility (U15).
    fuel_max_quantity_liter: Decimal = Decimal("100")
    fuel_max_quantity_cubic_meter: Decimal = Decimal("40")
    fuel_max_quantity_kg: Decimal = Decimal("30")
    fuel_quantity_ratio: float = 2.0
    fuel_quantity_min_history: int = 5
    fuel_repeat_hours: int = 6
    fuel_repeat_min_minutes: int = 60
    fuel_repeat_min_km: int = 50
    fuel_odometer_tolerance_km: int = 5
    # Vehicle fuel baselines (U14).
    fuel_baseline_weeks: int = 12
    fuel_recent_weeks: int = 4
    fuel_baseline_min_weeks: int = 4
    fuel_peer_min_samples: int = 6
    exception_fuel_distance_m: float = 1000.0
    exception_fuel_outside_shift_minutes: int = 60
    exception_duplicate_window_minutes: int = 60
    exception_revenue_ratio: float = 2.0
    # Expected vs recorded fixed-route collection (U10): a shortfall beyond the
    # larger of these is "فرق تحصيل — مراجعة مطلوبة".
    collection_tolerance_pct: Decimal = Decimal("10")
    collection_tolerance_amount: Decimal = Decimal("50")
    exception_revenue_min_statements: int = 5

    # Notifications (Task 22). In-app is always on. Extra channels are
    # comma-separated names registered in app/services/notification_channels.py.
    notification_channels: str = ""
    notification_channel_min_severity: Literal["INFO", "WARNING", "CRITICAL"] = "CRITICAL"
    # Financial records waiting longer than this are summarised for approvers.
    notification_pending_review_hours: int = 24
    # Which notification kinds are generated (U48); 0 turns one off and
    # clears its open notifications. Changed through the versioned policies.
    notify_vehicle_document: int = 1
    notify_driver_license: int = 1
    notify_maintenance_due: int = 1
    notify_tracking_interrupted: int = 1
    notify_exception: int = 1
    notify_escalation: int = 1
    notify_pending_review: int = 1

    # Optional bootstrap admin (used only by `python -m app.cli bootstrap-admin`).
    bootstrap_admin_phone: str | None = None
    bootstrap_admin_password: SecretStr | None = None
    bootstrap_admin_name: str = "مدير النظام"

    @field_validator("database_url")
    @classmethod
    def _normalise_db_url(cls, value: str) -> str:
        # Accept plain postgres URLs (e.g. from hosting providers) and pin the driver.
        if value.startswith("postgres://"):
            value = "postgresql://" + value[len("postgres://") :]
        if value.startswith("postgresql://"):
            value = "postgresql+psycopg://" + value[len("postgresql://") :]
        return value

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.app_timezone)

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    def environment_problems(self) -> list[str]:
        """Development defaults that must never reach staging or production (U41)."""
        if self.app_env not in ("staging", "production"):
            return []
        problems = []
        if "godaily:godaily@" in self.database_url:
            problems.append("DATABASE_URL uses the development password")
        if self.data_encryption_key is None:
            problems.append("DATA_ENCRYPTION_KEY is not set")
        if any(o.startswith("http://") for o in self.cors_origin_list):
            problems.append("CORS_ORIGINS contains a plain http origin")
        if "*" in self.cors_origin_list:
            # With credentials allowed, Starlette answers a wildcard by echoing
            # any origin (security audit 2, S2-9). The browser never calls the
            # API directly, so it needs no CORS origin at all.
            problems.append("CORS_ORIGINS contains the wildcard *")
        return problems


@lru_cache
def get_settings() -> Settings:
    return Settings()
