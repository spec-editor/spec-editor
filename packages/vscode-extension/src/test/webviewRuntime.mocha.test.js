/** @implements COM-2080 */
"use strict";
const assert = require("node:assert/strict");
const vm = require("node:vm");
const { webviewRuntime } = require("../../dist/webviewRuntime.test.js");

describe("settle_diagram_view lazy chunks", () => {
  for (const binding of ["c", "o"]) {
    it(`loads a lazy view when webpack names its chunk URL ${binding}`, () => {
      const source = `var r={u:t=>t+".js"};r.p="/_next/";
        function load(t){var ${binding}=r.p+r.u(t);return ${binding};}`;
      const context = vm.createContext({});
      vm.runInContext(webviewRuntime(source, "https://webview.example/assets/_next/"), context);
      assert.equal(context.load("interaction"), "https://webview.example/assets/_next/interaction.js");
    });
  }

  it("keeps the webview base when Next resets the public path at startup", () => {
    const source = `var r={u:t=>t+".js"};r.p="/_next/";self.r=r;`;
    const context = vm.createContext({});
    context.self = context;
    vm.runInContext(webviewRuntime(source, "https://webview.example/assets/_next/"), context);
    vm.runInContext(`"use strict";self.__next_set_public_path__=e=>{r.p=e};__next_set_public_path__(""+"/_next/");`, context);
    assert.equal(context.r.p + context.r.u("interaction"), "https://webview.example/assets/_next/interaction.js");
  });
});
