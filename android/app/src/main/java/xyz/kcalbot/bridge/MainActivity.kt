package xyz.kcalbot.bridge

import android.content.Intent
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.ColorScheme
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilledTonalButton
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.dynamicDarkColorScheme
import androidx.compose.material3.dynamicLightColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.health.connect.client.HealthConnectClient
import androidx.health.connect.client.PermissionController
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.time.LocalDate
import java.time.format.TextStyle
import java.util.Locale
import kotlin.math.roundToInt

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        SyncWorker.schedule(this)
        SyncWorker.now(this)
        setContent { KcalTheme { App() } }
    }
}

// --- theme --------------------------------------------------------------------

private val Protein = Color(0xFF4C8DF6)
private val Fat = Color(0xFFF2A93B)
private val Carbs = Color(0xFF3DBE8B)

@Composable
fun KcalTheme(content: @Composable () -> Unit) {
    val dark = isSystemInDarkTheme()
    val ctx = LocalContext.current
    val scheme: ColorScheme = when {
        Build.VERSION.SDK_INT >= Build.VERSION_CODES.S ->
            if (dark) dynamicDarkColorScheme(ctx) else dynamicLightColorScheme(ctx)
        dark -> darkColorScheme(primary = Color(0xFF7FD69B))
        else -> lightColorScheme(primary = Color(0xFF2E7D4F))
    }
    MaterialTheme(colorScheme = scheme, content = content)
}

private fun fmt(v: Double): String = v.roundToInt().toString()

// --- state ----------------------------------------------------------------------

private suspend fun hcStatus(ctx: android.content.Context): String =
    when (HealthConnectClient.getSdkStatus(ctx)) {
        HealthConnectClient.SDK_AVAILABLE -> {
            val granted = HealthConnectClient.getOrCreate(ctx).permissionController.getGrantedPermissions()
            when {
                granted.containsAll(PERMISSIONS) -> "доступ есть"
                granted.containsAll(REQUIRED) -> "еда и вес есть, активности нет"
                else -> "нужно дать доступ"
            }
        }
        HealthConnectClient.SDK_UNAVAILABLE_PROVIDER_UPDATE_REQUIRED -> "обнови Health Connect"
        else -> "не установлен"
    }

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun App() {
    val ctx = LocalContext.current
    val prefs = remember { Prefs(ctx) }
    val scope = rememberCoroutineScope()
    var summary by remember { mutableStateOf(Summary.cached(ctx)) }
    var error by remember { mutableStateOf<String?>(null) }
    var refreshing by remember { mutableStateOf(false) }
    var hc by remember { mutableStateOf("…") }
    var hcToday by remember { mutableStateOf<Int?>(null) }
    var lastSync by remember { mutableStateOf(prefs.lastStatus) }
    var configured by remember { mutableStateOf(prefs.server.isNotEmpty() && prefs.token.isNotEmpty()) }
    var showSettings by remember { mutableStateOf(false) }
    var tick by remember { mutableIntStateOf(0) }

    val askPermissions = rememberLauncherForActivityResult(
        PermissionController.createRequestPermissionResultContract()
    ) {
        SyncWorker.now(ctx)
        tick++
    }

    fun reload() {
        scope.launch {
            refreshing = true
            error = null
            try {
                val status = syncOnce(ctx)
                prefs.lastStatus = status
                summary = withContext(Dispatchers.IO) { fetchSummary(ctx) }
                updateWidgets(ctx)
            } catch (e: Exception) {
                error = e.message ?: e.toString()
            }
            lastSync = prefs.lastStatus
            hc = hcStatus(ctx)
            hcToday = try { todayRecordsInHealthConnect(ctx) } catch (e: Exception) { null }
            refreshing = false
        }
    }

    LaunchedEffect(configured, tick) {
        hc = hcStatus(ctx)
        if (configured) reload()
    }

    if (!configured || showSettings) {
        SetupScreen(
            prefs = prefs,
            canClose = configured,
            onSaved = {
                prefs.cursor = 0
                configured = true
                showSettings = false
                SyncWorker.schedule(ctx)
                tick++
            },
            onClose = { showSettings = false },
        )
        return
    }

    Scaffold { pad ->
        PullToRefreshBox(
            isRefreshing = refreshing,
            onRefresh = { reload() },
            modifier = Modifier.fillMaxSize().padding(pad),
        ) {
            LazyColumn(
                contentPadding = PaddingValues(16.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp),
                modifier = Modifier.fillMaxSize(),
            ) {
                item { Header(summary) }
                error?.let { item { ErrorCard(it) } }
                val s = summary
                if (s == null) {
                    item { Text("Потяни вниз, чтобы загрузить дневник.", color = MaterialTheme.colorScheme.onSurfaceVariant) }
                } else {
                    item { TodayCard(s) }
                    item { MealsCard(s) }
                    item { WeekCard(s) }
                    if (s.weights.isNotEmpty()) item { WeightCard(s) }
                }
                item {
                    HealthCard(
                        hc = hc,
                        hcToday = hcToday,
                        lastSync = lastSync,
                        onPermissions = { askPermissions.launch(PERMISSIONS) },
                        onOpenHc = {
                            try {
                                ctx.startActivity(Intent(HealthConnectClient.ACTION_HEALTH_CONNECT_SETTINGS))
                            } catch (e: Exception) {
                                error = "Не получилось открыть Health Connect"
                            }
                        },
                        onRewrite = {
                            scope.launch {
                                refreshing = true
                                prefs.lastStatus = try { "перезалито: " + rewriteAll(ctx) } catch (e: Exception) { "ошибка: ${e.message}" }
                                lastSync = prefs.lastStatus
                                hcToday = try { todayRecordsInHealthConnect(ctx) } catch (e: Exception) { null }
                                refreshing = false
                            }
                        },
                        onSettings = { showSettings = true },
                    )
                }
            }
        }
    }
}

// --- screens --------------------------------------------------------------------

@Composable
private fun SetupScreen(prefs: Prefs, canClose: Boolean, onSaved: () -> Unit, onClose: () -> Unit) {
    var server by remember { mutableStateOf(prefs.server.ifEmpty { "https://" }) }
    var token by remember { mutableStateOf(prefs.token) }
    Scaffold { pad ->
        Column(
            Modifier.fillMaxSize().padding(pad).padding(24.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            Text("kcal bridge", style = MaterialTheme.typography.headlineMedium, fontWeight = FontWeight.Bold)
            Text(
                "Перекладывает еду и вес из бота в Health Connect, а оттуда в Samsung Health. " +
                    "Сервер и токен пришлёт бот по команде /phone.",
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            OutlinedTextField(
                value = server, onValueChange = { server = it }, label = { Text("Сервер") },
                singleLine = true, modifier = Modifier.fillMaxWidth(),
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri),
            )
            OutlinedTextField(
                value = token, onValueChange = { token = it }, label = { Text("Токен") },
                singleLine = true, modifier = Modifier.fillMaxWidth(),
                visualTransformation = PasswordVisualTransformation(),
            )
            Button(
                onClick = {
                    prefs.server = server
                    prefs.token = token
                    onSaved()
                },
                enabled = server.startsWith("http") && token.isNotBlank(),
                modifier = Modifier.fillMaxWidth(),
            ) { Text("Сохранить") }
            if (canClose) TextButton(onClick = onClose) { Text("Назад") }
        }
    }
}

@Composable
private fun Header(s: Summary?) {
    val today = LocalDate.now()
    val title = today.dayOfWeek.getDisplayName(TextStyle.FULL, Locale("ru")).replaceFirstChar { it.uppercase() }
    Column(Modifier.padding(top = 8.dp, bottom = 4.dp)) {
        Text("$title, ${today.dayOfMonth} ${today.month.getDisplayName(TextStyle.FULL, Locale("ru"))}",
            color = MaterialTheme.colorScheme.onSurfaceVariant)
        Text("Сегодня", style = MaterialTheme.typography.headlineLarge, fontWeight = FontWeight.Bold)
        if (s != null && s.date != today.toString())
            Text("Данные за ${s.date}, потяни вниз", color = MaterialTheme.colorScheme.error)
    }
}

@Composable
private fun ErrorCard(msg: String) {
    Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.errorContainer)) {
        Text(msg, Modifier.padding(16.dp), color = MaterialTheme.colorScheme.onErrorContainer)
    }
}

@Composable
private fun SectionCard(title: String? = null, content: @Composable () -> Unit) {
    Card(
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceContainer),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            if (title != null) Text(title, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.SemiBold)
            content()
        }
    }
}

@Composable
private fun TodayCard(s: Summary) {
    SectionCard {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Ring(
                value = s.totals.kcal, goal = s.goals.kcal,
                modifier = Modifier.size(132.dp),
            ) {
                Column(horizontalAlignment = Alignment.CenterHorizontally) {
                    Text(fmt(s.totals.kcal), fontSize = 30.sp, fontWeight = FontWeight.Bold)
                    Text(if (s.goals.kcal > 0) "из ${fmt(s.goals.kcal)}" else "ккал",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
            Spacer(Modifier.width(20.dp))
            Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                if (s.goals.kcal > 0) {
                    val left = s.left
                    Text(
                        if (left >= 0) "Осталось ${fmt(left)} ккал" else "Перебор ${fmt(-left)} ккал",
                        fontWeight = FontWeight.SemiBold,
                        color = if (left >= 0) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.error,
                    )
                }
                MacroBar("Белки", s.totals.protein, s.goals.protein, Protein)
                MacroBar("Жиры", s.totals.fat, s.goals.fat, Fat)
                MacroBar("Углеводы", s.totals.carbs, s.goals.carbs, Carbs)
            }
        }
        if (s.steps != null || s.activeKcal != null) {
            HorizontalDivider()
            Row(horizontalArrangement = Arrangement.spacedBy(24.dp)) {
                s.steps?.let { Stat("Шаги", it.toString()) }
                s.activeKcal?.let { Stat("Активность", "${fmt(it)} ккал") }
            }
        }
    }
}

@Composable
private fun Stat(label: String, value: String) {
    Column {
        Text(label, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
        Text(value, fontWeight = FontWeight.SemiBold)
    }
}

@Composable
private fun Ring(value: Double, goal: Double, modifier: Modifier, center: @Composable () -> Unit) {
    val track = MaterialTheme.colorScheme.surfaceVariant
    val fill = if (goal > 0 && value > goal) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.primary
    val frac = if (goal > 0) (value / goal).coerceIn(0.0, 1.0).toFloat() else if (value > 0) 1f else 0f
    Box(modifier, contentAlignment = Alignment.Center) {
        Canvas(Modifier.fillMaxSize()) {
            val w = 14.dp.toPx()
            val inset = w / 2
            val arcSize = Size(size.width - w, size.height - w)
            drawArc(track, 135f, 270f, false, Offset(inset, inset), arcSize, style = Stroke(w, cap = StrokeCap.Round))
            if (frac > 0f) drawArc(fill, 135f, 270f * frac, false, Offset(inset, inset), arcSize,
                style = Stroke(w, cap = StrokeCap.Round))
        }
        center()
    }
}

@Composable
private fun MacroBar(label: String, value: Double, goal: Double, color: Color) {
    Column(Modifier.width(150.dp)) {
        Row {
            Text(label, style = MaterialTheme.typography.labelMedium, modifier = Modifier.weight(1f))
            Text(if (goal > 0) "${fmt(value)}/${fmt(goal)} г" else "${fmt(value)} г",
                style = MaterialTheme.typography.labelMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        Spacer(Modifier.height(4.dp))
        LinearProgressIndicator(
            progress = { if (goal > 0) (value / goal).coerceIn(0.0, 1.0).toFloat() else 0f },
            color = color,
            trackColor = color.copy(alpha = 0.18f),
            modifier = Modifier.fillMaxWidth().height(6.dp),
            drawStopIndicator = {},
        )
    }
}

private val MEAL_NAMES = mapOf(
    "breakfast" to "Завтрак", "lunch" to "Обед", "dinner" to "Ужин", "snack" to "Перекус",
)

@Composable
private fun MealsCard(s: Summary) {
    SectionCard("Съедено") {
        if (s.meals.isEmpty()) {
            Text("Пока пусто. Кинь боту фото, текст или голосовое.",
                color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        s.meals.forEachIndexed { i, m ->
            if (i > 0) HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
            Row(verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text(m.title, fontWeight = FontWeight.Medium, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    Text(
                        "${m.time} · ${MEAL_NAMES[m.mealType] ?: "Еда"} · Б ${fmt(m.protein)} Ж ${fmt(m.fat)} У ${fmt(m.carbs)}",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
                Text("${fmt(m.kcal)}", fontWeight = FontWeight.SemiBold)
                Text(" ккал", style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
        }
    }
}

@Composable
private fun WeekCard(s: Summary) {
    SectionCard("Неделя") {
        val goal = s.goals.kcal
        val max = maxOf(s.week.maxOfOrNull { it.kcal } ?: 0.0, goal, 1.0) * 1.1
        val bar = MaterialTheme.colorScheme.primary
        val over = MaterialTheme.colorScheme.error
        val line = MaterialTheme.colorScheme.outline
        Canvas(Modifier.fillMaxWidth().height(110.dp)) {
            val n = s.week.size.coerceAtLeast(1)
            val slot = size.width / n
            val bw = slot * 0.55f
            s.week.forEachIndexed { i, d ->
                val h = (d.kcal / max * size.height).toFloat()
                drawRoundRect(
                    color = if (goal > 0 && d.kcal > goal) over else bar.copy(alpha = if (i == n - 1) 1f else 0.6f),
                    topLeft = Offset(i * slot + (slot - bw) / 2, size.height - h),
                    size = Size(bw, h),
                    cornerRadius = androidx.compose.ui.geometry.CornerRadius(6.dp.toPx()),
                )
            }
            if (goal > 0) {
                val y = (size.height - goal / max * size.height).toFloat()
                drawLine(line, Offset(0f, y), Offset(size.width, y), 1.5.dp.toPx(),
                    pathEffect = PathEffect.dashPathEffect(floatArrayOf(10f, 8f)))
            }
        }
        Row {
            s.week.forEach { d ->
                val day = runCatching { LocalDate.parse(d.date).dayOfWeek.getDisplayName(TextStyle.SHORT, Locale("ru")) }.getOrDefault("")
                Column(Modifier.weight(1f), horizontalAlignment = Alignment.CenterHorizontally) {
                    Text(day, style = MaterialTheme.typography.labelSmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    Text(fmt(d.kcal), style = MaterialTheme.typography.labelSmall)
                }
            }
        }
        val days = s.week.filter { it.kcal > 0 }
        if (days.isNotEmpty()) Text("В среднем ${fmt(days.sumOf { it.kcal } / days.size)} ккал в день",
            style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
    }
}

@Composable
private fun WeightCard(s: Summary) {
    SectionCard("Вес") {
        val last = s.weights.last().second
        val first = s.weights.first().second
        Row(verticalAlignment = Alignment.Bottom) {
            Text(String.format(Locale.US, "%.1f", last), fontSize = 28.sp, fontWeight = FontWeight.Bold)
            Text(" кг", color = MaterialTheme.colorScheme.onSurfaceVariant)
            Spacer(Modifier.weight(1f))
            if (s.weights.size > 1) {
                val d = last - first
                Text(String.format(Locale.US, "%+.1f кг за 90 дней", d),
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    style = MaterialTheme.typography.bodySmall)
            }
        }
        if (s.weights.size > 1) {
            val color = MaterialTheme.colorScheme.primary
            Canvas(Modifier.fillMaxWidth().height(64.dp)) {
                val ys = s.weights.map { it.second }
                val lo = ys.min() - 0.5
                val hi = ys.max() + 0.5
                val step = size.width / (ys.size - 1)
                var prev: Offset? = null
                ys.forEachIndexed { i, v ->
                    val p = Offset(i * step, (size.height - (v - lo) / (hi - lo) * size.height).toFloat())
                    prev?.let { drawLine(color, it, p, 2.5.dp.toPx(), cap = StrokeCap.Round) }
                    prev = p
                }
                prev?.let { drawCircle(color, 4.dp.toPx(), it) }
            }
        }
    }
}

@Composable
private fun HealthCard(
    hc: String,
    hcToday: Int?,
    lastSync: String,
    onPermissions: () -> Unit,
    onOpenHc: () -> Unit,
    onRewrite: () -> Unit,
    onSettings: () -> Unit,
) {
    SectionCard("Health Connect") {
        Text("Статус: $hc")
        hcToday?.let { Text("Записей еды от приложения за сегодня: $it") }
        Text("Синхронизация: $lastSync", style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant)
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            if (hc != "доступ есть") FilledTonalButton(onClick = onPermissions) { Text("Дать доступ") }
            OutlinedButton(onClick = onOpenHc) { Text("Открыть Health Connect") }
        }
        Text(
            "Samsung Health не видит еду? Проверь, что в Health Connect у него включено чтение «Питания», " +
                "а потом перезалей записи: приложение удалит свои и запишет их заново.",
            style = MaterialTheme.typography.bodySmall,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            OutlinedButton(onClick = onRewrite) { Text("Перезалить еду") }
            TextButton(onClick = onSettings) { Text("Сервер и токен") }
        }
    }
}
