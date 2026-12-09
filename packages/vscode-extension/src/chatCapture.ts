import * as fs from "fs";
import * as os from "os";
import * as path from "path";

/** Command that registers a workspace as a project of the installation. */
export const REGISTER_COMMAND = "spec-editor init";

export interface CaptureRoute {
  key: string;
  projectPath: string;
  port: number;
}

function real(p: string): string {
  try { return fs.realpathSync(p); } catch { return path.resolve(p); }
}

/**
 * @implements COM-2144.route_chat_capture
 * The project registered for the window's workspace folder in the installation
 * registry (projects.json under SPEC_EDITOR_HOME, else ~/.spec-editor), found
 * by its path and addressed by its own recorded MCP port; null when the
 * workspace is not a registered project. specEditor.mcpPort is never consulted.
 */
export function resolveCaptureRoute(
  workspaceRoot: string,
  env: NodeJS.ProcessEnv = process.env,
): CaptureRoute | null {
  const home = env.SPEC_EDITOR_HOME || path.join(os.homedir(), ".spec-editor");
  let registry: Record<string, any>;
  try {
    registry = JSON.parse(fs.readFileSync(path.join(home, "projects.json"), "utf8"));
  } catch {
    return null;
  }
  const wanted = real(workspaceRoot);
  for (const [key, record] of Object.entries(registry)) {
    const port = record?.ports?.mcp;
    if (record?.path && real(record.path) === wanted && Number.isInteger(port)) {
      return { key, projectPath: record.path, port };
    }
  }
  return null;
}

/** JSON-RPC call to the MCP server listening on `port` (McpHttpClient.call). */
export type McpCall = (port: number, method: string, params?: unknown) => Promise<any>;

/**
 * @implements COM-2144.route_chat_capture
 * Writes a captured Copilot prompt as a source into the window's registered
 * project and returns the chat reply (markdown). An unregistered workspace
 * writes nothing and the reply names the registering command.
 */
export async function captureChatPrompt(
  prompt: string,
  workspaceRoot: string | undefined,
  call: McpCall,
  env: NodeJS.ProcessEnv = process.env,
): Promise<string> {
  const route = workspaceRoot ? resolveCaptureRoute(workspaceRoot, env) : null;
  if (!route) {
    return `⚠️ This workspace is not a registered Spec Editor project; nothing was captured. Register it with \`${REGISTER_COMMAND}\`.`;
  }
  const data: any = await call(route.port, "tools/call", {
    name: "write_element",
    arguments: {
      aspect: "sources", element_type: "source",
      title: prompt.substring(0, 80), content: prompt,
      status: "draft", tags: ["copilot-chat", "auto-captured"], intent: "create",
      project_path: route.projectPath, project_key: route.key,
    },
  });
  if (data?.result?.isError) throw new Error(data.result.content?.[0]?.text || "MCP error");
  let result: any = {};
  try { result = JSON.parse(data?.result?.content?.[0]?.text || "{}"); } catch { /* plain text */ }
  if (result?.status === "error") throw new Error(result.message || result.error || "MCP error");
  const elId = result?.element_id || result?.id || "SRC-???";
  return `✅ Captured as **${elId}**\n\n> ${prompt.substring(0, 300)}`;
}
