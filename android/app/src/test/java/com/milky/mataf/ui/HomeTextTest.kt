package com.milky.mataf.ui

import com.milky.mataf.core.Scheduler
import com.milky.mataf.data.Schedule
import com.milky.mataf.ui.components.ToastMsg
import com.milky.mataf.ui.components.toastMillis
import com.milky.mataf.ui.screens.sameTime
import com.milky.mataf.ui.screens.undoneText
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class HomeTextTest {
    @Test
    fun undoingRingNowTellsOtherDevicesStaySilent() {
        assertTrue("다른 기기에서는 이 종이 정해진 시간에 울리지 않아요" in undoneText(Scheduler.FIRED))
        assertEquals("건너뛰기를 취소했어요. 정해진 시간에 울려요", undoneText(Scheduler.SKIP))   // 건너뛰기는 모든 기기에서 되돌아간다
    }

    @Test
    fun longToastStaysLongEnoughToRead() {
        assertEquals(2600L, toastMillis(ToastMsg("저장했어요")))
        assertEquals(6000L, toastMillis(ToastMsg("저장했어요", action = "되돌리기")))
        assertEquals(6000L, toastMillis(ToastMsg(undoneText(Scheduler.FIRED))))
    }

    private fun bell(id: Long, mask: Int, hhmm: String, enabled: Boolean = true) =
        Schedule(id, 1, "종 $id", mask, hhmm, 1, null, enabled, "학교종", "bell1.wav", 1.0)

    @Test
    fun sameTimeFindsAnotherEnabledBellOnTheSameDay() {
        val all = listOf(bell(1, 31, "10:00"), bell(2, 96, "10:00"), bell(3, 31, "11:00"), bell(4, 31, "12:00", enabled = false))
        assertEquals(1L, sameTime(all, 9, 1, "10:00")?.id)       // 월요일
        assertEquals(2L, sameTime(all, 9, 32, "10:00")?.id)      // 토요일
        assertNull(sameTime(all, 1, 31, "10:00"))                // 자기 자신과 요일이 다른 종은 아니다
        assertNull(sameTime(all, 9, 31, "12:00"))                // 꺼 둔 종
        assertNull(sameTime(all, 9, 31, "10:05"))
    }
}
