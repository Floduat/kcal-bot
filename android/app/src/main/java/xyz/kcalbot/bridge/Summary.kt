package xyz.kcalbot.bridge

import android.content.Context
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL

data class Macros(val kcal: Double, val protein: Double, val fat: Double, val carbs: Double)

data class MealRow(
    val time: String,
    val title: String,
    val mealType: String,
    val kcal: Double,
    val protein: Double,
    val fat: Double,
    val carbs: Double,
)

data class DayKcal(val date: String, val kcal: Double)

data class Summary(
    val date: String,
    val updatedAt: String,
    val totals: Macros,
    val goals: Macros,
    val meals: List<MealRow>,
    val week: List<DayKcal>,
    val weights: List<Pair<String, Double>>,
    val steps: Long?,
    val activeKcal: Double?,
) {
    val left: Double get() = goals.kcal - totals.kcal

    companion object {
        fun parse(raw: String): Summary {
            val o = JSONObject(raw)
            fun macros(j: JSONObject) = Macros(
                j.optDouble("kcal", 0.0), j.optDouble("protein", 0.0),
                j.optDouble("fat", 0.0), j.optDouble("carbs", 0.0),
            )
            val meals = o.getJSONArray("meals").let { a ->
                (0 until a.length()).map { i ->
                    val m = a.getJSONObject(i)
                    MealRow(
                        m.getString("time"), m.getString("title"), m.optString("meal_type"),
                        m.optDouble("kcal", 0.0), m.optDouble("protein", 0.0),
                        m.optDouble("fat", 0.0), m.optDouble("carbs", 0.0),
                    )
                }
            }
            val week = o.getJSONArray("week").let { a ->
                (0 until a.length()).map { i ->
                    val d = a.getJSONObject(i)
                    DayKcal(d.getString("date"), d.optDouble("kcal", 0.0))
                }
            }
            val weights = o.optJSONArray("weights")?.let { a ->
                (0 until a.length()).map { i ->
                    val w = a.getJSONObject(i)
                    w.getString("date") to w.getDouble("kg")
                }
            } ?: emptyList()
            val act = o.optJSONObject("activity")
            return Summary(
                date = o.getString("date"),
                updatedAt = o.optString("updated_at"),
                totals = macros(o.getJSONObject("totals")),
                goals = macros(o.getJSONObject("goals")),
                meals = meals,
                week = week,
                weights = weights,
                steps = act?.optLong("steps"),
                activeKcal = act?.optDouble("active_kcal"),
            )
        }

        /** Last summary saved by a sync, for the app's first frame and the widgets. */
        fun cached(context: Context): Summary? {
            val raw = Prefs(context).summary
            if (raw.isEmpty()) return null
            return try { parse(raw) } catch (e: Exception) { null }
        }
    }
}

/** Downloads today's summary, caches it and returns it. Call off the main thread. */
fun fetchSummary(context: Context): Summary {
    val prefs = Prefs(context)
    if (prefs.server.isEmpty() || prefs.token.isEmpty()) error("не задан сервер или токен")
    val conn = URL("${prefs.server}/api/summary").openConnection() as HttpURLConnection
    conn.setRequestProperty("Authorization", "Bearer ${prefs.token}")
    conn.connectTimeout = 15_000
    conn.readTimeout = 30_000
    try {
        val code = conn.responseCode
        if (code == 401) error("сервер не принял токен, проверь его в /phone")
        if (code != 200) error("сервер ответил $code")
        val raw = conn.inputStream.bufferedReader().readText()
        val s = Summary.parse(raw)
        prefs.summary = raw
        return s
    } finally {
        conn.disconnect()
    }
}
