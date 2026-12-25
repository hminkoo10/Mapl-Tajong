package com.milky.mataf.core

import android.app.AlarmManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.provider.Settings
import com.milky.mataf.MainActivity
import com.milky.mataf.data.Repo
import java.time.ZoneId

/**
 * 다음 종 하나만 AlarmManager 에 '알람 시계'로 걸어 둔다. (절전 중에도 정확히 깨어난다)
 * 종이 울리면 그다음 종을 다시 건다. 시간표가 바뀔 때도 다시 건다.
 */
object Alarms {
    private const val REQ_RING = 7001
    private const val REQ_SHOW = 7002
    const val ACTION_RING = "com.milky.mataf.RING"
    const val EXTRA_ID = "schedule_id"
    const val EXTRA_AT = "run_at"

    fun canExact(ctx: Context): Boolean {
        val am = ctx.getSystemService(AlarmManager::class.java)
        return Build.VERSION.SDK_INT < Build.VERSION_CODES.S || am.canScheduleExactAlarms()
    }

    fun openExactSettings(ctx: Context) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            ctx.startActivity(Intent(Settings.ACTION_REQUEST_SCHEDULE_EXACT_ALARM).apply {
                data = Uri.parse("package:${ctx.packageName}")
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            })
        }
    }

    private fun ringIntent(ctx: Context, id: Long = -1, at: Long = 0): PendingIntent {
        val i = Intent(ctx, RingReceiver::class.java).apply {
            action = ACTION_RING
            putExtra(EXTRA_ID, id)
            putExtra(EXTRA_AT, at)
        }
        return PendingIntent.getBroadcast(ctx, REQ_RING, i, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
    }

    private fun showIntent(ctx: Context): PendingIntent {
        val i = Intent(ctx, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP)
        return PendingIntent.getActivity(ctx, REQ_SHOW, i, PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE)
    }

    /** 다음 종을 다시 계산해서 건다. 멈춤 중이거나 종이 없으면 걸린 알람을 지운다. */
    fun reschedule(ctx: Context) {
        val am = ctx.getSystemService(AlarmManager::class.java)
        val repo = Repo(ctx)
        // 이 기기에서 종을 울리지 않게 해 두었으면 아무것도 걸지 않는다
        val ev = if (Scheduler.isPaused(repo) || !Cloud.ringsHere(repo)) null else Scheduler.next(repo)
        if (ev == null) {
            am.cancel(ringIntent(ctx))
            AppEvents.changed()
            return
        }
        val at = ev.runAt.atZone(ZoneId.systemDefault()).toInstant().toEpochMilli()
        val pi = ringIntent(ctx, ev.scheduleId, at)
        try {
            if (canExact(ctx)) {
                am.setAlarmClock(AlarmManager.AlarmClockInfo(at, showIntent(ctx)), pi)
            } else {
                // 정확한 알람 권한이 없을 때: 조금 늦을 수 있지만 절전 중에도 울리게
                am.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, at, pi)
            }
        } catch (e: SecurityException) {
            am.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, at, pi)
        }
        AppEvents.changed()
    }
}

/** 알람이 울리면 종을 울리는 서비스를 깨운다. */
class RingReceiver : BroadcastReceiver() {
    override fun onReceive(ctx: Context, intent: Intent) {
        if (intent.action == BellService.ACTION_REMOTE) {
            BellService.startFrom(ctx, intent)
            return
        }
        val id = intent.getLongExtra(Alarms.EXTRA_ID, -1)
        val at = intent.getLongExtra(Alarms.EXTRA_AT, 0)
        if (id < 0) {
            Alarms.reschedule(ctx); return
        }
        // 정확한 알람이 아니면(권한이 꺼짐) 앱이 뒤에 있을 때 울림 서비스를 켜지 못할 수 있다 → 놓친 것으로 남기고 다음 종을 건다
        ringOrNext({ BellService.ringScheduled(ctx, id, at) }, {
            val repo = Repo(ctx)
            repo.schedule(id)?.let {
                repo.log(id, it.name, it.soundName, "MISSED", if (Alarms.canExact(ctx)) "" else "알람 및 리마인더 꺼짐")
            }
        }, { Alarms.reschedule(ctx) })
    }
}

/**
 * 부팅·앱 업데이트·시간 변경 뒤에 다음 종을 다시 걸고, 필요하면 클라우드 연결 서비스를 켠다.
 * 로그인하지 않아서 울리지 못하는 종이 있으면 (예: 로그인이 필요해진 버전으로 업데이트) 알림으로 알린다.
 */
class BootReceiver : BroadcastReceiver() {
    override fun onReceive(ctx: Context, intent: Intent) {
        Alarms.reschedule(ctx)
        CloudService.sync(ctx)
        if (!Cloud.isLoggedIn() && (intent.action == Intent.ACTION_BOOT_COMPLETED || intent.action == Intent.ACTION_MY_PACKAGE_REPLACED)) {
            val repo = Repo(ctx)
            if (!Scheduler.isPaused(repo) && Scheduler.next(repo) != null) {
                CloudService.notifyLogin(ctx, "마고에듀 통합 클라우드에 로그인해야 이 기기에서 종이 울려요. 앱을 열어 로그인하세요.")
            }
        }
    }
}
