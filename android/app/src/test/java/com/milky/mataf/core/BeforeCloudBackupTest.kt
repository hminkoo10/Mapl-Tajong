package com.milky.mataf.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File

class BeforeCloudBackupTest {
    @get:Rule val temp = TemporaryFolder(File("build"))

    private fun file(name: String, at: Long) = File(temp.root, name).apply { writeText("x"); setLastModified(at) }

    @Test
    fun findsTheLastBackupMadeBeforeConnecting() {
        assertNull(Backup.beforeCloud(File(temp.root, "missing")))
        assertNull(Backup.beforeCloud(temp.root))
        file("before-1.zip", 2_000_000)
        val last = file("before-0.zip", 3_000_000)
        file("other.txt", 4_000_000)
        assertEquals(last, Backup.beforeCloud(temp.root))
    }
}
