package com.milky.mataf.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** 설치 확인 창이 뜨지 못해도 업데이트를 다시 할 수 있는지 */
class UpdateInstallTest {
    @Test
    fun autoInstallStartsOnlyWhileAppIsVisible() {
        assertTrue(canAutoInstall("ready", auto = true, visible = true))
        assertFalse(canAutoInstall("ready", auto = true, visible = false))
        assertFalse(canAutoInstall("ready", auto = false, visible = true))
        assertFalse(canAutoInstall("installing", auto = true, visible = true))
    }

    @Test
    fun stuckInstallCanBeStartedAgain() {
        val s = unstick(UpdState("installing", progress = 1f))
        assertEquals("ready", s.state)
        assertEquals("설치를 마치지 못했어요. ‘업데이트’를 다시 누르세요.", s.message)
        for (other in listOf("idle", "available", "downloading", "ready")) assertEquals(UpdState(other), unstick(UpdState(other)))
    }
}
