package com.godaily.driver.core.sync

import com.godaily.driver.core.api.ApiError
import com.godaily.driver.core.api.CloseoutRequest
import com.godaily.driver.core.api.DriverApi
import com.godaily.driver.core.api.FuelEntryRequest
import com.godaily.driver.core.api.GoDailyJson
import java.time.Instant
import java.util.UUID
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.encodeToJsonElement
import kotlinx.serialization.json.jsonObject

enum class EntryKind {
    FUEL,
    CLOSEOUT,

    /** Photo of one extra expense of a close-out the server has already accepted. */
    ITEM_RECEIPT,
}

enum class EntryState {
    /** Saved on the phone, not yet accepted by the server. */
    PENDING,

    /** Accepted by the server (it holds the record from now on). */
    SYNCED,

    /** Refused by the server as sent; kept on the phone with the reason, never resent. */
    FAILED,
}

/**
 * A fuel entry or close-out saved on the phone first (U45).
 *
 * [clientId] is generated once when the driver saves the entry and is sent
 * as both the client entry id and the Idempotency-Key, so however many times
 * the entry is resent (lost response, app restart, days offline) the server
 * keeps one record. [payload] is the request as JSON, fixed at save time.
 */
data class QueuedEntry(
    val clientId: String,
    val kind: EntryKind,
    val shiftId: String,
    val payload: String,
    val createdAt: Instant,
    /** Short Arabic summary for the list on the phone, e.g. «غاز طبيعي 20 — 200 ج.م». */
    val title: String,
    val state: EntryState = EntryState.PENDING,
    val attempts: Int = 0,
    val lastError: String? = null,
    val serverId: String? = null,
    /** Local file of a receipt photo to upload once the entry is accepted. */
    val receiptPath: String? = null,
    val receiptDone: Boolean = receiptPath == null,
) {
    /**
     * Idempotency-Key for this entry's receipt upload: a UUID derived from
     * [clientId], so it is the same on every retry and after an app restart
     * without being stored, and differs from the entry's own key (the server
     * refuses a key reused on another path). An entry has one receipt photo,
     * fixed when it is saved.
     */
    val receiptKey: String
        get() = UUID.nameUUIDFromBytes("receipt:$clientId".toByteArray(Charsets.UTF_8)).toString()

    companion object {
        fun fuel(request: FuelEntryRequest, title: String, receiptPath: String?, now: Instant): QueuedEntry {
            val id = requireNotNull(request.clientEntryId) { "clientEntryId is required" }
            return QueuedEntry(
                clientId = id,
                kind = EntryKind.FUEL,
                shiftId = requireNotNull(request.shiftId) { "shiftId is required" },
                payload = GoDailyJson.encodeToString(FuelEntryRequest.serializer(), request),
                createdAt = now,
                title = title,
                receiptPath = receiptPath,
            )
        }

        fun closeout(
            shiftId: String,
            request: CloseoutRequest,
            title: String,
            receiptPath: String?,
            now: Instant,
            /** Item position → saved photo. Kept beside the request, never sent. */
            itemPhotos: Map<Int, String> = emptyMap(),
        ): QueuedEntry {
            val body = GoDailyJson.encodeToJsonElement(CloseoutRequest.serializer(), request).jsonObject
            val photos = GoDailyJson.encodeToJsonElement(ItemPhotos.serializer(), ItemPhotos(itemPhotos)).jsonObject
            return QueuedEntry(
                clientId = requireNotNull(request.clientEntryId) { "clientEntryId is required" },
                kind = EntryKind.CLOSEOUT,
                shiftId = shiftId,
                payload = JsonObject(if (itemPhotos.isEmpty()) body else body + photos).toString(),
                createdAt = now,
                title = title,
                receiptPath = receiptPath,
            )
        }

        /**
         * The photo of item [position] of an accepted close-out. Its id is
         * derived from the close-out's, so adding it again changes nothing.
         */
        fun itemReceipt(closeout: QueuedEntry, sent: SentCloseout, position: Int, path: String): QueuedEntry {
            val expenseId = sent.itemExpenseIds.getOrNull(position)
            return QueuedEntry(
                clientId = UUID.nameUUIDFromBytes("item:${closeout.clientId}:$position".toByteArray(Charsets.UTF_8))
                    .toString(),
                kind = EntryKind.ITEM_RECEIPT,
                shiftId = closeout.shiftId,
                payload = "{}",
                createdAt = closeout.createdAt,
                title = "صورة مصروف ${position + 1} — ${closeout.title}",
                state = EntryState.SYNCED,
                serverId = "${sent.id}/${expenseId.orEmpty()}",
                lastError = if (expenseId == null) "تعذر ربط الصورة بالمصروف — سلّم الإيصال للمكتب" else null,
                receiptPath = path,
                receiptDone = expenseId == null,
            )
        }
    }
}

@Serializable
private data class ItemPhotos(@SerialName("_item_photos") val photos: Map<Int, String> = emptyMap())

/** Photos of a queued close-out's extra expenses: item position → file. */
fun QueuedEntry.itemPhotos(): Map<Int, String> =
    if (kind == EntryKind.CLOSEOUT) {
        GoDailyJson.decodeFromString(ItemPhotos.serializer(), payload).photos
    } else {
        emptyMap()
    }

/** What the server recorded: the close-out and its extra expenses, in the order sent. */
data class SentCloseout(val id: String, val itemExpenseIds: List<String> = emptyList())

/** Durable store of [QueuedEntry] (SQLite on Android). */
interface FinancialQueue {
    /** Adds the entry; an entry with the same client id already stored is left as is. */
    suspend fun add(entry: QueuedEntry)

    /** Entries still to send, or accepted with a receipt still to upload; oldest first. */
    suspend fun outstanding(): List<QueuedEntry>

    /** Everything kept on the phone, newest first (for the driver's list). */
    suspend fun all(): List<QueuedEntry>

    suspend fun markSynced(clientId: String, serverId: String)

    suspend fun markFailed(clientId: String, reason: String)

    /** A temporary failure: counted, the entry stays pending. */
    suspend fun recordAttempt(clientId: String, reason: String)

    /** The receipt was uploaded, or refused (then [reason] says why). */
    suspend fun markReceiptDone(clientId: String, reason: String? = null)

    /** Removes an entry (one the driver dismissed, or refused while the form is still open). */
    suspend fun remove(clientId: String)

    /** Forgets accepted entries older than [before]; pending and failed ones are kept. */
    suspend fun pruneSynced(before: Instant)
}

/** The calls the queue needs; [ApiFinancialSender] maps them to [DriverApi]. */
interface FinancialSender {
    suspend fun sendFuel(request: FuelEntryRequest, idempotencyKey: String): String

    suspend fun sendCloseout(shiftId: String, request: CloseoutRequest, idempotencyKey: String): SentCloseout

    suspend fun uploadReceipt(kind: EntryKind, serverId: String, image: ByteArray, idempotencyKey: String)
}

class ApiFinancialSender(private val api: DriverApi) : FinancialSender {
    override suspend fun sendFuel(request: FuelEntryRequest, idempotencyKey: String): String =
        api.recordFuel(request, idempotencyKey).id

    override suspend fun sendCloseout(
        shiftId: String,
        request: CloseoutRequest,
        idempotencyKey: String,
    ): SentCloseout {
        val closeout = api.submitCloseout(shiftId, request, idempotencyKey)
        return SentCloseout(closeout.id, closeout.lines.filter { it.key == "item" }.mapNotNull { it.expenseId })
    }

    override suspend fun uploadReceipt(kind: EntryKind, serverId: String, image: ByteArray, idempotencyKey: String) {
        when (kind) {
            EntryKind.FUEL -> api.uploadFuelReceipt(serverId, image, idempotencyKey)
            EntryKind.CLOSEOUT -> api.uploadCloseoutReceipt(serverId, image, idempotencyKey)
            EntryKind.ITEM_RECEIPT -> api.uploadCloseoutItemReceipt(
                serverId.substringBefore('/'),
                serverId.substringAfter('/'),
                image,
                idempotencyKey,
            )
        }
    }
}

data class FinancialReport(val sent: Int = 0, val failed: Int = 0, val receipts: Int = 0)

/**
 * Sends queued entries oldest first. A network or server failure stops the
 * run (the entry stays pending and is sent next time); a refusal marks only
 * that entry failed, with the server's Arabic reason, and the rest continue.
 * A receipt is uploaded only after its entry was accepted.
 */
class FinancialSync(
    private val sender: FinancialSender,
    private val queue: FinancialQueue,
    /** Reads a saved receipt photo; null when the file is gone. */
    private val receipts: suspend (String) -> ByteArray?,
) {
    suspend fun run(): FinancialReport {
        var sent = 0
        var failed = 0
        var uploaded = 0
        val waiting = ArrayDeque(queue.outstanding())
        while (waiting.isNotEmpty()) {
            val entry = waiting.removeFirst()
            var serverId = entry.serverId
            if (entry.state == EntryState.PENDING) {
                serverId = try {
                    val (id, itemReceipts) = send(entry)
                    // Saved before the close-out is marked sent: if the app stops
                    // in between, it is resent under the same key and nothing doubles.
                    itemReceipts.forEach { queue.add(it) }
                    waiting += itemReceipts.filter { !it.receiptDone }
                    id
                } catch (e: ApiError.Rejected) {
                    queue.markFailed(entry.clientId, e.message ?: e.code)
                    failed++
                    continue
                } catch (e: ApiError) {
                    if (e !is ApiError.Unauthorized) queue.recordAttempt(entry.clientId, e.message ?: "")
                    throw e
                }
                queue.markSynced(entry.clientId, serverId)
                sent++
            }
            val path = entry.receiptPath
            if (path != null && !entry.receiptDone && serverId != null) {
                if (uploadReceipt(entry, serverId, path)) uploaded++
            }
        }
        return FinancialReport(sent, failed, uploaded)
    }

    /** The server's id, and the item photos that can now be uploaded. */
    private suspend fun send(entry: QueuedEntry): Pair<String, List<QueuedEntry>> = when (entry.kind) {
        EntryKind.FUEL -> sender.sendFuel(
            GoDailyJson.decodeFromString(FuelEntryRequest.serializer(), entry.payload),
            entry.clientId,
        ) to emptyList()
        EntryKind.CLOSEOUT -> {
            val sent = sender.sendCloseout(
                entry.shiftId,
                GoDailyJson.decodeFromString(CloseoutRequest.serializer(), entry.payload),
                entry.clientId,
            )
            sent.id to entry.itemPhotos().map { (i, path) -> QueuedEntry.itemReceipt(entry, sent, i, path) }
        }
        EntryKind.ITEM_RECEIPT -> error("item photos are stored already accepted")
    }

    private suspend fun uploadReceipt(entry: QueuedEntry, serverId: String, path: String): Boolean {
        val image = receipts(path)
        if (image == null) {
            queue.markReceiptDone(entry.clientId, "صورة الإيصال لم تعد موجودة على الهاتف — سلّم الإيصال للمكتب")
            return false
        }
        return try {
            sender.uploadReceipt(entry.kind, serverId, image, entry.receiptKey)
            queue.markReceiptDone(entry.clientId)
            true
        } catch (e: ApiError.Rejected) {
            queue.markReceiptDone(entry.clientId, e.message ?: e.code)
            false
        }
    }
}
