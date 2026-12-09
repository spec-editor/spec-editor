/** @implements COM-2080 — keep webview reads within the server's HTTP budget. */
import * as http from "http";

export class McpHttpClient {
  // The bridge can fan out many reads at once. Reserve server capacity for
  // SSE and browser asset/file requests, which use other connections.
  private readonly agent = new http.Agent({ maxSockets: 8, maxTotalSockets: 8 });

  call(port: number, method: string, params?: unknown): Promise<any> {
    const body = JSON.stringify({ jsonrpc: "2.0", id: 1, method, params });
    return new Promise((resolve, reject) => {
      const request = http.request({
        hostname: "127.0.0.1", port, path: "/mcp", method: "POST", agent: this.agent,
        headers: { "Content-Type": "application/json", "Content-Length": Buffer.byteLength(body) },
      }, (response) => {
        let data = "";
        response.setEncoding("utf8");
        response.on("data", (chunk: string) => { data += chunk; });
        response.on("error", reject);
        response.on("end", () => {
          if (response.statusCode !== 200) {
            reject(new Error(`MCP HTTP ${response.statusCode}: ${data.slice(0, 100)}`));
            return;
          }
          try { resolve(JSON.parse(data)); }
          catch { reject(new Error(`Invalid JSON: ${data.slice(0, 100)}`)); }
        });
      });
      request.on("error", reject);
      request.end(body);
    });
  }

  dispose(): void { this.agent.destroy(); }
}
