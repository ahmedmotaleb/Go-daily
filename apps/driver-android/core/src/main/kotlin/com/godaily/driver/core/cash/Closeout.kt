package com.godaily.driver.core.cash

import com.godaily.driver.core.api.CloseoutCategory
import com.godaily.driver.core.api.CloseoutItem
import com.godaily.driver.core.api.CloseoutOptions
import com.godaily.driver.core.api.CloseoutRequest
import com.godaily.driver.core.api.SentValues
import com.godaily.driver.core.api.Shift
import com.godaily.driver.core.text.OdometerInput
import com.godaily.driver.core.text.normalizeDigits
import com.godaily.driver.core.text.parseOdometer
import java.math.BigDecimal
import java.util.Locale

enum class MaintenanceKind { NONE, OIL_CHANGE, MAINTENANCE }

/** Who bears an expense; names match the API. */
enum class ExpenseScope(val label: String) {
    /** Deducted before the driver's and the company's shares. */
    SHARED_OPERATING("مشترك"),

    /** Deducted from the company's share only. */
    OWNER_MAINTENANCE("على المالك"),

    /** Fines and accidents: the driver's own, never deducted from the day. */
    DRIVER_ONLY("على السائق"),
}

/** One «+ إضافة مصروف» line as typed. */
data class ItemDraft(
    val category: CloseoutCategory? = null,
    val scope: ExpenseScope = ExpenseScope.SHARED_OPERATING,
    val amount: String = "",
    val note: String = "",
    /** Where the receipt photo is on the phone, until the close-out is saved. */
    val photo: String? = null,
) {
    /** Choosing a category also sets who usually bears it; the driver can change it. */
    fun withCategory(chosen: CloseoutCategory): ItemDraft = copy(
        category = chosen,
        scope = ExpenseScope.entries.firstOrNull { it.name == chosen.defaultScope } ?: scope,
    )
}

/** What the driver typed on «تقفيل الوردية» (raw text, as on screen). */
data class CloseoutDraft(
    val endOdometer: String = "",
    val collection: String = "",
    /** Part of [collection] earned on ride-hailing (asked only on mixed shifts). */
    val rideHailing: String = "",
    val gasQuantity: String = "",
    val gasAmount: String = "",
    val gasolineQuantity: String = "",
    val gasolineAmount: String = "",
    val toll: String = "",
    val maintenanceKind: MaintenanceKind = MaintenanceKind.NONE,
    val maintenanceAmount: String = "",
    val maintenanceNote: String = "",
    /** Vehicles that share profit: extra expenses replace the maintenance choice. */
    val items: List<ItemDraft> = emptyList(),
    val dayOff: Boolean = false,
)

/**
 * The form as it was sent, for a close-out the office returned. Photos are not
 * carried over: they belong to the cancelled records.
 */
fun SentValues.toDraft(): CloseoutDraft {
    fun typed(value: String?) = value?.toBigDecimalOrNull()?.stripTrailingZeros()?.toPlainString().orEmpty()
    fun optional(value: String?) = typed(value).takeIf { it != "0" }.orEmpty()
    return CloseoutDraft(
        collection = typed(collectionAmount),
        rideHailing = typed(rideHailingAmount),
        gasQuantity = optional(gasQuantity),
        gasAmount = optional(gasAmount),
        gasolineQuantity = optional(gasolineQuantity),
        gasolineAmount = optional(gasolineAmount),
        toll = typed(tollAmount),
        maintenanceKind = MaintenanceKind.entries.firstOrNull { it.name == maintenanceKind } ?: MaintenanceKind.NONE,
        maintenanceAmount = optional(maintenanceAmount),
        maintenanceNote = maintenanceNote.orEmpty(),
        items = items.map { item ->
            ItemDraft(
                category = item.category,
                scope = ExpenseScope.entries.firstOrNull { it.name == item.scope } ?: ExpenseScope.SHARED_OPERATING,
                amount = typed(item.amount),
                note = item.notes.orEmpty(),
            )
        },
        dayOff = dayOff,
    )
}

sealed interface CloseoutCheck {
    data class Valid(val request: CloseoutRequest) : CloseoutCheck

    /** Field (API name) → Arabic message. */
    data class Invalid(val errors: Map<String, String>) : CloseoutCheck
}

data class CloseoutTotals(
    val collection: BigDecimal,
    /** Everything deducted from the cash: shared and owner expenses, not the driver's own. */
    val expenses: BigDecimal,
    val ownerExpenses: BigDecimal = BigDecimal.ZERO,
    val driverExpenses: BigDecimal = BigDecimal.ZERO,
) {
    /** What the driver hands over (negative: the company owes the driver). */
    val net: BigDecimal get() = collection - expenses

    val sharedExpenses: BigDecimal get() = expenses - ownerExpenses

    /** «باقي التشغيل»: what the shares are computed from; negative when the day lost money. */
    val operatingRemainder: BigDecimal get() = collection - sharedExpenses
}

private val MONEY = Regex("""^\d{1,9}(\.\d{1,2})?$""")
private val QUANTITY = Regex("""^\d{1,9}(\.\d{1,3})?$""")

private fun clean(raw: String): String =
    normalizeDigits(raw).trim().replace('٫', '.').replace("٬", "").replace(",", "")

/** Null when blank; throws nothing: invalid text is reported by [checkCloseout]. */
private fun number(raw: String, pattern: Regex): BigDecimal? {
    val text = clean(raw)
    return if (text.isNotEmpty() && pattern.matches(text)) BigDecimal(text) else null
}

/** Live summary while typing: blank or unfinished fields count as zero. */
fun closeoutTotals(draft: CloseoutDraft, options: CloseoutOptions = CloseoutOptions()): CloseoutTotals {
    fun amount(raw: String) = number(raw, MONEY) ?: BigDecimal.ZERO
    if (options.profitSharing) {
        fun items(scope: ExpenseScope) =
            draft.items.filter { it.scope == scope }.fold(BigDecimal.ZERO) { sum, i -> sum + amount(i.amount) }
        val owner = items(ExpenseScope.OWNER_MAINTENANCE)
        return CloseoutTotals(
            collection = amount(draft.collection),
            expenses = amount(draft.gasAmount) + amount(draft.gasolineAmount) + amount(draft.toll) +
                items(ExpenseScope.SHARED_OPERATING) + owner,
            ownerExpenses = owner,
            driverExpenses = items(ExpenseScope.DRIVER_ONLY),
        )
    }
    val maintenance =
        if (draft.maintenanceKind == MaintenanceKind.NONE) BigDecimal.ZERO else amount(draft.maintenanceAmount)
    return CloseoutTotals(
        collection = amount(draft.collection),
        expenses = amount(draft.gasAmount) + amount(draft.gasolineAmount) + amount(draft.toll) + maintenance,
    )
}

/**
 * True when the shift mixed ride-hailing with another kind of work. The
 * server then needs the ride-hailing part of the cash: only the rest is
 * booked as revenue (ride-hailing revenue comes from the platform statement).
 */
fun mixesRideHailing(shift: Shift): Boolean {
    val kinds = shift.sessions.filter { it.status != "CANCELLED" }.map { it.operationType.kind }.toSet()
    return "RIDE_HAILING" in kinds && kinds.any { it != "RIDE_HAILING" }
}

/**
 * Checks the draft and builds the request. [startOdometerKm] is the shift's
 * start reading; [fixedEndOdometerKm] is set when the shift already ended
 * (the close-out must use that reading).
 */
fun checkCloseout(
    draft: CloseoutDraft,
    startOdometerKm: Int?,
    fixedEndOdometerKm: Int? = null,
    mixedRideHailing: Boolean = false,
    options: CloseoutOptions = CloseoutOptions(),
): CloseoutCheck {
    val errors = linkedMapOf<String, String>()
    val sharing = options.profitSharing
    val maintenanceKind = if (sharing) MaintenanceKind.NONE else draft.maintenanceKind

    val endKm = fixedEndOdometerKm ?: when (val r = parseOdometer(draft.endOdometer, startOdometerKm)) {
        is OdometerInput.Valid -> r.km
        is OdometerInput.Invalid -> {
            errors["end_odometer_km"] = r.message
            null
        }
    }

    fun money(raw: String, field: String, label: String, required: Boolean): BigDecimal? {
        val text = clean(raw)
        if (text.isEmpty()) {
            if (required) errors[field] = "أدخل $label (اكتب 0 لو مفيش)"
            return if (required) null else BigDecimal.ZERO
        }
        if (!MONEY.matches(text)) {
            errors[field] = "$label أرقام فقط (بحد أقصى رقمين عشريين)"
            return null
        }
        return BigDecimal(text)
    }

    fun quantity(raw: String, field: String, label: String): BigDecimal? {
        val text = clean(raw)
        if (text.isEmpty()) return null
        if (!QUANTITY.matches(text)) {
            errors[field] = "$label أرقام فقط"
            return null
        }
        return BigDecimal(text)
    }

    val collection = money(draft.collection, "collection_amount", "إجمالي التحصيل", required = !sharing)
    val rideHailing = if (mixedRideHailing && !options.driverEntered) {
        money(draft.rideHailing, "ride_hailing_amount", "تحصيل النقل الذكي", required = true)
    } else {
        null
    }
    if (rideHailing != null && collection != null && rideHailing > collection) {
        errors["ride_hailing_amount"] = "تحصيل النقل الذكي أكبر من إجمالي التحصيل"
    }
    val gas = money(draft.gasAmount, "gas_amount", "مبلغ الغاز", required = false)
    val gasQty = quantity(draft.gasQuantity, "gas_quantity", "كمية الغاز")
    val gasoline = money(draft.gasolineAmount, "gasoline_amount", "مبلغ البنزين", required = false)
    val gasolineQty = quantity(draft.gasolineQuantity, "gasoline_quantity", "كمية البنزين")
    val toll = money(draft.toll, "toll_amount", "مبلغ الكارتة", required = !sharing)

    for ((amount, qty, prefix, label) in listOf(
        FuelLine(gas, gasQty, "gas", "الغاز"),
        FuelLine(gasoline, gasolineQty, "gasoline", "البنزين"),
    )) {
        val positive = amount != null && amount.signum() > 0
        val hasQty = qty != null && qty.signum() > 0
        if (positive && !hasQty && "${prefix}_quantity" !in errors) {
            errors["${prefix}_quantity"] = "أدخل كمية $label"
        }
        if (!positive && hasQty && "${prefix}_amount" !in errors) {
            errors["${prefix}_amount"] = "أدخل مبلغ $label"
        }
    }

    var maintenance: BigDecimal? = BigDecimal.ZERO
    val note = draft.maintenanceNote.trim()
    if (maintenanceKind != MaintenanceKind.NONE) {
        maintenance = money(draft.maintenanceAmount, "maintenance_amount", "تكلفة الصيانة", required = true)
        if (maintenance != null && maintenance.signum() == 0) {
            errors["maintenance_amount"] = "أدخل تكلفة الصيانة"
        }
        if (note.isEmpty()) errors["maintenance_note"] = "اكتب إيه اللي اتعمل في الصيانة"
    }

    val items = mutableListOf<CloseoutItem>()
    if (sharing) {
        draft.items.forEachIndexed { i, item ->
            val category = item.category
            if (category == null) errors["items.$i.category_id"] = "اختر نوع المصروف"
            val amount = money(item.amount, "items.$i.amount", "مبلغ المصروف", required = true)
            if (amount != null && amount.signum() == 0) errors["items.$i.amount"] = "أدخل مبلغ المصروف"
            if (category != null && amount != null) {
                items += CloseoutItem(
                    categoryId = category.id,
                    scope = item.scope.name,
                    amount = amount.toPlainString(),
                    notes = item.note.trim().ifEmpty { null },
                )
            }
        }
    }

    if (errors.isNotEmpty() || endKm == null || collection == null || toll == null ||
        gas == null || gasoline == null || maintenance == null
    ) {
        return CloseoutCheck.Invalid(errors.ifEmpty { mapOf("form" to "راجع البيانات") })
    }
    return CloseoutCheck.Valid(
        CloseoutRequest(
            endOdometerKm = endKm,
            collectionAmount = collection.toPlainString(),
            rideHailingAmount = rideHailing?.toPlainString(),
            gasQuantity = if (gas.signum() > 0) gasQty?.toPlainString() else null,
            gasAmount = gas.toPlainString(),
            gasolineQuantity = if (gasoline.signum() > 0) gasolineQty?.toPlainString() else null,
            gasolineAmount = gasoline.toPlainString(),
            tollAmount = toll.toPlainString(),
            maintenanceKind = maintenanceKind.name,
            maintenanceAmount = maintenance.toPlainString(),
            maintenanceNote = note.ifEmpty { null }?.takeIf { maintenanceKind != MaintenanceKind.NONE },
            items = items,
            dayOff = sharing && draft.dayOff,
        ),
    )
}

private data class FuelLine(val amount: BigDecimal?, val qty: BigDecimal?, val prefix: String, val label: String)

/** «2,940» / «1,980.5» / «−150»: pounds with separators, no trailing zeros. */
fun egp(value: BigDecimal): String {
    val stripped = value.stripTrailingZeros()
    val sign = if (stripped.signum() < 0) "−" else ""
    val abs = stripped.abs()
    return sign + if (abs.scale() <= 0) {
        String.format(Locale.ROOT, "%,d", abs.toBigInteger())
    } else {
        String.format(Locale.ROOT, "%,.2f", abs)
    }
}

fun egp(value: String): String = egp(value.toBigDecimalOrNull() ?: BigDecimal.ZERO)

/** Driver-facing words for a close-out's collection state. */
fun collectionStatusLabel(status: String): String = when (status) {
    "WAITING" -> "في انتظار تسجيل التحصيل من الإدارة"
    "PARTIAL" -> "تحصيل جزئي"
    "COLLECTED" -> "تم التحصيل"
    else -> "لا يوجد مبلغ للتسليم"
}
