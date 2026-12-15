package xyz.kcalbot.bridge

import android.content.Context
import androidx.health.connect.client.HealthConnectClient
import androidx.health.connect.client.permission.HealthPermission
import androidx.health.connect.client.records.ActiveCaloriesBurnedRecord
import androidx.health.connect.client.records.MealType
import androidx.health.connect.client.records.StepsRecord
import androidx.health.connect.client.records.TotalCaloriesBurnedRecord
import androidx.health.connect.client.request.AggregateGroupByPeriodRequest
import androidx.health.connect.client.request.ReadRecordsRequest
import androidx.health.connect.client.records.metadata.DataOrigin
import androidx.health.connect.client.time.TimeRangeFilter
import androidx.health.connect.client.records.NutritionRecord
import androidx.health.connect.client.records.Record
import androidx.health.connect.client.records.WeightRecord
import androidx.health.connect.client.records.metadata.Metadata
import androidx.health.connect.client.units.Energy
import androidx.health.connect.client.units.Mass
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import org.json.JSONArray
import java.time.LocalDate
import java.time.OffsetDateTime
import java.time.Period

/** Needed to write meals and weight. */
val REQUIRED = setOf(
    HealthPermission.getWritePermission(NutritionRecord::class),
    HealthPermission.getReadPermission(NutritionRecord::class),
    HealthPermission.getWritePermission(WeightRecord::class),
)

/** Optional: steps and burned calories for the adaptive goal. */
val ACTIVITY = setOf(
    HealthPermission.getReadPermission(StepsRecord::class),
    HealthPermission.getReadPermission(ActiveCaloriesBurnedRecord::class),
    HealthPermission.getReadPermission(TotalCaloriesBurnedRecord::class),
    HealthPermission.PERMISSION_READ_HEALTH_DATA_IN_BACKGROUND,
)

val PERMISSIONS = REQUIRED + ACTIVITY

class Prefs(context: Context) {
    private val p = context.getSharedPreferences("kcal", Context.MODE_PRIVATE)
    var server: String
        get() = p.getString("server", "") ?: ""
        set(v) = p.edit().putString("server", v.trim().trimEnd('/')).apply()
    var token: String
        get() = p.getString("token", "") ?: ""
        set(v) = p.edit().putString("token", v.trim()).apply()
    var cursor: Long
        get() = p.getLong("cursor", 0)
        set(v) = p.edit().putLong("cursor", v).apply()
    var lastStatus: String
        get() = p.getString("status", "ещё не синхронизировалось") ?: ""
        set(v) = p.edit().putString("status", v).apply()
    var summary: String
        get() = p.getString("summary", "") ?: ""
        set(v) = p.edit().putString("summary", v).apply()
}

/** Samsung Health files food by meal, so an unknown type is guessed from the time of day. */
private fun mealType(s: String, hour: Int): Int = when (s) {
    "breakfast" -> MealType.MEAL_TYPE_BREAKFAST
    "lunch" -> MealType.MEAL_TYPE_LUNCH
    "dinner" -> MealType.MEAL_TYPE_DINNER
    "snack" -> MealType.MEAL_TYPE_SNACK
    else -> when (hour) {
        in 5..10 -> MealType.MEAL_TYPE_BREAKFAST
        in 11..15 -> MealType.MEAL_TYPE_LUNCH
        in 17..21 -> MealType.MEAL_TYPE_DINNER
        else -> MealType.MEAL_TYPE_SNACK
    }
}

private fun toRecord(m: JSONObject): NutritionRecord {
    val at = OffsetDateTime.parse(m.getString("eaten_at"))
    val start = at.toInstant()
    return NutritionRecord(
        startTime = start,
        startZoneOffset = at.offset,
        endTime = start.plusSeconds(60),
        endZoneOffset = at.offset,
        name = m.getString("title"),
        mealType = mealType(m.getString("meal_type"), at.hour),
        energy = Energy.kilocalories(m.getDouble("kcal")),
        protein = Mass.grams(m.getDouble("protein")),
        totalFat = Mass.grams(m.getDouble("fat")),
        totalCarbohydrate = Mass.grams(m.getDouble("carbs")),
        metadata = Metadata.manualEntry(
            clientRecordId = m.getString("client_record_id"),
            clientRecordVersion = m.getLong("version"),
        ),
    )
}

private fun toWeight(w: JSONObject): WeightRecord {
    val at = OffsetDateTime.parse(w.getString("measured_at"))
    return WeightRecord(
        time = at.toInstant(),
        zoneOffset = at.offset,
        weight = Mass.kilograms(w.getDouble("kg")),
        metadata = Metadata.manualEntry(
            clientRecordId = w.getString("client_record_id"),
            clientRecordVersion = w.getLong("version"),
        ),
    )
}

private fun fetch(server: String, token: String, since: Long): JSONObject {
    val conn = URL("$server/api/changes?since=$since").openConnection() as HttpURLConnection
    conn.setRequestProperty("Authorization", "Bearer $token")
    conn.connectTimeout = 15_000
    conn.readTimeout = 30_000
    try {
        val code = conn.responseCode
        if (code != 200) error("сервер ответил $code")
        return JSONObject(conn.inputStream.bufferedReader().readText())
    } finally {
        conn.disconnect()
    }
}

private fun post(server: String, token: String, path: String, body: String) {
    val conn = URL("$server$path").openConnection() as HttpURLConnection
    conn.requestMethod = "POST"
    conn.doOutput = true
    conn.setRequestProperty("Authorization", "Bearer $token")
    conn.setRequestProperty("Content-Type", "application/json")
    conn.connectTimeout = 15_000
    conn.readTimeout = 30_000
    try {
        conn.outputStream.use { it.write(body.toByteArray()) }
        val code = conn.responseCode
        if (code != 200) error("сервер ответил $code")
    } finally {
        conn.disconnect()
    }
}

/** Steps and calories for the last 7 days, per local day. Returns days sent or null. */
private suspend fun pushActivity(hc: HealthConnectClient, prefs: Prefs): Int? {
    val granted = hc.permissionController.getGrantedPermissions()
    val read = ACTIVITY - HealthPermission.PERMISSION_READ_HEALTH_DATA_IN_BACKGROUND
    if (!granted.containsAll(read)) return null
    val today = LocalDate.now()
    val start = today.minusDays(6).atStartOfDay()
    val end = today.plusDays(1).atStartOfDay()
    val buckets = hc.aggregateGroupByPeriod(
        AggregateGroupByPeriodRequest(
            metrics = setOf(
                StepsRecord.COUNT_TOTAL,
                ActiveCaloriesBurnedRecord.ACTIVE_CALORIES_TOTAL,
                TotalCaloriesBurnedRecord.ENERGY_TOTAL,
            ),
            timeRangeFilter = TimeRangeFilter.between(start, end),
            timeRangeSlicer = Period.ofDays(1),
        )
    )
    val days = JSONArray()
    for (b in buckets) {
        val r = b.result
        days.put(JSONObject().apply {
            put("day", b.startTime.toLocalDate().toString())
            put("steps", r[StepsRecord.COUNT_TOTAL] ?: 0L)
            put("active_kcal", r[ActiveCaloriesBurnedRecord.ACTIVE_CALORIES_TOTAL]?.inKilocalories ?: 0.0)
            put("total_kcal", r[TotalCaloriesBurnedRecord.ENERGY_TOTAL]?.inKilocalories ?: 0.0)
        })
    }
    withContext(Dispatchers.IO) {
        post(prefs.server, prefs.token, "/api/activity", JSONObject().put("days", days).toString())
    }
    return days.length()
}

/** How many of today's nutrition records in Health Connect were written by this app. */
suspend fun todayRecordsInHealthConnect(context: Context): Int? {
    if (HealthConnectClient.getSdkStatus(context) != HealthConnectClient.SDK_AVAILABLE) return null
    val hc = HealthConnectClient.getOrCreate(context)
    if (HealthPermission.getReadPermission(NutritionRecord::class) !in
        hc.permissionController.getGrantedPermissions()) return null
    val start = LocalDate.now().atStartOfDay()
    val res = hc.readRecords(
        ReadRecordsRequest(
            recordType = NutritionRecord::class,
            timeRangeFilter = TimeRangeFilter.between(start, start.plusDays(1)),
            dataOriginFilter = setOf(DataOrigin(context.packageName)),
        )
    )
    return res.records.size
}

/** Deletes this app's meals from Health Connect (last 365 days) and writes them again,
 *  so that readers like Samsung Health see them as fresh records. */
suspend fun rewriteAll(context: Context): String {
    if (HealthConnectClient.getSdkStatus(context) != HealthConnectClient.SDK_AVAILABLE)
        return "Health Connect недоступен"
    val hc = HealthConnectClient.getOrCreate(context)
    val now = java.time.Instant.now()
    // apps can only delete their own records, so this never touches other apps' data
    hc.deleteRecords(
        NutritionRecord::class,
        TimeRangeFilter.between(now.minus(java.time.Duration.ofDays(365)), now.plus(java.time.Duration.ofDays(1))),
    )
    Prefs(context).cursor = 0
    return syncOnce(context)
}

/** Pulls changes from the server and applies them to Health Connect. Returns a status line. */
suspend fun syncOnce(context: Context): String {
    val prefs = Prefs(context)
    if (prefs.server.isEmpty() || prefs.token.isEmpty()) return "не задан сервер или токен"
    if (HealthConnectClient.getSdkStatus(context) != HealthConnectClient.SDK_AVAILABLE)
        return "Health Connect недоступен"
    val hc = HealthConnectClient.getOrCreate(context)
    if (!hc.permissionController.getGrantedPermissions().containsAll(REQUIRED))
        return "нет разрешений Health Connect"

    var written = 0
    var deleted = 0
    while (true) {
        val body = withContext(Dispatchers.IO) { fetch(prefs.server, prefs.token, prefs.cursor) }
        val meals = body.getJSONArray("meals")
        val upserts = mutableListOf<Record>()
        val deletes = mutableListOf<String>()
        val weightDeletes = mutableListOf<String>()
        for (i in 0 until meals.length()) {
            val m = meals.getJSONObject(i)
            if (m.getBoolean("deleted")) deletes += m.getString("client_record_id")
            else upserts += toRecord(m)
        }
        val weights = body.optJSONArray("weights")
        if (weights != null) for (i in 0 until weights.length()) {
            val w = weights.getJSONObject(i)
            if (w.getBoolean("deleted")) weightDeletes += w.getString("client_record_id")
            else upserts += toWeight(w)
        }
        // insertRecords with an existing clientRecordId and a higher version is an update
        if (upserts.isNotEmpty()) hc.insertRecords(upserts)
        if (deletes.isNotEmpty()) {
            hc.deleteRecords(NutritionRecord::class, emptyList(), deletes)
        }
        if (weightDeletes.isNotEmpty()) {
            hc.deleteRecords(WeightRecord::class, emptyList(), weightDeletes)
        }
        written += upserts.size
        deleted += deletes.size + weightDeletes.size
        prefs.cursor = body.getLong("cursor")
        if (!body.optBoolean("more", false)) break
    }
    val act = try { pushActivity(hc, prefs) } catch (e: Exception) { null }
    val actText = if (act != null) ", активность за $act дн." else ""
    try {
        withContext(Dispatchers.IO) { fetchSummary(context) }
    } catch (e: Exception) {
        // the diary on screen is a nice-to-have; Health Connect is already written
    }
    return "ок: записано $written, удалено $deleted$actText"
}
