package com.speceditor

import com.speceditor.actions.ServerGuard
import java.io.File
import java.net.ServerSocket
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue

/** @implements COM-620 */
class StaticActionsTest {
    private val descriptor = File("src/main/resources/META-INF/plugin.xml").readText()

    @Test
    fun descriptorDeclaresExpectedActions() {
        val ids = Regex("""<action id="([^"]+)"""").findAll(descriptor).map { it.groupValues[1] }.toList()
        assertEquals(
            listOf(
                "SpecEditor.OpenProject", "SpecEditor.NewProject", "SpecEditor.CreateElement",
                "SpecEditor.ViewDiagram", "SpecEditor.Validate", "SpecEditor.SetApiKey",
            ),
            ids,
        )
    }

    @Test
    fun sourcesContainNoRemovedCliCommands() {
        // Names are assembled from parts so this test file does not itself contain the removed commands.
        // Joined at run time (not constant-folded) so the compiled class does not contain them either.
        val removed = listOf(listOf("ana", "lyze"), listOf("install", "-vscode"), listOf("start", "-agents"), listOf("dr", "ain"))
            .map { "spec-editor " + it.joinToString("") }
        val offenders = File("src/main").walkTopDown()
            .filter { it.isFile && it.extension in setOf("kt", "xml") }
            .flatMap { f -> val t = f.readText(); removed.filter { t.contains(it) }.map { "${f.path}: $it" } }
            .toList()
        assertTrue(offenders.isEmpty(), "removed CLI commands referenced: $offenders")
    }

    @Test
    fun serverActionReportsNotRunning() {
        val port = ServerSocket(0).use { it.localPort }
        assertFalse(ServerGuard.isRunning(port))
        assertTrue(ServerGuard.NOT_RUNNING_MESSAGE.contains("not running"))
    }
}
