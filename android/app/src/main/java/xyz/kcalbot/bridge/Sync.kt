package xyz.kcalbot.bridge

import android.content.Context
import androidx.health.connect.client.HealthConnectClient
import androidx.health.connect.client.permission.HealthPermission
import androidx.health.connect.client.records.MealType
import androidx.health.connect.client.records.NutritionRecord
import androidx.health.connect.client.records.metadata.Metadata
import androidx.health.connect.client.units.Energy
import androidx.health.connect.client.units.Mass
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.time.OffsetDateTime

val PERMISSIONS = setOf(
    HealthPermission.getWritePermission(NutritionRecord::class),
    HealthPermission.getReadPermission(NutritionRecord::class),
)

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
}

private fun mealType(s: String): Int = when (s) {
    "breakfast" -> MealType.MEAL_TYPE_BREAKFAST
    "lunch" -> MealType.MEAL_TYPE_LUNCH
    "dinner" -> MealType.MEAL_TYPE_DINNER
    "snack" -> MealType.MEAL_TYPE_SNACK
    else -> MealType.MEAL_TYPE_UNKNOWN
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
        mealType = mealType(m.getString("meal_type")),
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

/** Pulls changes from the server and applies them to Health Connect. Returns a status line. */
suspend fun syncOnce(context: Context): String {
    val prefs = Prefs(context)
    if (prefs.server.isEmpty() || prefs.token.isEmpty()) return "не задан сервер или токен"
    if (HealthConnectClient.getSdkStatus(context) != HealthConnectClient.SDK_AVAILABLE)
        return "Health Connect недоступен"
    val hc = HealthConnectClient.getOrCreate(context)
    if (!hc.permissionController.getGrantedPermissions().containsAll(PERMISSIONS))
        return "нет разрешений Health Connect"

    var written = 0
    var deleted = 0
    while (true) {
        val body = withContext(Dispatchers.IO) { fetch(prefs.server, prefs.token, prefs.cursor) }
        val meals = body.getJSONArray("meals")
        val upserts = mutableListOf<NutritionRecord>()
        val deletes = mutableListOf<String>()
        for (i in 0 until meals.length()) {
            val m = meals.getJSONObject(i)
            if (m.getBoolean("deleted")) deletes += m.getString("client_record_id")
            else upserts += toRecord(m)
        }
        // insertRecords with an existing clientRecordId and a higher version is an update
        if (upserts.isNotEmpty()) hc.insertRecords(upserts)
        if (deletes.isNotEmpty()) {
            hc.deleteRecords(NutritionRecord::class, emptyList(), deletes)
        }
        written += upserts.size
        deleted += deletes.size
        prefs.cursor = body.getLong("cursor")
        if (!body.optBoolean("more", false)) break
    }
    return "ок: записано $written, удалено $deleted"
}
