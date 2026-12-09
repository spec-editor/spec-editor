package com.speceditor.actions

import com.intellij.openapi.project.Project
import com.intellij.openapi.ui.Messages
import com.speceditor.McpServerManager
import com.speceditor.SpecEditorProjectService
import com.speceditor.SpecEditorSettings
import java.net.InetSocketAddress
import java.net.Socket

/**
 * Shared precondition for actions that call the MCP server.
 *
 * @implements COM-620
 */
object ServerGuard {
    const val NOT_RUNNING_MESSAGE = "Spec Editor server is not running."

    /** True when something accepts connections on 127.0.0.1:[port]. */
    fun isRunning(port: Int): Boolean = try {
        Socket().use { it.connect(InetSocketAddress("127.0.0.1", port), 500) }
        true
    } catch (_: Exception) {
        false
    }

    /**
     * Reports [NOT_RUNNING_MESSAGE] with an offer to start the server when it is down.
     * Returns true only if the server is (or has just been made) reachable.
     */
    fun require(project: Project, port: Int): Boolean {
        if (isRunning(port)) return true
        val start = Messages.showYesNoDialog(
            project, "$NOT_RUNNING_MESSAGE Start it now?", "Spec Editor", Messages.getQuestionIcon()
        ) == Messages.YES
        if (!start) return false
        val service = SpecEditorProjectService.getInstance(project)
        val path = project.basePath ?: return false
        val manager = McpServerManager(path)
        if (!manager.start(SpecEditorSettings.getInstance().state)) {
            Messages.showErrorDialog(project, "Failed to start the Spec Editor server.", "Spec Editor")
            return false
        }
        service.mcpPort = manager.port
        service.isMcpRunning = true
        return true
    }
}
