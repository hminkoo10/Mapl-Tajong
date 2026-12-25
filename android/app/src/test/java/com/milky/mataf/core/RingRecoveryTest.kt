package com.milky.mataf.core

import org.junit.Assert.assertEquals
import org.junit.Test

/** 종을 울리다 오류가 나도 종이 조용해지지 않는지 */
class RingRecoveryTest {
    private val done = mutableListOf<String>()

    @Test
    fun errorWhileRingingStillSchedulesNextBell() {
        ringOrNext({ throw IllegalStateException("저장 공간") }, { done += "정리" }, { done += "다음 종" })
        assertEquals(listOf("정리", "다음 종"), done)
    }

    @Test
    fun errorWhileCleaningUpStillSchedulesNextBell() {
        ringOrNext({ throw IllegalStateException() }, { throw IllegalStateException() }, { done += "다음 종" })
        assertEquals(listOf("다음 종"), done)
    }

    @Test
    fun normalRingDoesNotScheduleTwice() {
        ringOrNext({ done += "울림" }, { done += "정리" }, { done += "다음 종" })
        assertEquals(listOf("울림"), done)
    }

    @Test
    fun bellRingsEvenWhenItsMarkCannotBeSaved() {
        markAndRing({ throw IllegalStateException("저장 공간") }) { done += "울림" }
        assertEquals(listOf("울림"), done)
        done.clear()
        markAndRing({ done += "표시" }) { done += "울림" }
        assertEquals(listOf("표시", "울림"), done)
    }

    @Test
    fun bellWithoutItsSoundFileRingsTheDefaultBell() {
        val opened = { it: String -> it in setOf("학교종", "기본 종") }
        assertEquals("학교종", openOrDefault("학교종", opened) { done += "기본 종을 엶"; "기본 종" })
        assertEquals(emptyList<String>(), done)
        assertEquals("기본 종", openOrDefault("없는 파일", opened) { "기본 종" })
        assertEquals("없는 파일", openOrDefault("없는 파일", opened) { "열지 못한 기본 종" })
        assertEquals("없는 파일", openOrDefault("없는 파일", opened) { throw IllegalStateException("저장 공간") })
    }
}
