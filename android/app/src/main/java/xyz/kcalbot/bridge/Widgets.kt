package xyz.kcalbot.bridge

import android.content.Context
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.glance.GlanceId
import androidx.glance.GlanceModifier
import androidx.glance.GlanceTheme
import androidx.glance.action.clickable
import androidx.glance.appwidget.GlanceAppWidget
import androidx.glance.appwidget.GlanceAppWidgetReceiver
import androidx.glance.appwidget.LinearProgressIndicator
import androidx.glance.action.actionStartActivity
import androidx.glance.appwidget.cornerRadius
import androidx.glance.appwidget.provideContent
import androidx.glance.appwidget.updateAll
import androidx.glance.background
import androidx.glance.layout.Alignment
import androidx.glance.layout.Column
import androidx.glance.layout.Row
import androidx.glance.layout.Spacer
import androidx.glance.layout.fillMaxSize
import androidx.glance.layout.fillMaxWidth
import androidx.glance.layout.height
import androidx.glance.layout.padding
import androidx.glance.layout.width
import androidx.glance.text.FontWeight
import androidx.glance.text.Text
import androidx.glance.text.TextStyle
import androidx.glance.unit.ColorProvider
import java.time.LocalDate
import kotlin.math.roundToInt

/** Redraws every home screen widget from the cached summary. */
suspend fun updateWidgets(context: Context) {
    try {
        KcalWidget().updateAll(context)
        KcalWideWidget().updateAll(context)
    } catch (e: Exception) {
        // no widgets placed, or the launcher is busy; nothing to do
    }
}

private val ProteinC = ColorProvider(Color(0xFF4C8DF6))
private val FatC = ColorProvider(Color(0xFFF2A93B))
private val CarbsC = ColorProvider(Color(0xFF3DBE8B))

private fun n(v: Double) = v.roundToInt().toString()

private fun fresh(s: Summary?): Summary? = s?.takeIf { it.date == LocalDate.now().toString() }

@Composable
private fun Frame(content: @Composable () -> Unit) {
    Column(
        modifier = GlanceModifier
            .fillMaxSize()
            .background(GlanceTheme.colors.widgetBackground)
            .cornerRadius(24.dp)
            .padding(14.dp)
            .clickable(actionStartActivity<MainActivity>()),
    ) { content() }
}

@Composable
private fun KcalBlock(s: Summary?) {
    val eaten = s?.totals?.kcal ?: 0.0
    val goal = s?.goals?.kcal ?: 0.0
    Text("Сегодня", style = TextStyle(color = GlanceTheme.colors.onSurfaceVariant, fontSize = 12.sp))
    Row(verticalAlignment = Alignment.Bottom) {
        Text(n(eaten), style = TextStyle(color = GlanceTheme.colors.onSurface, fontSize = 30.sp,
            fontWeight = FontWeight.Bold))
        Text(if (goal > 0) " / ${n(goal)}" else " ккал",
            style = TextStyle(color = GlanceTheme.colors.onSurfaceVariant, fontSize = 13.sp))
    }
    Spacer(GlanceModifier.height(6.dp))
    val over = goal > 0 && eaten > goal
    LinearProgressIndicator(
        progress = if (goal > 0) (eaten / goal).coerceIn(0.0, 1.0).toFloat() else 0f,
        modifier = GlanceModifier.fillMaxWidth().height(8.dp),
        color = if (over) GlanceTheme.colors.error else GlanceTheme.colors.primary,
        backgroundColor = GlanceTheme.colors.secondaryContainer,
    )
    Spacer(GlanceModifier.height(6.dp))
    val left = goal - eaten
    Text(
        when {
            s == null -> "Открой приложение"
            goal <= 0 -> "${s.meals.size} приёмов пищи"
            left >= 0 -> "Осталось ${n(left)} ккал"
            else -> "Перебор ${n(-left)} ккал"
        },
        style = TextStyle(color = if (over) GlanceTheme.colors.error else GlanceTheme.colors.primary,
            fontSize = 13.sp, fontWeight = FontWeight.Medium),
    )
}

@Composable
private fun Macro(label: String, v: Double, goal: Double, color: ColorProvider) {
    Column(GlanceModifier.fillMaxWidth()) {
        Text(if (goal > 0) "$label ${n(v)}/${n(goal)}" else "$label ${n(v)} г",
            style = TextStyle(color = GlanceTheme.colors.onSurfaceVariant, fontSize = 11.sp))
        LinearProgressIndicator(
            progress = if (goal > 0) (v / goal).coerceIn(0.0, 1.0).toFloat() else 0f,
            modifier = GlanceModifier.fillMaxWidth().height(5.dp),
            color = color,
            backgroundColor = GlanceTheme.colors.secondaryContainer,
        )
    }
}

/** 2x2: calories eaten, goal and what is left. */
class KcalWidget : GlanceAppWidget() {
    override suspend fun provideGlance(context: Context, id: GlanceId) {
        val s = fresh(Summary.cached(context))
        provideContent { GlanceTheme { Frame { KcalBlock(s) } } }
    }
}

/** 4x2: calories plus protein, fat and carbs and the last meal. */
class KcalWideWidget : GlanceAppWidget() {
    override suspend fun provideGlance(context: Context, id: GlanceId) {
        val s = fresh(Summary.cached(context))
        provideContent {
            GlanceTheme {
                Frame {
                    Row(GlanceModifier.fillMaxSize()) {
                        Column(GlanceModifier.defaultWeight()) { KcalBlock(s) }
                        Spacer(GlanceModifier.width(14.dp))
                        Column(GlanceModifier.defaultWeight()) {
                            Macro("Б", s?.totals?.protein ?: 0.0, s?.goals?.protein ?: 0.0, ProteinC)
                            Spacer(GlanceModifier.height(5.dp))
                            Macro("Ж", s?.totals?.fat ?: 0.0, s?.goals?.fat ?: 0.0, FatC)
                            Spacer(GlanceModifier.height(5.dp))
                            Macro("У", s?.totals?.carbs ?: 0.0, s?.goals?.carbs ?: 0.0, CarbsC)
                            s?.meals?.lastOrNull()?.let {
                                Spacer(GlanceModifier.height(6.dp))
                                Text("${it.time} ${it.title}", maxLines = 1,
                                    style = TextStyle(color = GlanceTheme.colors.onSurfaceVariant, fontSize = 11.sp))
                            }
                        }
                    }
                }
            }
        }
    }
}

class KcalWidgetReceiver : GlanceAppWidgetReceiver() {
    override val glanceAppWidget: GlanceAppWidget = KcalWidget()
}

class KcalWideWidgetReceiver : GlanceAppWidgetReceiver() {
    override val glanceAppWidget: GlanceAppWidget = KcalWideWidget()
}
