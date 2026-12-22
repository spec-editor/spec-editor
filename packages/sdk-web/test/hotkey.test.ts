import { test } from "node:test";
import assert from "node:assert/strict";
import { matchesHotkey, parseHotkey } from "../src/hotkey.ts";

test("parseHotkey: the documented default 'Alt+Shift+B'", () => {
  const d = parseHotkey("Alt+Shift+B");
  assert.deepEqual(d, { alt: true, shift: true, ctrl: false, meta: false, key: "B" });
});

test("parseHotkey: case-insensitive modifiers, any order", () => {
  const d = parseHotkey("shift+alt+b");
  assert.deepEqual(d, { alt: true, shift: true, ctrl: false, meta: false, key: "B" });
});

test("parseHotkey: recognizes ctrl/control and meta/cmd/command aliases", () => {
  assert.equal(parseHotkey("Control+K").ctrl, true);
  assert.equal(parseHotkey("Cmd+K").meta, true);
  assert.equal(parseHotkey("Command+K").meta, true);
  assert.equal(parseHotkey("Meta+K").meta, true);
});

test("parseHotkey: multi-character keys keep their casing", () => {
  const d = parseHotkey("Alt+F1");
  assert.equal(d.key, "F1");
});

test("matchesHotkey: matches only when modifiers and key line up exactly", () => {
  const d = parseHotkey("Alt+Shift+B");
  assert.equal(matchesHotkey({ key: "b", altKey: true, shiftKey: true }, d), true);
  assert.equal(matchesHotkey({ key: "B", altKey: true, shiftKey: true, ctrlKey: false }, d), true);
  assert.equal(matchesHotkey({ key: "b", altKey: true }, d), false); // missing shift
  assert.equal(matchesHotkey({ key: "b", altKey: true, shiftKey: true, ctrlKey: true }, d), false); // extra ctrl
  assert.equal(matchesHotkey({ key: "c", altKey: true, shiftKey: true }, d), false); // wrong key
});
