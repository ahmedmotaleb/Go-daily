package com.godaily.driver.core.cash

import com.godaily.driver.core.api.CloseoutCategory
import com.godaily.driver.core.api.CloseoutItem
import com.godaily.driver.core.api.CloseoutOptions
import com.godaily.driver.core.api.GoDailyJson
import com.godaily.driver.core.api.ReturnedCloseout
import com.godaily.driver.core.api.SentValues
import java.math.BigDecimal
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test

class CloseoutTest {
    // The design's example: 2,940 − (240 + 150 + 120 + 450) = 1,980.
    private val full = CloseoutDraft(
        endOdometer = "184,414",
        collection = "2940",
        gasQuantity = "24",
        gasAmount = "240",
        gasolineQuantity = "8",
        gasolineAmount = "150",
        toll = "120",
        maintenanceKind = MaintenanceKind.MAINTENANCE,
        maintenanceAmount = "450",
        maintenanceNote = " تغيير تيل فرامل أمامي ",
    )

    @Test
    fun `net is collection less every expense line`() {
        val totals = closeoutTotals(full)
        assertEquals(BigDecimal("960"), totals.expenses)
        assertEquals(BigDecimal("1980"), totals.net)
        assertEquals("1,980", egp(totals.net))
        // Maintenance chosen as "none" does not count even if an amount was typed before.
        assertEquals(BigDecimal("2430"), closeoutTotals(full.copy(maintenanceKind = MaintenanceKind.NONE)).net)
    }

    @Test
    fun `a complete draft becomes the request the API expects`() {
        val check = checkCloseout(full, startOdometerKm = 184_326)
        assertTrue(check is CloseoutCheck.Valid, check.toString())
        val request = (check as CloseoutCheck.Valid).request
        assertEquals(184_414, request.endOdometerKm)
        assertEquals("2940", request.collectionAmount)
        assertEquals("24", request.gasQuantity)
        assertEquals("MAINTENANCE", request.maintenanceKind)
        assertEquals("تغيير تيل فرامل أمامي", request.maintenanceNote)
    }

    @Test
    fun `a mixed shift asks for the ride-hailing part and sends it`() {
        val missing = checkCloseout(full, startOdometerKm = 184_326, mixedRideHailing = true)
        assertTrue(missing is CloseoutCheck.Invalid)
        assertTrue("ride_hailing_amount" in (missing as CloseoutCheck.Invalid).errors)

        val above = checkCloseout(full.copy(rideHailing = "3000"), 184_326, mixedRideHailing = true)
        assertTrue("ride_hailing_amount" in (above as CloseoutCheck.Invalid).errors)

        val ok = checkCloseout(full.copy(rideHailing = "٩٤٠"), 184_326, mixedRideHailing = true)
        assertEquals("940", (ok as CloseoutCheck.Valid).request.rideHailingAmount)
        // Not mixed: the field is not sent even if something was typed.
        val plain = checkCloseout(full.copy(rideHailing = "940"), 184_326) as CloseoutCheck.Valid
        assertNull(plain.request.rideHailingAmount)
    }

    @Test
    fun `arabic digits and blanks for optional fuel are accepted`() {
        val draft = CloseoutDraft(endOdometer = "١٨٤٤١٤", collection = "١٤٠٠", toll = "٠")
        val request = (checkCloseout(draft, 184_326) as CloseoutCheck.Valid).request
        assertEquals("1400", request.collectionAmount)
        assertEquals("0", request.gasAmount)
        assertNull(request.gasQuantity)
        assertNull(request.maintenanceNote)
    }

    @Test
    fun `missing pieces are reported per field`() {
        val check = checkCloseout(
            CloseoutDraft(
                endOdometer = "100",
                collection = "",
                gasAmount = "240",
                gasolineQuantity = "5",
                toll = "",
                maintenanceKind = MaintenanceKind.OIL_CHANGE,
                maintenanceAmount = "0",
            ),
            startOdometerKm = 184_326,
        ) as CloseoutCheck.Invalid
        assertEquals(
            setOf(
                "end_odometer_km",
                "collection_amount",
                "gas_quantity",
                "gasoline_amount",
                "toll_amount",
                "maintenance_amount",
                "maintenance_note",
            ),
            check.errors.keys,
        )
        assertEquals("أدخل مبلغ الكارتة (اكتب 0 لو مفيش)", check.errors["toll_amount"])
    }

    @Test
    fun `an already ended shift keeps its end reading`() {
        val request = (
            checkCloseout(full.copy(endOdometer = ""), startOdometerKm = 100, fixedEndOdometerKm = 188) as CloseoutCheck.Valid
            ).request
        assertEquals(188, request.endOdometerKm)
    }

    private val fine = CloseoutCategory("c-fine", "TRAFFIC_FINE", "مخالفات", "DRIVER_ONLY")
    private val wash = CloseoutCategory("c-wash", "CAR_WASH", "غسيل", "SHARED_OPERATING")
    private val sharing = CloseoutOptions(profitSharing = true, driverEntered = true, categories = listOf(fine, wash))
    private val sharedDay = CloseoutDraft(
        collection = "900",
        gasQuantity = "10",
        gasAmount = "100",
        // Typed before the options arrived: not part of this form.
        maintenanceKind = MaintenanceKind.OIL_CHANGE,
        items = listOf(
            ItemDraft(amount = "٥٠").withCategory(wash),
            ItemDraft(amount = "200", note = " رادار ").withCategory(fine),
            ItemDraft(category = wash, scope = ExpenseScope.OWNER_MAINTENANCE, amount = "300"),
        ),
        dayOff = true,
    )

    @Test
    fun `the preview separates shared, owner and driver expenses`() {
        val totals = closeoutTotals(sharedDay, sharing)
        assertEquals(BigDecimal("150"), totals.sharedExpenses)
        assertEquals(BigDecimal("750"), totals.operatingRemainder)
        assertEquals(BigDecimal("200"), totals.driverExpenses)
        // The driver pays the fine; it is not taken out of the cash.
        assertEquals(BigDecimal("450"), totals.net)
        assertEquals(BigDecimal("-100"), closeoutTotals(sharedDay.copy(collection = "50"), sharing).operatingRemainder)
    }

    @Test
    fun `a profit-sharing close-out sends items and counts blanks as zero`() {
        val check = checkCloseout(sharedDay, 100, fixedEndOdometerKm = 188, mixedRideHailing = true, options = sharing)
        assertTrue(check is CloseoutCheck.Valid, check.toString())
        val request = (check as CloseoutCheck.Valid).request
        assertEquals("0", request.tollAmount)
        assertNull(request.rideHailingAmount)
        assertEquals("NONE", request.maintenanceKind)
        assertTrue(request.dayOff)
        assertEquals(CloseoutItem("c-fine", "DRIVER_ONLY", "200", "رادار"), request.items[1])
        assertEquals(listOf("50", "200", "300"), request.items.map { it.amount })
        // The plain form never sends them.
        val plain = checkCloseout(full.copy(items = sharedDay.items, dayOff = true), 184_326) as CloseoutCheck.Valid
        assertTrue(plain.request.items.isEmpty() && !plain.request.dayOff)
    }

    @Test
    fun `a returned close-out fills the form with what was sent`() {
        val returned = GoDailyJson.decodeFromString(
            ReturnedCloseout.serializer(),
            """{"shift_id":"s1","day":"2026-12-05","vehicle_id":"v1","vehicle":"GD-1","plate_number":"أ ب ج 1",
            "end_odometer_km":188,"asks_ride_hailing":false,"reason":"راجع التحصيل","sent":{
            "collection_amount":"900.00","ride_hailing_amount":null,"gas_quantity":"12.500","gas_amount":"150.50",
            "gasoline_quantity":null,"gasoline_amount":"0.00","toll_amount":"0.00","maintenance_kind":"NONE",
            "maintenance_amount":"0.00","maintenance_note":null,"day_off":true,"items":[{"category":
            {"id":"c1","code":"TIRE_REPAIR","name":"تصليح كوتش","default_scope":"SHARED_OPERATING"},
            "scope":"OWNER_MAINTENANCE","amount":"40.00","notes":"إطار"}]}}""",
        )
        val draft = requireNotNull(returned.sent).toDraft()
        assertEquals("900", draft.collection)
        assertEquals("12.5", draft.gasQuantity)
        assertEquals("150.5", draft.gasAmount)
        assertEquals("", draft.gasolineAmount)
        assertEquals("0", draft.toll)
        assertEquals(ExpenseScope.OWNER_MAINTENANCE, draft.items.single().scope)
        // Sent again untouched, it is the same close-out.
        val check = checkCloseout(draft, null, returned.endOdometerKm, options = sharing) as CloseoutCheck.Valid
        assertEquals("900", check.request.collectionAmount)
        assertEquals(CloseoutItem("c1", "OWNER_MAINTENANCE", "40", "إطار"), check.request.items.single())
        assertTrue(check.request.dayOff)
        // An API that does not send the values yet leaves the form empty.
        assertEquals(CloseoutDraft(), SentValues().toDraft())
    }

    @Test
    fun `unfinished items are reported by position`() {
        val draft = sharedDay.copy(items = listOf(sharedDay.items[0], ItemDraft(amount = "0"), ItemDraft()))
        val check = checkCloseout(draft, 100, 188, options = sharing) as CloseoutCheck.Invalid
        assertEquals(
            setOf("items.1.category_id", "items.1.amount", "items.2.category_id", "items.2.amount"),
            check.errors.keys,
        )
    }

    @Test
    fun `pounds are formatted with separators and a real minus`() {
        assertEquals("2,940", egp("2940.00"))
        assertEquals("1,980.50", egp("1980.5"))
        assertEquals("−150", egp(BigDecimal("-150")))
        assertEquals("0", egp("0.00"))
    }
}
