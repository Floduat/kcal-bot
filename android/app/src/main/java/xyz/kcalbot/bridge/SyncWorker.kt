package xyz.kcalbot.bridge

import android.content.Context
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.TimeUnit

class SyncWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {
    override suspend fun doWork(): Result {
        val time = SimpleDateFormat("dd.MM HH:mm", Locale.getDefault()).format(Date())
        return try {
            val status = syncOnce(applicationContext)
            Prefs(applicationContext).lastStatus = "$time — $status"
            updateWidgets(applicationContext)
            Result.success()
        } catch (e: Exception) {
            Prefs(applicationContext).lastStatus = "$time — ошибка: ${e.message}"
            Result.retry()
        }
    }

    companion object {
        private val net = Constraints.Builder()
            .setRequiredNetworkType(NetworkType.CONNECTED).build()

        fun schedule(context: Context) {
            val req = PeriodicWorkRequestBuilder<SyncWorker>(15, TimeUnit.MINUTES)
                .setConstraints(net).build()
            WorkManager.getInstance(context).enqueueUniquePeriodicWork(
                "kcal-sync", ExistingPeriodicWorkPolicy.KEEP, req
            )
        }

        fun now(context: Context) {
            val req = OneTimeWorkRequestBuilder<SyncWorker>().setConstraints(net).build()
            WorkManager.getInstance(context).enqueueUniqueWork(
                "kcal-sync-now", ExistingWorkPolicy.REPLACE, req
            )
        }
    }
}
