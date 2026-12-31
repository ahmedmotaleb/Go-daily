package com.godaily.driver.core.api

import java.time.Instant
import java.time.LocalDate
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonObject

// Wire models for the Go Daily driver API (/api/v1). Field names mirror the
// server's Pydantic schemas (apps/api/app/schemas). Unknown fields are
// ignored so the server can add fields without breaking installed apps.

@Serializable
data class LoginRequest(
    val phone: String,
    val password: String,
    val client: String = "mobile",
    @SerialName("device_name") val deviceName: String? = null,
)

@Serializable
data class LoginResponse(
    @SerialName("access_token") val accessToken: String,
    @SerialName("expires_at") @Serializable(InstantSerializer::class) val expiresAt: Instant,
    val user: UserSummary,
)

@Serializable
data class UserSummary(
    val id: String,
    @SerialName("full_name") val fullName: String,
    val role: String,
)

@Serializable
data class DriverVehicle(
    val id: String,
    @SerialName("internal_code") val internalCode: String,
    @SerialName("plate_number") val plateNumber: String,
    @SerialName("vehicle_type") val vehicleType: String,
    @SerialName("assignment_role") val assignmentRole: String,
    @SerialName("last_odometer_km") val lastOdometerKm: Int? = null,
)

@Serializable
data class DriverMe(
    @SerialName("driver_id") val driverId: String,
    @SerialName("full_name") val fullName: String,
    val phone: String,
    @SerialName("license_expiry") @Serializable(LocalDateSerializer::class)
    val licenseExpiry: LocalDate? = null,
    @SerialName("license_status") val licenseStatus: String,
    val vehicles: List<DriverVehicle>,
    @SerialName("active_shift") val activeShift: Shift? = null,
    /** Version policy for this build (U44); null from servers before it. */
    @SerialName("app_update") val appUpdate: AppUpdate? = null,
    /** The office set this password: change it before recording (security audit L10). */
    @SerialName("must_change_password") val mustChangePassword: Boolean = false,
)

@Serializable
data class ChangePasswordRequest(
    @SerialName("current_password") val currentPassword: String,
    @SerialName("new_password") val newPassword: String,
)

@Serializable
data class AppUpdate(
    val version: Int,
    @SerialName("minimum_version") val minimumVersion: Int,
    @SerialName("recommended_version") val recommendedVersion: Int,
    /** OK, UPDATE_RECOMMENDED or UPDATE_REQUIRED. */
    val status: String,
) {
    val required: Boolean get() = status == "UPDATE_REQUIRED"
    val recommended: Boolean get() = status == "UPDATE_RECOMMENDED"
}

@Serializable
data class OperationType(
    val id: String,
    val code: String,
    val kind: String,
    @SerialName("name_ar") val nameAr: String,
    @SerialName("is_active") val isActive: Boolean = true,
    @SerialName("uses_routes") val usesRoutes: Boolean = false,
)

@Serializable
data class DriverRoute(
    val id: String,
    val name: String,
    @SerialName("operation_type_id") val operationTypeId: String,
)

@Serializable
data class DriverFuelType(
    val id: String,
    val code: String,
    @SerialName("name_ar") val nameAr: String,
    @SerialName("default_unit") val defaultUnit: String,
)

@Serializable
data class DriverCatalog(
    @SerialName("operation_types") val operationTypes: List<OperationType>,
    val routes: List<DriverRoute>,
    @SerialName("fuel_types") val fuelTypes: List<DriverFuelType> = emptyList(),
)

/** Fuel/oil entry during the active shift. Money and quantities are decimal strings. */
@Serializable
data class FuelEntryRequest(
    @SerialName("fuel_type_id") val fuelTypeId: String,
    val quantity: String,
    @SerialName("total_amount") val totalAmount: String,
    @SerialName("odometer_km") val odometerKm: Int? = null,
    val vendor: String? = null,
    @SerialName("paid_by") val paidBy: String = "DRIVER",
    @SerialName("payment_method") val paymentMethod: String = "CASH",
    val notes: String? = null,
    /** Where the phone was when the entry was made (latest in-shift fix), if recent. */
    val latitude: Double? = null,
    val longitude: Double? = null,
    @SerialName("location_accuracy_m") val locationAccuracyM: Double? = null,
    /** Stable id of this entry on the phone: a resend is recognised by the server (U45). */
    @SerialName("client_entry_id") val clientEntryId: String? = null,
    /** Shift the entry was recorded in, so it is accepted after the shift ended. */
    @SerialName("shift_id") val shiftId: String? = null,
    /** Phone clock when the driver saved it (ISO-8601), kept as sent by the server. */
    @SerialName("recorded_at") val recordedAt: String? = null,
)

@Serializable
data class UploadedAttachment(val id: String)

/** Answer to a receipt upload; `duplicates` lists earlier files with identical bytes. */
@Serializable
data class ReceiptUploadResult(
    val attachment: UploadedAttachment,
    val duplicates: List<kotlinx.serialization.json.JsonObject> = emptyList(),
) {
    val possibleDuplicate: Boolean get() = duplicates.isNotEmpty()
}

@Serializable
data class FuelEntry(
    val id: String,
    @SerialName("fuel_type") val fuelType: String,
    val quantity: String,
    val unit: String,
    @SerialName("total_amount") val totalAmount: String,
    @SerialName("occurred_at") @Serializable(InstantSerializer::class) val occurredAt: Instant,
    val status: String,
    @SerialName("paid_by") val paidBy: String,
)

@Serializable
data class VehicleRef(
    val id: String,
    @SerialName("internal_code") val internalCode: String,
    @SerialName("plate_number") val plateNumber: String,
)

@Serializable
data class OperationTypeRef(
    val id: String,
    val code: String,
    val kind: String,
    @SerialName("name_ar") val nameAr: String,
)

@Serializable
data class RouteRef(val id: String, val name: String)

@Serializable
data class Session(
    val id: String,
    @SerialName("shift_id") val shiftId: String,
    @SerialName("operation_type") val operationType: OperationTypeRef,
    val route: RouteRef? = null,
    val status: String,
    @SerialName("started_at") @Serializable(InstantSerializer::class) val startedAt: Instant,
    @SerialName("ended_at") @Serializable(InstantSerializer::class) val endedAt: Instant? = null,
    val loops: Int = 0,
    val legs: Int = 0,
)

@Serializable
data class Shift(
    val id: String,
    val vehicle: VehicleRef,
    val status: String,
    @SerialName("planned_start_at") @Serializable(InstantSerializer::class)
    val plannedStartAt: Instant? = null,
    @SerialName("planned_operation_type") val plannedOperationType: OperationTypeRef? = null,
    @SerialName("planned_route") val plannedRoute: RouteRef? = null,
    @SerialName("started_at") @Serializable(InstantSerializer::class) val startedAt: Instant? = null,
    @SerialName("ended_at") @Serializable(InstantSerializer::class) val endedAt: Instant? = null,
    @SerialName("start_odometer_km") val startOdometerKm: Int? = null,
    @SerialName("end_odometer_km") val endOdometerKm: Int? = null,
    @SerialName("duration_minutes") val durationMinutes: Int? = null,
    val sessions: List<Session> = emptyList(),
    @SerialName("active_session") val activeSession: Session? = null,
) {
    val isActive: Boolean get() = status == "ACTIVE"
    val isPlanned: Boolean get() = status == "PLANNED"
}

@Serializable
data class StartShiftRequest(
    @SerialName("vehicle_id") val vehicleId: String,
    @SerialName("start_odometer_km") val startOdometerKm: Int,
    @SerialName("planned_shift_id") val plannedShiftId: String? = null,
    @SerialName("operation_type_id") val operationTypeId: String? = null,
    @SerialName("route_id") val routeId: String? = null,
    /** Odometer photo uploaded just before (POST /driver/odometer-photo). */
    @SerialName("start_odometer_photo_id") val startOdometerPhotoId: String? = null,
)

@Serializable
data class EndShiftRequest(
    @SerialName("end_odometer_km") val endOdometerKm: Int,
    val notes: String? = null,
    /** When the driver ended it on the phone (sent later when offline); ISO-8601. */
    @SerialName("ended_at") val endedAt: String? = null,
)

@Serializable
data class StartSessionRequest(
    @SerialName("operation_type_id") val operationTypeId: String,
    @SerialName("route_id") val routeId: String? = null,
)

/** Location sources accepted by the server (PointSource). */
enum class PointSource { GPS, NETWORK, FUSED, UNKNOWN }

@Serializable
data class GpsPoint(
    @SerialName("client_point_id") val clientPointId: String,
    @SerialName("recorded_at") @Serializable(InstantSerializer::class) val recordedAt: Instant,
    val latitude: Double,
    val longitude: Double,
    @SerialName("accuracy_m") val accuracyM: Double? = null,
    @SerialName("speed_mps") val speedMps: Double? = null,
    @SerialName("heading_deg") val headingDeg: Double? = null,
    @SerialName("altitude_m") val altitudeM: Double? = null,
    val source: PointSource = PointSource.UNKNOWN,
    @SerialName("is_mock") val isMock: Boolean = false,
)

@Serializable
data class DeviceInfo(
    @SerialName("app_version") val appVersion: String? = null,
    @SerialName("battery_level") val batteryLevel: Int? = null,
    @SerialName("pending_points") val pendingPoints: Int? = null,
    /** The phone's clock when sending; the server compares it with its own. */
    @SerialName("device_time") @Serializable(InstantSerializer::class) val deviceTime: Instant? = null,
)

@Serializable
data class PointBatch(
    @SerialName("batch_id") val batchId: String,
    @SerialName("shift_id") val shiftId: String,
    val points: List<GpsPoint>,
    val device: DeviceInfo? = null,
) {
    companion object {
        /** Server-side limit (PointBatchIn.points max_length). */
        const val MAX_POINTS = 500
    }
}

@Serializable
data class RejectedPoint(
    @SerialName("client_point_id") val clientPointId: String,
    val reason: String,
)

@Serializable
data class PointBatchResult(
    @SerialName("batch_id") val batchId: String,
    val accepted: Int,
    val duplicates: Int,
    val rejected: List<RejectedPoint> = emptyList(),
    val replayed: Boolean = false,
)

/** Device-side tracking events (server TrackingEventType). */
enum class TrackingEventType {
    TRACKING_STARTED,
    TRACKING_STOPPED,
    PERMISSION_GRANTED,
    PERMISSION_DENIED,
    BACKGROUND_PERMISSION_DENIED,
    LOCATION_DISABLED,
    LOCATION_ENABLED,
    GPS_SIGNAL_LOST,
    GPS_SIGNAL_RESTORED,
    BATTERY_OPTIMIZATION_ENABLED,
    SERVICE_RESTARTED,
    OFFLINE_QUEUE_BACKLOG,
}

@Serializable
data class TrackingEvent(
    @SerialName("client_event_id") val clientEventId: String,
    @SerialName("event_type") val eventType: TrackingEventType,
    @SerialName("occurred_at") @Serializable(InstantSerializer::class) val occurredAt: Instant,
    @SerialName("shift_id") val shiftId: String? = null,
    val details: JsonObject? = null,
)

@Serializable
data class TrackingEventsRequest(val events: List<TrackingEvent>) {
    companion object {
        /** Server-side limit (TrackingEventsIn.events max_length). */
        const val MAX_EVENTS = 200
    }
}

@Serializable
data class TrackingEventsResult(val accepted: Int, val duplicates: Int)

@Serializable
data class ServerTrackingStatus(
    @SerialName("shift_id") val shiftId: String? = null,
    val state: String,
    @SerialName("last_point_recorded_at") @Serializable(InstantSerializer::class)
    val lastPointRecordedAt: Instant? = null,
    @SerialName("last_point_received_at") @Serializable(InstantSerializer::class)
    val lastPointReceivedAt: Instant? = null,
)

// --- Daily workflow: day-off, start photo, close-out, cash account ------------

@Serializable
data class PersonRef(
    val id: String,
    @SerialName("full_name") val fullName: String,
)

@Serializable
data class DayOff(
    val id: String,
    @Serializable(LocalDateSerializer::class) val day: LocalDate,
    val note: String? = null,
    val source: String,
    @SerialName("created_at") @Serializable(InstantSerializer::class) val createdAt: Instant,
)

@Serializable
data class DayOffRequest(val note: String? = null)

@Serializable
data class PhotoUpload(
    @SerialName("attachment_id") val attachmentId: String,
    @SerialName("created_at") @Serializable(InstantSerializer::class) val createdAt: Instant,
)

/** «تقفيل الوردية». Money and quantities travel as decimal strings; zero means none. */
@Serializable
data class CloseoutRequest(
    @SerialName("end_odometer_km") val endOdometerKm: Int,
    @SerialName("collection_amount") val collectionAmount: String,
    /** Part of the collection earned on ride-hailing; sent only for mixed shifts. */
    @SerialName("ride_hailing_amount") val rideHailingAmount: String? = null,
    @SerialName("gas_quantity") val gasQuantity: String? = null,
    @SerialName("gas_amount") val gasAmount: String = "0",
    @SerialName("gasoline_quantity") val gasolineQuantity: String? = null,
    @SerialName("gasoline_amount") val gasolineAmount: String = "0",
    @SerialName("toll_amount") val tollAmount: String,
    @SerialName("maintenance_kind") val maintenanceKind: String = "NONE",
    @SerialName("maintenance_amount") val maintenanceAmount: String = "0",
    @SerialName("maintenance_note") val maintenanceNote: String? = null,
    /** «+ إضافة مصروف» lines; only for vehicles that share profit. */
    val items: List<CloseoutItem> = emptyList(),
    /** «إجازة»: a day off on which the vehicle still worked part of the day. */
    @SerialName("day_off") val dayOff: Boolean = false,
    val notes: String? = null,
    @SerialName("client_entry_id") val clientEntryId: String? = null,
    @SerialName("recorded_at") val recordedAt: String? = null,
)

@Serializable
data class CloseoutItem(
    @SerialName("category_id") val categoryId: String,
    /** SHARED_OPERATING, OWNER_MAINTENANCE or DRIVER_ONLY. */
    val scope: String,
    val amount: String,
    val notes: String? = null,
)

/** What the close-out form offers for a vehicle; the defaults are the plain form. */
@Serializable
data class CloseoutOptions(
    @SerialName("profit_sharing") val profitSharing: Boolean = false,
    /** The collection is the revenue: no platform statement, so no ride-hailing part is asked. */
    @SerialName("driver_entered") val driverEntered: Boolean = false,
    val categories: List<CloseoutCategory> = emptyList(),
)

@Serializable
data class CloseoutCategory(
    val id: String,
    val code: String,
    val name: String,
    @SerialName("default_scope") val defaultScope: String,
)

@Serializable
data class CloseoutLine(
    val key: String,
    val label: String,
    val quantity: String? = null,
    val unit: String? = null,
    val amount: String,
    @SerialName("record_status") val recordStatus: String? = null,
    /** The expense record behind an extra item; its photo is uploaded to it. */
    @SerialName("expense_id") val expenseId: String? = null,
    val deducted: Boolean,
)

@Serializable
data class CashCollection(
    val id: String,
    val amount: String,
    @SerialName("collected_at") @Serializable(InstantSerializer::class) val collectedAt: Instant,
    val note: String? = null,
    @SerialName("collected_by") val collectedBy: PersonRef? = null,
    @SerialName("voided_at") @Serializable(InstantSerializer::class) val voidedAt: Instant? = null,
)

@Serializable
data class Closeout(
    val id: String,
    @SerialName("shift_id") val shiftId: String,
    val vehicle: VehicleRef,
    @SerialName("service_date") @Serializable(LocalDateSerializer::class) val serviceDate: LocalDate,
    @SerialName("submitted_at") @Serializable(InstantSerializer::class) val submittedAt: Instant,
    @SerialName("operation_label") val operationLabel: String,
    @SerialName("end_odometer_km") val endOdometerKm: Int,
    @SerialName("collection_amount") val collectionAmount: String,
    val lines: List<CloseoutLine> = emptyList(),
    @SerialName("net_amount") val netAmount: String,
    @SerialName("carried_before") val carriedBefore: String,
    @SerialName("total_due") val totalDue: String,
    val collected: String,
    val remaining: String,
    /** WAITING, PARTIAL, COLLECTED or NOTHING_DUE. */
    val status: String,
    val collections: List<CashCollection> = emptyList(),
)

@Serializable
data class AccountDay(
    @Serializable(LocalDateSerializer::class) val day: LocalDate,
    /** CLOSEOUT, DAY_OFF or COLLECTION (an older remainder handed over). */
    val kind: String,
    val closeout: Closeout? = null,
    @SerialName("day_off") val dayOff: DayOff? = null,
    val collection: CashCollection? = null,
)

@Serializable
data class SentItem(
    val category: CloseoutCategory,
    val scope: String,
    val amount: String,
    val notes: String? = null,
)

@Serializable
data class SentValues(
    @SerialName("collection_amount") val collectionAmount: String? = null,
    @SerialName("ride_hailing_amount") val rideHailingAmount: String? = null,
    @SerialName("gas_quantity") val gasQuantity: String? = null,
    @SerialName("gas_amount") val gasAmount: String? = null,
    @SerialName("gasoline_quantity") val gasolineQuantity: String? = null,
    @SerialName("gasoline_amount") val gasolineAmount: String? = null,
    @SerialName("toll_amount") val tollAmount: String? = null,
    @SerialName("maintenance_kind") val maintenanceKind: String = "NONE",
    @SerialName("maintenance_amount") val maintenanceAmount: String? = null,
    @SerialName("maintenance_note") val maintenanceNote: String? = null,
    val items: List<SentItem> = emptyList(),
    @SerialName("day_off") val dayOff: Boolean = false,
)

/** A close-out the office sent back: the driver corrects it and sends it again. */
@Serializable
data class ReturnedCloseout(
    @SerialName("shift_id") val shiftId: String,
    @Serializable(LocalDateSerializer::class) val day: LocalDate,
    @SerialName("vehicle_id") val vehicleId: String,
    val vehicle: String,
    @SerialName("plate_number") val plateNumber: String,
    @SerialName("end_odometer_km") val endOdometerKm: Int,
    @SerialName("asks_ride_hailing") val asksRideHailing: Boolean = false,
    val reason: String,
    /** What was sent the first time, to fill the form with. */
    val sent: SentValues? = null,
) {
    /** The ended shift the close-out form needs (it may be from an earlier day). */
    fun asShift(): Shift = Shift(
        id = shiftId,
        vehicle = VehicleRef(vehicleId, vehicle, plateNumber),
        status = "COMPLETED",
        endOdometerKm = endOdometerKm,
    )
}

/** «حسابي مع الإدارة». */
@Serializable
data class CashAccount(
    val outstanding: String,
    @SerialName("date_from") @Serializable(LocalDateSerializer::class) val dateFrom: LocalDate,
    @SerialName("date_to") @Serializable(LocalDateSerializer::class) val dateTo: LocalDate,
    @SerialName("due_total") val dueTotal: String,
    @SerialName("collected_total") val collectedTotal: String,
    @SerialName("day_off_days") val dayOffDays: Int,
    val days: List<AccountDay> = emptyList(),
    @SerialName("today_day_off") val todayDayOff: DayOff? = null,
    @SerialName("today_closeout") val todayCloseout: Closeout? = null,
    val returned: List<ReturnedCloseout> = emptyList(),
)
