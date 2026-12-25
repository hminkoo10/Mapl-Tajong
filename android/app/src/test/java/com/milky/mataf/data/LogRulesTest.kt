package com.milky.mataf.data

import org.junit.Assert.assertEquals
import org.junit.Test

/** 여러 기기 기록을 합치는 규칙 (데스크톱 today_results·played_count 와 같게) */
class LogRulesTest {
    private fun played(at: String, id: Long?, name: String, device: String = "") =
        LogEntry(1, "2026-11-03 $at", id, name, "학교종", "PLAYED", "", device)

    private fun row(at: String, id: Long, result: String, device: String = "") = Triple("2026-11-03 $at", id, result to device)

    @Test
    fun sameBellOnSeveralDevicesCountsOnce() {
        val logs = listOf(played("10:00:00", 1, "1교시"), played("10:00:01", 1, "1교시", "2층 태블릿"), played("10:00:00", 1, "1교시", "교무실 PC"),
            played("10:50:00", 2, "1교시 끝"), played("10:50:00", 2, "1교시 끝", "교무실 PC"))
        assertEquals(2, countRings(logs))
        assertEquals(3, countRings(logs + played("11:10:00", 1, "1교시")))   // 같은 종이라도 다른 때 울렸으면 따로
    }

    @Test
    fun ownResultIsShownBeforeOtherDevices() {
        val r = mergeResults(listOf(row("10:00:00", 1, "PLAYED")), listOf(row("10:30:00", 1, "MISSED", "교무실 PC")))
        assertEquals(mapOf(1L to ("PLAYED" to "")), r)
    }

    @Test
    fun missedAfterWakingDoesNotHideAnotherDevicesRing() {
        val rang = mapOf(1L to ("PLAYED" to "교실 PC"))
        assertEquals(rang, mergeResults(listOf(row("18:00:00", 1, "MISSED")), listOf(row("13:00:00", 1, "PLAYED", "교실 PC"))))
        // 종을 울리지 않는 기기에서 볼 때 (노트북이 깨어나 '놓침'을 나중에 적음)
        assertEquals(rang, mergeResults(emptyList(), listOf(row("13:00:00", 1, "PLAYED", "교실 PC"), row("18:00:00", 1, "MISSED", "원장님 노트북"))))
        // 어제 종의 '놓침'이 오늘 아침에 적혔어도 오늘 저녁 울림이 보인다
        assertEquals(rang, mergeResults(listOf(row("09:00:00", 1, "MISSED"), row("19:00:00", 1, "MISSED")),
            listOf(row("18:30:00", 1, "PLAYED", "교실 PC"))))
        assertEquals(mapOf(1L to ("MISSED" to "")), mergeResults(listOf(row("18:00:00", 1, "MISSED")), emptyList()))
    }

    @Test
    fun withoutOwnResultTheLastOneWinsAndRingWinsTies() {
        val others = listOf(row("10:00:00", 1, "PLAYED", "2층 태블릿"), row("10:00:00", 1, "FAILED", "교무실 PC"),
            row("10:50:00", 2, "MISSED", "교무실 PC"), row("10:51:00", 2, "PLAYED", "2층 태블릿"))
        assertEquals(mapOf(1L to ("PLAYED" to "2층 태블릿"), 2L to ("PLAYED" to "2층 태블릿")), mergeResults(emptyList(), others))
    }
}
