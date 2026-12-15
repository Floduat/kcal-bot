package xyz.kcalbot.bridge

import android.os.Bundle
import android.text.InputType
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import androidx.activity.ComponentActivity
import androidx.health.connect.client.HealthConnectClient
import androidx.health.connect.client.PermissionController
import androidx.lifecycle.lifecycleScope
import androidx.work.WorkInfo
import androidx.work.WorkManager
import kotlinx.coroutines.launch

class MainActivity : ComponentActivity() {
    private lateinit var status: TextView
    private lateinit var prefs: Prefs

    private val requestPermissions =
        registerForActivityResult(PermissionController.createRequestPermissionResultContract()) {
            refresh()
            SyncWorker.now(this)
        }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        prefs = Prefs(this)
        val pad = (16 * resources.displayMetrics.density).toInt()

        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, pad * 3, pad, pad)
        }
        fun label(t: String) = TextView(this).apply { text = t; setPadding(0, pad, 0, 0) }

        val server = EditText(this).apply {
            hint = "https://kcal.example.com"
            setText(prefs.server)
            inputType = InputType.TYPE_TEXT_VARIATION_URI
        }
        val token = EditText(this).apply {
            hint = "SYNC_TOKEN"
            setText(prefs.token)
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
        }
        val save = Button(this).apply {
            text = "Сохранить"
            setOnClickListener {
                prefs.server = server.text.toString()
                prefs.token = token.text.toString()
                prefs.cursor = 0
                SyncWorker.schedule(this@MainActivity)
                SyncWorker.now(this@MainActivity)
                refresh()
            }
        }
        val perms = Button(this).apply {
            text = "Дать доступ к Health Connect"
            setOnClickListener { requestPermissions.launch(PERMISSIONS) }
        }
        val syncNow = Button(this).apply {
            text = "Синхронизировать сейчас"
            setOnClickListener { SyncWorker.now(this@MainActivity) }
        }
        status = TextView(this).apply { setPadding(0, pad, 0, 0) }

        root.addView(TextView(this).apply { text = "kcal bridge"; textSize = 24f })
        root.addView(label("Сервер"))
        root.addView(server, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))
        root.addView(label("Токен"))
        root.addView(token, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))
        root.addView(save)
        root.addView(perms)
        root.addView(syncNow)
        root.addView(status)
        setContentView(ScrollView(this).apply { addView(root) })

        WorkManager.getInstance(this).getWorkInfosForUniqueWorkLiveData("kcal-sync-now")
            .observe(this) { infos ->
                if (infos.any { it.state.isFinished || it.state == WorkInfo.State.ENQUEUED }) refresh()
            }
        SyncWorker.schedule(this)
        SyncWorker.now(this)
    }

    override fun onResume() {
        super.onResume()
        refresh()
    }

    private fun refresh() {
        lifecycleScope.launch {
            val hc = when (HealthConnectClient.getSdkStatus(this@MainActivity)) {
                HealthConnectClient.SDK_AVAILABLE -> {
                    val granted = HealthConnectClient.getOrCreate(this@MainActivity)
                        .permissionController.getGrantedPermissions()
                    when {
                        granted.containsAll(PERMISSIONS) -> "доступ есть"
                        granted.containsAll(REQUIRED) -> "еда и вес — да, активность — нет"
                        else -> "нужно дать доступ"
                    }
                }
                HealthConnectClient.SDK_UNAVAILABLE_PROVIDER_UPDATE_REQUIRED ->
                    "обнови Health Connect"
                else -> "не установлен"
            }
            status.text = "Health Connect: $hc\nПоследняя синхронизация: ${prefs.lastStatus}"
        }
    }
}
