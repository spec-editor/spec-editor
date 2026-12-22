export interface HotkeyDescriptor {
  alt: boolean;
  shift: boolean;
  ctrl: boolean;
  meta: boolean;
  /** Upper-cased single key, e.g. "B". */
  key: string;
}

export interface KeyboardEventLike {
  key: string;
  altKey?: boolean;
  shiftKey?: boolean;
  ctrlKey?: boolean;
  metaKey?: boolean;
}

const MODIFIER_ALIASES: Record<string, keyof Omit<HotkeyDescriptor, "key">> = {
  alt: "alt",
  option: "alt",
  shift: "shift",
  ctrl: "ctrl",
  control: "ctrl",
  meta: "meta",
  cmd: "meta",
  command: "meta",
};

/** Parses combos like `"Alt+Shift+B"` (case-insensitive, any order). */
export function parseHotkey(combo: string): HotkeyDescriptor {
  const descriptor: HotkeyDescriptor = { alt: false, shift: false, ctrl: false, meta: false, key: "" };
  const parts = combo
    .split("+")
    .map((p) => p.trim())
    .filter(Boolean);

  for (const part of parts) {
    const lower = part.toLowerCase();
    const modifier = MODIFIER_ALIASES[lower];
    if (modifier) {
      descriptor[modifier] = true;
    } else {
      descriptor.key = part.length === 1 ? part.toUpperCase() : part;
    }
  }
  return descriptor;
}

/** Whether a keyboard event matches a previously parsed hotkey descriptor. */
export function matchesHotkey(event: KeyboardEventLike, descriptor: HotkeyDescriptor): boolean {
  const key = event.key.length === 1 ? event.key.toUpperCase() : event.key;
  return (
    key === descriptor.key &&
    Boolean(event.altKey) === descriptor.alt &&
    Boolean(event.shiftKey) === descriptor.shift &&
    Boolean(event.ctrlKey) === descriptor.ctrl &&
    Boolean(event.metaKey) === descriptor.meta
  );
}
