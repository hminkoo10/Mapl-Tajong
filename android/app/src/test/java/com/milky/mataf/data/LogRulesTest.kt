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
    fun withoutOwnResultTheLastOneWinsAndRingWinsTies() {
        val others = listOf(row("10:00:00", 1, "PLAYED", "2층 태블릿"), row("10:00:00", 1, "FAILED", "교무실 PC"),
            row("10:50:00", 2, "MISSED", "교무실 PC"), row("10:51:00", 2, "PLAYED", "2층 태블릿"))
        assertEquals(mapOf(1L to ("PLAYED" to "2층 태블릿"), 2L to ("PLAYED" to "2층 태블릿")), mergeResults(emptyList(), others))
    }
}
