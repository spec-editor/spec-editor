/** @implements COM-2144.route_chat_capture — a Copilot capture goes to the window's registered project only; an unregistered workspace writes nothing. */
import { expect } from "@playwright/test";
import fs from "node:fs";
import http from "node:http";
import type { AddressInfo } from "node:net";
import { test } from "./console-guard.js";
import { mcpCallTool, mcpHeaders, readPorts } from "./helpers.js";
import { captureChatPrompt, REGISTER_COMMAND } from "../../vscode-extension/src/chatCapture";

/** The chat participant's transport: JSON-RPC POST to the port the route names. */
function mcpCall(port: number, method: string, params?: unknown): Promise<any> {
  const body = JSON.stringify({ jsonrpc: "2.0", id: 1, method, params });
  return new Promise((resolve, reject) => {
    const req = http.request(
      { host: "127.0.0.1", port, path: "/mcp", method: "POST", headers: { ...mcpHeaders(), "Content-Length": Buffer.byteLength(body) } },
      (res) => {
        const chunks: Buffer[] = [];
        res.on("data", (c: Buffer) => chunks.push(c));
        res.on("end", () => { try { resolve(JSON.parse(Buffer.concat(chunks).toString("utf8"))); } catch (e) { reject(e); } });
        res.on("error", reject);
      },
    );
    req.on("error", reject);
    req.end(body);
  });
}

test("captured prompt lands in the window's project only; unregistered workspace writes nothing @chat-capture-routing", async ({ page, stand }, testInfo) => {
  const { mcpPort } = readPorts();
  const keyB = stand.headers["X-Project-Key"];
  const pathB = fs.realpathSync(stand.headers["X-Project-Path"] ?? stand.projectDir);

  // Project A: registered, served by a recording stub — it must receive nothing.
  const aRequests: string[] = [];
  const serverA = http.createServer((req, res) => {
    req.on("data", (c) => aRequests.push(String(c)));
    req.on("end", () => res.end(JSON.stringify({ jsonrpc: "2.0", id: 1, result: { content: [{ text: "{}" }] } })));
  });
  await new Promise<void>((r) => serverA.listen(0, "127.0.0.1", r));
  const portA = (serverA.address() as AddressInfo).port;
  const pathA = testInfo.outputPath("project-a");
  const unregistered = testInfo.outputPath("unregistered");
  const home = testInfo.outputPath("home");
  for (const dir of [`${pathA}/aspects`, unregistered, home]) fs.mkdirSync(dir, { recursive: true });
  fs.writeFileSync(`${pathA}/project.yaml`, "key: chat-a\n");
  fs.writeFileSync(`${home}/projects.json`, JSON.stringify({
    "chat-a": { path: fs.realpathSync(pathA), ports: { mcp: portA } },
    [keyB]: { path: pathB, ports: { mcp: mcpPort } },
  }));
  const env = { SPEC_EDITOR_HOME: home };

  const errors: string[] = [];
  page.on("console", (m) => { if (m.type() === "error") errors.push(m.text()); });
  page.on("pageerror", (e) => errors.push(e.message));

  let created: string | undefined;
  try {
    const prompt = `Chat capture routing ${Date.now()}: add a Matomo link`;
    const replyB = await captureChatPrompt(prompt, pathB, mcpCall, env);
    created = replyB.match(/\*\*([A-Z]+(?:-[A-Z]+)*-\d+)\*\*/)?.[1];
    expect(created, replyB).toMatch(/^SRC-/);
    const element = JSON.parse(await mcpCallTool(mcpPort, "read_element", { element_id: created }));
    expect(element.aspect).toBe("sources");
    expect(element.tags).toEqual(expect.arrayContaining(["copilot-chat", "auto-captured"]));
    expect(aRequests, "project A received no capture").toEqual([]);
    expect(fs.readdirSync(`${pathA}/aspects`), "project A has no source").toEqual([]);

    const strayPrompt = `Unregistered capture ${Date.now()}`;
    const replyNone = await captureChatPrompt(strayPrompt, unregistered, mcpCall, env);
    expect(replyNone).toContain(REGISTER_COMMAND);
    expect(replyNone).toContain("nothing was captured");
    expect(aRequests).toEqual([]);
    const hits = await mcpCallTool(mcpPort, "search_elements", { query: strayPrompt });
    expect(hits).not.toContain("SRC-");

    await page.setContent(
      `<main data-testid="chat-capture-routing"><h3>Window B</h3><pre id="b"></pre><h3>Unregistered workspace</h3><pre id="none"></pre></main>`,
    );
    await page.locator("#b").evaluate((el, t) => { el.textContent = t; }, replyB);
    await page.locator("#none").evaluate((el, t) => { el.textContent = t; }, replyNone);
    await expect(page.getByTestId("chat-capture-routing")).toContainText(REGISTER_COMMAND);
    await testInfo.attach("chat replies", { body: await page.screenshot(), contentType: "image/png" });
    expect(errors, "no console error").toEqual([]);
  } finally {
    serverA.close();
    if (created) await mcpCallTool(mcpPort, "delete_element", { element_id: created, force: true }).catch(() => {});
  }
});
