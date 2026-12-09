/** @implements COM-2080 — load lazy diagram chunks from the webview's assets. */
export function webviewRuntime(source: string, baseUrl: string): string {
  const base = JSON.stringify(baseUrl);
  // Next's main chunk resets the public path to "/_next/" at startup, which
  // resolves lazy chunks against the vscode-webview:// origin; keep the base.
  const pin = `(function(){var set;Object.defineProperty(globalThis,"__next_set_public_path__",{configurable:true,`
    + `get:function(){return function(){if(set)set(${base});};},set:function(f){set=f;}});})();`;
  return (pin + source.replace(/\.p\s*=\s*"\/_next\/"/g, () => `.p=${base}`))
    .replace(/<\/script>/gi, "<\\/script>");
}
