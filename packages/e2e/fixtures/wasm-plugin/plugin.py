"""E2E fixture plugin whose UI ships a ``.wasm`` asset.

@implements COM-1509 — the e2e stand registers it so ``@plugin-wasm-asset``
fetches a real plugin ``.wasm`` through ``serve_plugin_asset``. Its entry
registers nothing, so no other scenario sees it.
"""

from pathlib import Path

from src.hooks import SpecEditorPlugin, register_test_plugin

UI_DIR = Path(__file__).resolve().parent / "ui"


class E2eWasmPlugin(SpecEditorPlugin):
    def capabilities(self) -> dict:
        return {"name": "e2e-wasm", "version": "0.1.0", "features": []}

    def frontend_manifest(self):
        return {
            "name": "e2e-wasm",
            "version": "0.1.0",
            "entry": "entry.js",
            "styles": [],
            "sections": [],
            "requires_core": ">=0.0.0",
        }

    def frontend_static_dir(self):
        return UI_DIR


def register() -> None:
    register_test_plugin(E2eWasmPlugin())
