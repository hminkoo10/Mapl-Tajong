package com.milky.mataf.core

import android.content.Context
import android.media.AudioAttributes
import android.media.AudioManager
import android.media.MediaPlayer
import android.media.audiofx.LoudnessEnhancer
import android.net.Uri
import android.os.PowerManager
import android.provider.OpenableColumns
import com.milky.mataf.data.Repo
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import java.io.File
import kotlin.math.log10
import kotlin.math.roundToInt

/** 화면들이 다시 그려야 할 때 알리는 신호 */
object AppEvents {
    private val _version = MutableStateFlow(0L)
    val version: StateFlow<Long> = _version
    fun changed() {
        _version.value = _version.value + 1
    }
}

/** 울려도 들리지 않는 음량인지. 음량이 고정된 기기는 0으로 나와도 소리가 난다 */
internal fun silentVolume(fixed: Boolean, volume: Int): Boolean = !fixed && volume == 0

/** 종소리 파일 관리 */
object Sounds {
    val SUPPORTED = setOf("wav", "mp3", "ogg", "m4a", "aac", "flac", "opus", "webm", "3gp", "mp4")

    /** 앱에 든 기본 종 (BellPlayer 가 파일로 풀지 않고 앱에서 바로 연다 → 저장 공간이 꽉 차도 울린다) */
    const val DEFAULT_BELL = "assets/sounds/bell1.wav"

    fun dir(ctx: Context): File = File(ctx.filesDir, "sounds").apply { mkdirs() }

    fun file(ctx: Context, fileName: String): File = File(dir(ctx), File(fileName).name)

    /** 처음 실행할 때 기본 종소리(bell1~8)를 넣는다 */
    fun seed(ctx: Context) {
        val repo = Repo(ctx)
        if (repo.sounds().isNotEmpty()) return
        val names = ctx.assets.list("sounds")?.filter { it.endsWith(".wav") || it.endsWith(".mp3") }?.sorted() ?: return
        for (n in names) {
            val dst = file(ctx, n)
            if (!dst.exists()) ctx.assets.open("sounds/$n").use { input -> dst.outputStream().use { input.copyTo(it) } }
            repo.insertSound(n.substringBeforeLast('.'), n, 1.0)
        }
    }

    fun safeStem(name: String): String =
        name.replace(Regex("[\\\\/:*?\"<>|\\x00-\\x1f]+"), "_").trim(' ', '.').take(60).ifEmpty { "sound" }

    fun uniqueFile(ctx: Context, stem: String, ext: String): File {
        val e = ext.trimStart('.').lowercase()
        var f = File(dir(ctx), "${safeStem(stem)}.$e")
        var n = 2
        while (f.exists()) {
            f = File(dir(ctx), "${safeStem(stem)}_$n.$e"); n++
        }
        return f
    }

    fun displayName(ctx: Context, uri: Uri): String {
        ctx.contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
            if (c.moveToFirst()) c.getString(0)?.let { return it }
        }
        return uri.lastPathSegment?.substringAfterLast('/') ?: "sound"
    }

    /** 파일 앱에서 고른 소리를 복사해 등록한다 */
    fun importUri(ctx: Context, uri: Uri, name: String?, volume: Double): Long {
        val display = displayName(ctx, uri)
        val ext = display.substringAfterLast('.', "mp3").lowercase().let { if (it in SUPPORTED) it else "mp3" }
        val dst = uniqueFile(ctx, display.substringBeforeLast('.'), ext)
        ctx.contentResolver.openInputStream(uri).use { input ->
            requireNotNull(input) { "파일을 열 수 없어요." }
            dst.outputStream().use { input.copyTo(it) }
        }
        return Repo(ctx).insertSound(name?.trim()?.ifEmpty { null } ?: display.substringBeforeLast('.'), dst.name, volume)
    }

    fun importFile(ctx: Context, src: File, name: String, volume: Double = 1.0): Long {
        val dst = uniqueFile(ctx, name, src.extension.ifEmpty { "mp3" })
        src.copyTo(dst, overwrite = false)
        return Repo(ctx).insertSound(name, dst.name, volume)
    }

    fun durationMs(ctx: Context, fileName: String): Int? = try {
        val mp = MediaPlayer()
        mp.setDataSource(file(ctx, fileName).absolutePath)
        mp.prepare()
        val d = mp.duration
        mp.release()
        d
    } catch (e: Exception) {
        null
    }

    /** 기기 음량(미디어)이 0이라 종이 울려도 들리지 않는지 */
    fun silent(ctx: Context): Boolean = runCatching {
        val am = ctx.getSystemService(AudioManager::class.java)
        silentVolume(am.isVolumeFixed, am.getStreamVolume(AudioManager.STREAM_MUSIC))
    }.getOrDefault(false)

    /** 기기 음량(미디어)을 절반으로 켠다 ('소리 켜기'를 눌렀을 때만). 켜지 못했으면 false */
    fun unmute(ctx: Context): Boolean = runCatching {
        val am = ctx.getSystemService(AudioManager::class.java)
        am.setStreamVolume(AudioManager.STREAM_MUSIC, maxOf(1, am.getStreamMaxVolume(AudioManager.STREAM_MUSIC) / 2), AudioManager.FLAG_SHOW_UI)
    }.isSuccess

    fun formatDuration(ms: Int?): String {
        if (ms == null || ms <= 0) return "-"
        val s = ms / 1000.0
        if (s < 60) return "%.1f초".format(s)
        val t = s.roundToInt()
        val h = t / 3600
        return if (h > 0) "$h:%02d:%02d".format(t % 3600 / 60, t % 60) else "${t / 60}:%02d".format(t % 60)
    }
}

/**
 * 소리 재생 (앱 안 미리 듣기와 종 울리기에 함께 쓴다). 100%보다 크게는 LoudnessEnhancer 로 키운다.
 */
class BellPlayer(private val ctx: Context) {
    private var mp: MediaPlayer? = null
    private var boost: LoudnessEnhancer? = null
    var label: String = ""
        private set

    val isPlaying: Boolean get() = try { mp?.isPlaying == true } catch (e: Exception) { false }

    val positionMs: Int get() = try { mp?.currentPosition ?: 0 } catch (e: Exception) { 0 }

    private var failed: ((String) -> Unit)? = null

    fun play(path: String, volume: Double, label: String, onDone: (() -> Unit)? = null, onError: ((String) -> Unit)? = null) {
        if (prepare(path, volume, label, onDone, onError)) start()
    }

    /** 소리를 열어만 둔다 (start() 하면 곧바로 소리가 나게). 열지 못했으면 onError 를 부르고 false */
    fun prepare(path: String, volume: Double, label: String, onDone: (() -> Unit)? = null, onError: ((String) -> Unit)? = null): Boolean {
        stop()
        this.label = label
        val p = MediaPlayer()
        try {
            p.setAudioAttributes(
                AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA)
                    .setContentType(AudioAttributes.CONTENT_TYPE_MUSIC).build()
            )
            p.setWakeMode(ctx, PowerManager.PARTIAL_WAKE_LOCK)
            if (path == Sounds.DEFAULT_BELL) ctx.assets.openFd(path.removePrefix("assets/")).use {
                p.setDataSource(it.fileDescriptor, it.startOffset, it.length)
            } else p.setDataSource(path)
            p.prepare()
            val v = volume.coerceIn(0.0, 2.0)
            p.setVolume(v.coerceAtMost(1.0).toFloat(), v.coerceAtMost(1.0).toFloat())
            if (v > 1.0) {
                boost = try {
                    LoudnessEnhancer(p.audioSessionId).apply {
                        setTargetGain((2000 * log10(v)).roundToInt())   // mB: 2배 ≈ +6dB
                        enabled = true
                    }
                } catch (e: Exception) {
                    null
                }
            }
            p.setOnCompletionListener { stop(); onDone?.invoke() }
            p.setOnErrorListener { _, what, _ -> stop(); onError?.invoke("재생 오류 ($what)"); true }
            mp = p
            failed = onError
            return true
        } catch (e: Exception) {
            try { p.release() } catch (_: Exception) {}
            onError?.invoke(e.message ?: "재생하지 못했어요")
            return false
        }
    }

    /** 열어 둔 소리를 낸다 */
    fun start() {
        val p = mp ?: return
        try {
            p.start()
        } catch (e: Exception) {
            stop()
            failed?.invoke(e.message ?: "재생하지 못했어요")
        }
    }

    fun stop() {
        try { boost?.release() } catch (_: Exception) {}
        boost = null
        mp?.let {
            try { if (it.isPlaying) it.stop() } catch (_: Exception) {}
            try { it.release() } catch (_: Exception) {}
        }
        mp = null
    }
}

/** 앱 화면에서 쓰는 미리 듣기 (하나만) */
object Preview {
    private var player: BellPlayer? = null
    private val _playing = MutableStateFlow<String?>(null)
    val playing: StateFlow<String?> = _playing

    fun play(ctx: Context, path: String, volume: Double, label: String, onError: ((String) -> Unit)? = null) {
        val p = player ?: BellPlayer(ctx.applicationContext).also { player = it }
        _playing.value = label
        p.play(path, volume, label, onDone = { _playing.value = null }, onError = { _playing.value = null; onError?.invoke(it) })
    }

    fun stop() {
        player?.stop()
        _playing.value = null
    }

    fun positionMs(): Int = player?.positionMs ?: 0
}
