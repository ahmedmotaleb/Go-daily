package com.godaily.driver.ui

import android.app.Application
import android.net.Uri
import android.os.Build
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import com.godaily.driver.container
import com.godaily.driver.core.api.ApiError
import com.godaily.driver.core.api.CashAccount
import com.godaily.driver.core.api.CloseoutOptions
import com.godaily.driver.core.api.DayOffRequest
import com.godaily.driver.core.api.DriverCatalog
import com.godaily.driver.core.api.DriverMe
import com.godaily.driver.core.api.DriverVehicle
import com.godaily.driver.core.api.FuelEntryRequest
import com.godaily.driver.core.api.LoginRequest
import com.godaily.driver.core.api.ReturnedCloseout
import com.godaily.driver.core.api.Shift
import com.godaily.driver.core.api.StartSessionRequest
import com.godaily.driver.core.api.StartShiftRequest
import com.godaily.driver.core.cash.CloseoutCheck
import com.godaily.driver.core.cash.CloseoutDraft
import com.godaily.driver.core.account.PasswordCheck
import com.godaily.driver.core.account.checkPasswordChange
import com.godaily.driver.core.cash.checkCloseout
import com.godaily.driver.core.cash.mixesRideHailing
import com.godaily.driver.core.cash.toDraft
import com.godaily.driver.core.sync.EntryState
import com.godaily.driver.core.sync.PendingShiftEnd
import com.godaily.driver.core.sync.QueuedEntry
import com.godaily.driver.core.sync.ReceiptStatus
import com.godaily.driver.core.sync.receiptStatus
import com.godaily.driver.core.text.DecimalInput
import com.godaily.driver.core.text.OdometerInput
import com.godaily.driver.core.text.normalizeDigits
import com.godaily.driver.core.text.parseOdometer
import com.godaily.driver.core.text.parsePositiveDecimal
import com.godaily.driver.core.tracking.TrackingStatus
import com.godaily.driver.receipt.ReceiptPhotos
import com.godaily.driver.sync.SyncScheduler
import com.godaily.driver.tracking.TrackingController
import com.godaily.driver.tracking.TrackingMonitor
import java.io.IOException
import java.time.Instant
import java.util.UUID
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch

enum class Screen { LOADING, LOGIN, HOME }

sealed interface Dialog {
    data class StartShift(val planned: Shift?) : Dialog

    data object DayOff : Dialog

    data object ChangeOperation : Dialog

    data object RecordFuel : Dialog
}

data class UiState(
    val screen: Screen = Screen.LOADING,
    val driverName: String? = null,
    val me: DriverMe? = null,
    val catalog: DriverCatalog? = null,
    val today: List<Shift> = emptyList(),
    val active: Shift? = null,
    val tracking: TrackingStatus? = null,
    val pendingEnd: Boolean = false,
    val dialog: Dialog? = null,
    val showPermissions: Boolean = false,
    /** The "حالة التتبع" screen is open over the home screen. */
    val showTracking: Boolean = false,
    /** «حسابي مع الإدارة», today's day-off and close-out (null until loaded). */
    val account: CashAccount? = null,
    val showAccount: Boolean = false,
    /** The shift whose close-out screen is open (active, or ended without a close-out). */
    val closeoutShift: Shift? = null,
    val closeoutDraft: CloseoutDraft = CloseoutDraft(),
    val closeoutErrors: Map<String, String> = emptyMap(),
    /** Extra expenses and rules for [closeoutOptionsVehicleId]; the plain form until loaded. */
    val closeoutOptions: CloseoutOptions = CloseoutOptions(),
    val closeoutOptionsVehicleId: String? = null,
    /** The close-out on screen was sent back by the office. */
    val closeoutReturned: ReturnedCloseout? = null,
    /** Fuel entries and close-outs kept on the phone (U45), newest first. */
    val entries: List<QueuedEntry> = emptyList(),
    val busy: Boolean = false,
    val refreshing: Boolean = false,
    /** Last refresh failed for lack of connectivity: data may be outdated. */
    val stale: Boolean = false,
    val message: String? = null,
    val dialogError: String? = null,
    val loginError: String? = null,
    /** Error on «غيّر كلمة المرور» (office-set password, security audit L10). */
    val passwordError: String? = null,
)

class MainViewModel(app: Application) : AndroidViewModel(app) {
    private val c = app.container
    private val _state = MutableStateFlow(UiState())
    val state: StateFlow<UiState> = _state

    // One idempotency key per user intent, reused when the same action is
    // retried, so a lost response never creates a second shift or session.
    private var startShiftKey: String? = null
    private var sessionKey: String? = null
    private var fuelKey: String? = null
    private var dayOffKey: String? = null
    private var closeoutKey: String? = null
    private var closeoutKeyShiftId: String? = null
    private var cancelDayOffKey: String? = null
    // Ending a session: the key belongs to that session (another session gets a new one).
    private var endSessionKey: Pair<String, String>? = null

    // The start photo is uploaded once per capture, so a retried start sends the same id.
    private var startPhoto: Pair<Uri, String>? = null

    // Until the server confirms the start photo: its key and the exact bytes sent, so a
    // retry after a lost response is a replay (the server refuses a key with other bytes).
    private var startPhotoUpload: PhotoAttempt? = null

    private class PhotoAttempt(val uri: Uri, val key: String, val bytes: ByteArray)

    init {
        if (c.tokenStore.isLoggedIn()) {
            _state.update {
                it.copy(screen = Screen.HOME, driverName = c.tokenStore.driverName, pendingEnd = hasPendingEnd())
            }
            refresh()
        } else {
            _state.update { it.copy(screen = Screen.LOGIN) }
        }
        viewModelScope.launch { TrackingMonitor.status.collect { s -> _state.update { it.copy(tracking = s) } } }
        viewModelScope.launch {
            c.syncer.sessionExpired.collect { expired -> if (expired) onSessionExpired() }
        }
        viewModelScope.launch {
            c.syncer.lastReport.collect { report ->
                if (report == null) return@collect
                _state.update { it.copy(pendingEnd = hasPendingEnd()) }
                loadEntries()
                if (report.entriesSent > 0 || report.entriesFailed > 0) refresh()
                when {
                    report.endedShift != null -> {
                        _state.update { it.copy(message = "تم إنهاء الوردية وإرسال بياناتها") }
                        refresh()
                    }
                    report.shiftEndError != null -> {
                        _state.update { it.copy(message = report.shiftEndError) }
                        refresh()
                    }
                }
            }
        }
    }

    private fun hasPendingEnd() = c.shiftState.pendingEndShiftId != null

    private suspend fun loadEntries() {
        val entries = c.entryQueue.all()
        _state.update { it.copy(entries = entries) }
    }

    /** Hides an entry the server refused (the driver has seen the reason). */
    fun dismissEntry(clientId: String) {
        viewModelScope.launch {
            val entry = c.entryQueue.all().firstOrNull { it.clientId == clientId }
            // A refused entry, or an accepted one whose receipt photo was refused
            // (the office already holds the entry): the driver has seen the reason.
            if (entry?.state == EntryState.FAILED || entry?.receiptStatus() == ReceiptStatus.REFUSED) {
                c.entryQueue.remove(clientId)
            }
            loadEntries()
        }
    }

    /** Re-evaluates tracking health while the app is visible. */
    fun checkTracking() {
        viewModelScope.launch { c.health.check() }
    }

    fun consumeMessage() = _state.update { it.copy(message = null) }

    /** Replace the office-set password; recording is blocked until this succeeds. */
    fun changePassword(current: String, new: String, confirm: String) {
        val request = when (val check = checkPasswordChange(current, new, confirm)) {
            is PasswordCheck.Invalid -> {
                _state.update { it.copy(passwordError = check.errors.values.first()) }
                return
            }
            is PasswordCheck.Valid -> check.request
        }
        busy {
            try {
                c.api.changePassword(request)
                _state.update { it.copy(passwordError = null, me = it.me?.copy(mustChangePassword = false)) }
                refresh()
            } catch (e: ApiError) {
                _state.update { it.copy(passwordError = e.message) }
            }
        }
    }

    fun login(phone: String, password: String) {
        if (phone.isBlank() || password.isEmpty()) {
            _state.update { it.copy(loginError = "أدخل رقم الهاتف وكلمة المرور") }
            return
        }
        busy {
            try {
                val res = c.api.login(
                    LoginRequest(phone = normalizeDigits(phone).trim(), password = password, deviceName = Build.MODEL),
                )
                c.tokenStore.save(res.accessToken, res.expiresAt, res.user.fullName)
                c.syncer.onLoggedIn()
                _state.update {
                    it.copy(screen = Screen.HOME, driverName = res.user.fullName, loginError = null)
                }
                refresh()
                SyncScheduler.syncSoon(getApplication())
            } catch (e: ApiError) {
                _state.update { it.copy(loginError = e.message) }
            }
        }
    }

    fun refresh() {
        viewModelScope.launch {
            _state.update { it.copy(refreshing = true) }
            try {
                coroutineScope {
                    val me = async { c.api.me() }
                    val catalog = async { c.api.catalog() }
                    val today = async { c.api.todayShifts() }
                    // The account is secondary: the home screen works without it.
                    val account = async {
                        try {
                            c.api.account()
                        } catch (e: ApiError) {
                            if (e is ApiError.Unauthorized) throw e
                            null
                        }
                    }
                    val driver = me.await()
                    _state.update {
                        it.copy(
                            me = driver,
                            driverName = driver.fullName,
                            catalog = catalog.await(),
                            today = today.await(),
                            active = driver.activeShift,
                            account = account.await() ?: it.account,
                            stale = false,
                        )
                    }
                    reconcile(driver.activeShift)
                    // Kept for the end of the shift, when there may be no connection.
                    driver.activeShift?.let { loadCloseoutOptions(it.vehicle.id, null) }
                }
            } catch (_: ApiError.Unauthorized) {
                onSessionExpired()
            } catch (e: ApiError) {
                _state.update {
                    it.copy(stale = e is ApiError.Network, message = if (e is ApiError.Network) null else e.message)
                }
            } finally {
                _state.update { it.copy(refreshing = false, pendingEnd = hasPendingEnd()) }
                loadEntries()
            }
        }
    }

    /** Aligns the local work context (and tracking) with the server. */
    private fun reconcile(active: Shift?) {
        val app = getApplication<Application>()
        when {
            // Ended on the phone; the end request is queued. Do not resume tracking.
            active != null && active.id == c.shiftState.pendingEndShiftId -> Unit
            active != null -> {
                c.shiftState.setActive(active)
                if (c.device.hasFineLocation()) TrackingController.start(app)
            }
            c.shiftState.activeShiftId != null -> {
                // Ended or cancelled from the office.
                c.shiftState.clearActive()
                TrackingController.stop(app)
            }
        }
    }

    fun openStartShift(planned: Shift? = null) {
        if (!c.shiftState.disclosureAccepted || !c.device.hasFineLocation()) {
            _state.update { it.copy(showPermissions = true) }
            return
        }
        startShiftKey = UUID.randomUUID().toString()
        _state.update { it.copy(dialog = Dialog.StartShift(planned), dialogError = null) }
    }

    fun openDayOff() {
        dayOffKey = UUID.randomUUID().toString()
        _state.update { it.copy(dialog = Dialog.DayOff, dialogError = null) }
    }

    fun showAccount(show: Boolean) = _state.update { it.copy(showAccount = show) }

    /** «إنهاء وتقفيل الوردية» for the running shift, or a close-out still missing for an ended one. */
    fun openCloseout(shift: Shift, returned: ReturnedCloseout? = null) {
        val day = returned?.day?.toString()
        viewModelScope.launch { loadCloseoutOptions(shift.vehicle.id, day) }
        // Same shift, same key: a retry after a lost response replays instead of failing.
        val otherShift = closeoutKeyShiftId != shift.id
        if (otherShift) {
            closeoutKey = UUID.randomUUID().toString()
            closeoutKeyShiftId = shift.id
        }
        _state.update {
            val sameVehicle = it.closeoutOptionsVehicleId == shift.vehicle.id
            it.copy(
                closeoutShift = shift,
                closeoutReturned = returned,
                // What was typed for one shift never carries over to another.
                // A returned one opens with what was sent, unless it is already being corrected.
                closeoutDraft = when {
                    !otherShift && it.closeoutDraft != CloseoutDraft() -> it.closeoutDraft
                    else -> returned?.sent?.toDraft() ?: CloseoutDraft()
                },
                closeoutErrors = emptyMap(),
                closeoutOptions = if (sameVehicle) it.closeoutOptions else CloseoutOptions(),
                closeoutOptionsVehicleId = shift.vehicle.id,
            )
        }
    }

    /** Secondary: without them the close-out is the plain form, and the office can add the rest. */
    private suspend fun loadCloseoutOptions(vehicleId: String, day: String?) {
        val options = try {
            c.api.closeoutOptions(vehicleId, day)
        } catch (_: ApiError) {
            return
        }
        _state.update {
            // Another vehicle's form was opened meanwhile.
            if (it.closeoutShift != null && it.closeoutShift.vehicle.id != vehicleId) {
                it
            } else {
                it.copy(closeoutOptions = options, closeoutOptionsVehicleId = vehicleId)
            }
        }
    }

    fun closeCloseout() = _state.update { it.copy(closeoutShift = null, closeoutErrors = emptyMap()) }

    fun editCloseout(draft: CloseoutDraft) = _state.update { it.copy(closeoutDraft = draft) }

    fun registerDayOff(note: String) {
        val key = dayOffKey ?: UUID.randomUUID().toString().also { dayOffKey = it }
        busy {
            try {
                c.api.registerDayOff(DayOffRequest(note.trim().ifEmpty { null }), key)
                dayOffKey = null
                _state.update { it.copy(dialog = null, message = "تم تسجيل اليوم إجازة وظهر للإدارة") }
                refresh()
            } catch (e: ApiError) {
                _state.update { it.copy(dialogError = e.message) }
            }
        }
    }

    fun cancelDayOff() {
        val key = cancelDayOffKey ?: UUID.randomUUID().toString().also { cancelDayOffKey = it }
        busy {
            try {
                c.api.cancelDayOff(key)
                cancelDayOffKey = null
                _state.update { it.copy(message = "تم إلغاء الإجازة") }
                refresh()
            } catch (e: ApiError) {
                _state.update { it.copy(message = e.message) }
            }
        }
    }

    /**
     * The close-out is saved on the phone first (U45) and sent under one id
     * until the server accepts it, so a lost response, a closed app or days
     * offline never record it twice. Offline, the shift ends on the phone now
     * (tracking stops) and both are sent when the internet is back.
     */
    fun submitCloseout(receipt: Uri?) {
        val st = _state.value
        val shift = st.closeoutShift ?: return
        val fixedEnd = if (shift.isActive) null else shift.endOdometerKm
        val checked = when (val check = checkCloseout(
            st.closeoutDraft,
            shift.startOdometerKm,
            fixedEnd,
            mixedRideHailing = mixesRideHailing(shift) || st.closeoutReturned?.asksRideHailing == true,
            options = st.closeoutOptions,
        )) {
            is CloseoutCheck.Invalid -> {
                _state.update { it.copy(closeoutErrors = check.errors) }
                return
            }
            is CloseoutCheck.Valid -> check.request
        }
        val key = closeoutKey ?: UUID.randomUUID().toString().also { closeoutKey = it }
        val request = checked.copy(clientEntryId = key, recordedAt = Instant.now().toString())
        val app = getApplication<Application>()
        busy {
            val itemPhotos = mutableMapOf<Int, String>()
            val receiptPath = try {
                if (st.closeoutOptions.profitSharing) {
                    st.closeoutDraft.items.forEachIndexed { i, item ->
                        item.photo?.let { itemPhotos[i] = ReceiptPhotos.keep(app, Uri.parse(it), "$key-$i") }
                    }
                }
                receipt?.let { ReceiptPhotos.keep(app, it, key) }
            } catch (e: IOException) {
                _state.update { it.copy(closeoutErrors = mapOf("form" to (e.message ?: "تعذر قراءة صورة الإيصال"))) }
                return@busy
            }
            c.entryQueue.add(
                QueuedEntry.closeout(
                    shift.id,
                    request,
                    "تقفيل الوردية — ${shift.vehicle.plateNumber}",
                    receiptPath,
                    Instant.now(),
                    itemPhotos,
                ),
            )
            // Also sends the shift's queued points first, so the path is complete.
            c.syncer.syncNow()
            val saved = c.entryQueue.all().firstOrNull { it.clientId == key }
            when (saved?.state) {
                EntryState.FAILED -> {
                    // Refused as sent: nothing was recorded; the form stays open to correct it.
                    c.entryQueue.remove(key)
                    _state.update { it.copy(closeoutErrors = mapOf("form" to (saved?.lastError ?: "تعذر الإرسال"))) }
                }
                EntryState.SYNCED -> {
                    closeoutKey = null
                    if (shift.isActive) {
                        c.shiftState.clearActive()
                        TrackingController.stop(app)
                    }
                    ReceiptPhotos.clearCache(app)
                    finishCloseout(
                        shift,
                        when {
                            saved?.receiptPath != null && !saved.receiptDone ->
                                "تم إرسال تقفيل اليوم — ستُرفع صورة الإيصال تلقائيًا"
                            saved?.receiptPath != null && saved.lastError != null ->
                                "تم إرسال التقفيل، لكن تعذر رفع صورة الإيصال — سلّم الإيصال للمكتب"
                            else -> "تم إرسال تقفيل اليوم — التتبع متوقف"
                        },
                    )
                    refresh()
                }
                else -> {
                    closeoutKey = null
                    if (shift.isActive) endLocally(shift, request.endOdometerKm, null)
                    ReceiptPhotos.clearCache(app)
                    SyncScheduler.syncSoon(app)
                    finishCloseout(shift, "لا يوجد اتصال — حُفظ التقفيل على الهاتف وتوقف التتبع، وسيُرسل تلقائيًا عند عودة الإنترنت")
                }
            }
            loadEntries()
        }
    }

    private fun finishCloseout(shift: Shift, message: String) = _state.update {
        it.copy(
            closeoutShift = null,
            closeoutDraft = CloseoutDraft(),
            closeoutReturned = null,
            closeoutErrors = emptyMap(),
            active = if (shift.isActive) null else it.active,
            message = message,
        )
    }

    fun openChangeOperation() {
        sessionKey = UUID.randomUUID().toString()
        _state.update { it.copy(dialog = Dialog.ChangeOperation, dialogError = null) }
    }

    fun openFuel() {
        fuelKey = UUID.randomUUID().toString()
        _state.update { it.copy(dialog = Dialog.RecordFuel, dialogError = null) }
    }

    fun closeDialog() {
        if (_state.value.dialog == Dialog.RecordFuel) clearFuelPhotos()
        _state.update { it.copy(dialog = null, dialogError = null) }
    }

    /** Photos already attached to a close-out being typed live in the same cache; keep those. */
    private fun clearFuelPhotos() {
        if (_state.value.closeoutDraft.items.none { it.photo != null }) {
            ReceiptPhotos.clearCache(getApplication<Application>())
        }
    }

    fun showDialogError(message: String) = _state.update { it.copy(dialogError = message) }

    /**
     * Saved on the phone first (U45) with its own id and the shift it belongs
     * to, then sent; offline it is sent automatically later, even after the
     * shift ended. A refusal leaves the form open with the server's reason.
     */
    fun recordFuel(
        fuelTypeId: String?,
        quantity: String,
        total: String,
        odometer: String,
        paidByDriver: Boolean,
        receipt: Uri?,
    ) {
        val shift = _state.value.active
        if (shift == null) {
            _state.update { it.copy(dialogError = "سجّل الوقود أثناء وردية نشطة") }
            return
        }
        if (fuelTypeId == null) {
            _state.update { it.copy(dialogError = "اختر نوع الوقود أو الزيت") }
            return
        }
        val qty = parsePositiveDecimal(quantity, 3, "الكمية")
        val amount = parsePositiveDecimal(total, 2, "المبلغ")
        val odometerKm = if (odometer.isBlank()) null else parseOdometer(odometer)
        val error = listOf(qty, amount).filterIsInstance<DecimalInput.Invalid>().firstOrNull()?.message
            ?: (odometerKm as? OdometerInput.Invalid)?.message
        if (error != null) {
            _state.update { it.copy(dialogError = error) }
            return
        }
        val key = fuelKey ?: UUID.randomUUID().toString().also { fuelKey = it }
        // Only a fix the tracking service recorded in the last two minutes:
        // where the phone is now (the station), never an older or guessed one.
        val position = TrackingMonitor.position.value?.freshAt(System.currentTimeMillis())
        val request = FuelEntryRequest(
            fuelTypeId = fuelTypeId,
            quantity = (qty as DecimalInput.Valid).value,
            totalAmount = (amount as DecimalInput.Valid).value,
            odometerKm = (odometerKm as? OdometerInput.Valid)?.km,
            paidBy = if (paidByDriver) "DRIVER" else "COMPANY",
            latitude = position?.latitude,
            longitude = position?.longitude,
            locationAccuracyM = position?.accuracyM,
            clientEntryId = key,
            shiftId = shift.id,
            recordedAt = Instant.now().toString(),
        )
        val name = _state.value.catalog?.fuelTypes?.firstOrNull { it.id == fuelTypeId }?.nameAr ?: "وقود"
        val app = getApplication<Application>()
        busy {
            val receiptPath = try {
                receipt?.let { ReceiptPhotos.keep(app, it, key) }
            } catch (e: IOException) {
                _state.update { it.copy(dialogError = e.message ?: "تعذر قراءة صورة الإيصال") }
                return@busy
            }
            c.entryQueue.add(
                QueuedEntry.fuel(request, "$name ${request.quantity} — ${request.totalAmount} ج.م", receiptPath, Instant.now()),
            )
            c.syncer.syncNow()
            val saved = c.entryQueue.all().firstOrNull { it.clientId == key }
            fuelKey = null
            when (saved?.state) {
                EntryState.FAILED -> {
                    c.entryQueue.remove(key)
                    _state.update { it.copy(dialogError = saved?.lastError ?: "تعذر الإرسال") }
                }
                EntryState.SYNCED -> {
                    closeDialog()
                    val message = when {
                        saved?.receiptPath != null && !saved.receiptDone ->
                            "تم تسجيل الوقود — ستُرفع صورة الإيصال تلقائيًا"
                        saved?.receiptPath != null && saved.lastError != null ->
                            "تم تسجيل الوقود، لكن لم تُرفع صورة الإيصال: ${saved.lastError}"
                        else -> "تم تسجيل الوقود — بانتظار مراجعة الإدارة"
                    }
                    _state.update { it.copy(message = message) }
                }
                else -> {
                    closeDialog()
                    SyncScheduler.syncSoon(app)
                    _state.update {
                        it.copy(message = "لا يوجد اتصال — حُفظ الوقود على الهاتف وسيُرسل تلقائيًا عند عودة الإنترنت")
                    }
                }
            }
            loadEntries()
        }
    }

    fun startShift(
        vehicle: DriverVehicle,
        odometer: String,
        planned: Shift?,
        operationTypeId: String?,
        routeId: String?,
        photo: Uri?,
    ) {
        val reading = parseOdometer(odometer, vehicle.lastOdometerKm)
        if (reading is OdometerInput.Invalid) {
            _state.update { it.copy(dialogError = reading.message) }
            return
        }
        if (photo == null) {
            _state.update { it.copy(dialogError = "صوّر العداد أولًا لبدء الوردية") }
            return
        }
        val km = (reading as OdometerInput.Valid).km
        val key = startShiftKey ?: UUID.randomUUID().toString().also { startShiftKey = it }
        val app = getApplication<Application>()
        busy {
            try {
                val photoId = startPhoto?.takeIf { it.first == photo }?.second
                    ?: uploadStartPhoto(app, photo).also { startPhoto = photo to it }
                val shift = c.api.startShift(
                    StartShiftRequest(vehicle.id, km, planned?.id, operationTypeId, routeId, photoId),
                    key,
                )
                startShiftKey = null
                startPhoto = null
                startPhotoUpload = null
                clearFuelPhotos()
                c.shiftState.setActive(shift)
                TrackingController.start(app)
                _state.update {
                    it.copy(active = shift, dialog = null, message = "بدأت الوردية — تتبع الموقع يعمل الآن")
                }
                refresh()
            } catch (e: IOException) {
                _state.update { it.copy(dialogError = e.message ?: "تعذر قراءة صورة العداد") }
            } catch (e: ApiError) {
                // A stale or refused photo is taken again on the next attempt.
                if (e is ApiError.Rejected) {
                    startPhoto = null
                    startPhotoUpload = null
                }
                _state.update { it.copy(dialogError = e.message) }
            }
        }
    }

    /** Uploads the start photo under one key per capture; a retry resends the same bytes. */
    private suspend fun uploadStartPhoto(app: Application, photo: Uri): String {
        val attempt = startPhotoUpload?.takeIf { it.uri == photo }
            ?: PhotoAttempt(photo, UUID.randomUUID().toString(), ReceiptPhotos.prepare(app, photo))
                .also { startPhotoUpload = it }
        return c.api.uploadOdometerPhoto(attempt.bytes, attempt.key).attachmentId
    }

    fun endShift(odometer: String, notes: String) {
        val shift = _state.value.active ?: return
        val reading = parseOdometer(odometer, shift.startOdometerKm)
        if (reading is OdometerInput.Invalid) {
            _state.update { it.copy(dialogError = reading.message) }
            return
        }
        val km = (reading as OdometerInput.Valid).km
        val app = getApplication<Application>()
        endLocally(shift, km, notes.trim().ifEmpty { null })
        _state.update { it.copy(dialog = null, pendingEnd = true, message = "جارٍ إنهاء الوردية…") }
        viewModelScope.launch {
            val report = c.syncer.syncNow()
            if (report.endedShift == null && report.shiftEndError == null) {
                SyncScheduler.syncSoon(app)
                _state.update {
                    it.copy(message = "لا يوجد اتصال — توقف التتبع وسيتم إرسال إنهاء الوردية تلقائيًا عند عودة الإنترنت")
                }
            }
        }
    }

    /**
     * Durable first, then the work context ends: tracking stops now even if
     * the server cannot be reached yet. Queued points still upload.
     */
    private fun endLocally(shift: Shift, km: Int, notes: String?) {
        c.shiftState.savePendingEnd(PendingShiftEnd(shift.id, km, notes, UUID.randomUUID().toString(), Instant.now()))
        c.shiftState.clearActive()
        TrackingController.stop(getApplication())
        _state.update { it.copy(pendingEnd = true) }
    }

    fun retrySync() {
        viewModelScope.launch {
            val report = c.syncer.syncNow()
            if (report.error is ApiError.Network) {
                _state.update { it.copy(message = "لا يوجد اتصال بالإنترنت حاليًا") }
            }
        }
    }

    fun startSession(operationTypeId: String?, routeId: String?) {
        val shift = _state.value.active ?: return
        if (operationTypeId == null) {
            _state.update { it.copy(dialogError = "اختر نوع التشغيل") }
            return
        }
        val key = sessionKey ?: UUID.randomUUID().toString().also { sessionKey = it }
        busy {
            try {
                c.api.startSession(shift.id, StartSessionRequest(operationTypeId, routeId), key)
                sessionKey = null
                _state.update { it.copy(dialog = null, message = "تم تغيير التشغيل الحالي") }
                refresh()
            } catch (e: ApiError) {
                _state.update { it.copy(dialogError = e.message) }
            }
        }
    }

    fun endSession() {
        val session = _state.value.active?.activeSession ?: return
        val key = endSessionKey?.takeIf { it.first == session.id }?.second
            ?: UUID.randomUUID().toString().also { endSessionKey = session.id to it }
        busy {
            try {
                c.api.endSession(session.id, key)
                endSessionKey = null
                _state.update { it.copy(message = "تم إنهاء التشغيل الحالي") }
                refresh()
            } catch (e: ApiError) {
                _state.update { it.copy(message = e.message) }
            }
        }
    }

    fun showPermissions(show: Boolean) = _state.update { it.copy(showPermissions = show) }

    fun showTracking(show: Boolean) = _state.update { it.copy(showTracking = show) }

    fun acceptDisclosure() {
        c.shiftState.disclosureAccepted = true
    }

    /** Called when the permission flow finishes: resume tracking if a shift is active. */
    fun permissionsUpdated() {
        _state.update { it.copy(showPermissions = false) }
        if (c.shiftState.activeShiftId != null && c.device.hasFineLocation()) {
            TrackingController.start(getApplication())
        }
        checkTracking()
    }

    fun restartTracking() {
        if (c.shiftState.activeShiftId == null) return
        if (!c.device.hasFineLocation()) {
            _state.update { it.copy(showPermissions = true) }
            return
        }
        TrackingController.start(getApplication())
        checkTracking()
    }

    fun logout() {
        if (c.shiftState.activeShiftId != null || hasPendingEnd()) {
            _state.update { it.copy(message = "أنهِ الوردية وأرسل بياناتها قبل تسجيل الخروج") }
            return
        }
        busy {
            if (c.pointQueue.pendingCount() > 0) {
                _state.update { it.copy(message = "توجد نقاط لم تُرسل بعد. اتصل بالإنترنت ثم أعد المحاولة") }
                retrySync()
                return@busy
            }
            try {
                c.api.logout()
            } catch (_: ApiError) {
                // The session is dropped locally either way.
            }
            c.tokenStore.clear()
            _state.value = UiState(screen = Screen.LOGIN)
        }
    }

    private fun onSessionExpired() {
        // Tracking of an active shift continues and points stay queued;
        // they upload after the driver logs in again.
        c.tokenStore.clear()
        _state.update {
            it.copy(screen = Screen.LOGIN, loginError = "انتهت الجلسة. سجّل الدخول مرة أخرى لإرسال بيانات الوردية.")
        }
    }

    private fun busy(block: suspend () -> Unit) {
        if (_state.value.busy) return
        viewModelScope.launch {
            _state.update { it.copy(busy = true) }
            try {
                block()
            } finally {
                _state.update { it.copy(busy = false) }
            }
        }
    }
}
