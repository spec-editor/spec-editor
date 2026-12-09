// @vitest-environment jsdom
/**
 * @implements REQ-054
 *
 * The same rules `tests/test_ui_checks.py` pins for the Python half
 * (`src/ui/checks.py`): an address that resolves back onto the running app is
 * refused, an address elsewhere is embeddable, an unreadable address fails
 * closed, and a loaded document that is the spec-editor is caught at whatever
 * frame depth it sits at.
 */
import { describe, expect, it } from "vitest";
import {
  STAND_URL_ATTRIBUTE,
  specEditorDocumentDepth,
  standDocumentSelfReference,
  standUrlSelfReference,
} from "../standSelfReference";

const APP = "https://editor.example/?view=workspace&tab=stand";

function htmlDoc(title = "stand"): Document {
  return document.implementation.createHTMLDocument(title);
}

function withFrame(parent: Document, child: Document | null): Document {
  const frame = parent.createElement("iframe");
  Object.defineProperty(frame, "contentDocument", { value: child, configurable: true });
  parent.body.appendChild(frame);
  return parent;
}

describe("standUrlSelfReference (REQ-054)", () => {
  it("refuses the app's own origin and route", () => {
    const check = standUrlSelfReference("https://editor.example/", APP);
    expect(check.verdict).toBe("self");
    expect(check.embeddable).toBe(false);
    expect(check.attribute).toBe(STAND_URL_ATTRIBUTE);
    expect(check.checkedUrl).toBe("https://editor.example/");
  });

  it("ignores query and port defaults when comparing", () => {
    expect(standUrlSelfReference("https://EDITOR.example:443/?stand=2", APP).verdict).toBe("self");
  });

  it("refuses a route nested under the app's own route", () => {
    const app = "https://editor.example/app";
    expect(standUrlSelfReference("https://editor.example/app/inner", app).verdict).toBe("self");
    expect(standUrlSelfReference("https://editor.example/stand", app).verdict).toBe("external");
  });

  it("embeds another origin, and another path when the app is served at the root", () => {
    expect(standUrlSelfReference("https://stand.example/", APP).embeddable).toBe(true);
    expect(standUrlSelfReference("https://editor.example/stand/", APP).embeddable).toBe(true);
  });

  it("resolves a relative address against the app address before comparing", () => {
    expect(standUrlSelfReference("/", APP).verdict).toBe("self");
    expect(standUrlSelfReference("/stand", APP).verdict).toBe("external");
  });

  it("fails closed on an empty or unreadable address", () => {
    for (const raw of ["", "   ", "javascript:alert(1)", "about:blank", null]) {
      const check = standUrlSelfReference(raw, APP);
      expect(check.verdict).toBe("unknown");
      expect(check.embeddable).toBe(false);
      expect(check.reason).toContain(raw && raw.trim() ? "not embedded" : STAND_URL_ATTRIBUTE);
    }
  });
});

describe("specEditorDocumentDepth (REQ-054)", () => {
  it("finds the spec-editor in the loaded document itself", () => {
    const doc = htmlDoc();
    doc.body.innerHTML = '<div data-spec-id="WID-065"></div>';
    expect(specEditorDocumentDepth(doc)).toBe(0);
  });

  it("finds it by document title as well", () => {
    expect(specEditorDocumentDepth(htmlDoc("Spec-Editor — Workspace"))).toBe(0);
  });

  it("finds it through the loaded document's own nested frames, at any depth", () => {
    const deepest = htmlDoc();
    deepest.body.innerHTML = '<div data-spec-id="SCR-020"></div>';
    const nested = withFrame(htmlDoc(), deepest);
    expect(specEditorDocumentDepth(withFrame(htmlDoc(), nested))).toBe(2);
  });

  it("passes a stand with frames of its own, and an inaccessible cross-origin frame", () => {
    const stand = withFrame(htmlDoc("Product stand"), htmlDoc("Checkout"));
    expect(specEditorDocumentDepth(stand)).toBeNull();
    expect(specEditorDocumentDepth(withFrame(htmlDoc("Product stand"), null))).toBeNull();
    expect(specEditorDocumentDepth(null)).toBeNull();
  });

  it("terminates on a frame cycle instead of recursing forever", () => {
    const outer = htmlDoc("Product stand");
    withFrame(outer, outer);
    expect(specEditorDocumentDepth(outer)).toBeNull();
  });
});

describe("standDocumentSelfReference (REQ-054)", () => {
  it("names the nesting depth it was found at", () => {
    expect(standDocumentSelfReference(0, "https://stand.example/").reason).toContain(
      "The loaded document",
    );
    const deep = standDocumentSelfReference(2, "https://stand.example/");
    expect(deep.verdict).toBe("self");
    expect(deep.embeddable).toBe(false);
    expect(deep.reason).toContain("nesting level 2");
    expect(deep.checkedUrl).toBe("https://stand.example/");
  });
});
