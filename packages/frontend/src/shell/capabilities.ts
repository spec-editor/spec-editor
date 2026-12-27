"use client";

/**
 * Runtime capability feature store populated from `GET /capabilities`.
 *
 * Used to gate paid-only features (such as `tablet-ui` and `voice-input`)
 * strictly on server-advertised plugin capabilities without hardcoding any
 * plugin names in the open-source frontend shell.
 */
import { useEffect, useState } from "react";

let loaded = false;
let featureSet = new Set<string>();
const listeners = new Set<() => void>();

function syncDomDataset(): void {
  if (typeof document === "undefined") return;
  const root = document.documentElement;
  if (!loaded && !readOverrideFeatures()) {
    delete root.dataset.tabletUi;
    delete root.dataset.voiceInput;
    return;
  }
  root.dataset.tabletUi = hasCapabilityFeature("tablet-ui") ? "enabled" : "disabled";
  root.dataset.voiceInput = hasCapabilityFeature("voice-input") ? "enabled" : "disabled";
}

function readOverrideFeatures(): string[] | null {
  if (typeof window === "undefined") return null;
  const raw = (window as unknown as Record<string, unknown>).__SPEC_EDITOR_FEATURES__;
  if (Array.isArray(raw)) {
    return raw.filter((v): v is string => typeof v === "string");
  }
  return null;
}

export function setCapabilityFeatures(features: Iterable<string>): void {
  loaded = true;
  featureSet = new Set(Array.from(features, (f) => String(f).trim()).filter(Boolean));
  syncDomDataset();
  listeners.forEach((fn) => fn());
}

export function resetCapabilityFeatures(): void {
  loaded = false;
  featureSet = new Set();
  syncDomDataset();
  listeners.forEach((fn) => fn());
}

export function areCapabilitiesLoaded(): boolean {
  return loaded || readOverrideFeatures() !== null;
}

export function hasCapabilityFeature(feature: string): boolean {
  const override = readOverrideFeatures();
  if (override !== null) {
    return override.includes(feature);
  }
  return featureSet.has(feature);
}

/**
 * React hook returning whether `feature` is advertised by `/capabilities`.
 * While capabilities have not yet been fetched (`loaded === false`), returns
 * `fallbackWhileUnloaded` (defaults to `false` for strict paid-only gating).
 */
export function useCapabilityFeature(feature: string, fallbackWhileUnloaded = false): boolean {
  const read = () => (areCapabilitiesLoaded() ? hasCapabilityFeature(feature) : fallbackWhileUnloaded);
  const [enabled, setEnabled] = useState<boolean>(read);

  useEffect(() => {
    const update = () => setEnabled(read());
    update();
    listeners.add(update);
    return () => {
      listeners.delete(update);
    };
  }, [feature, fallbackWhileUnloaded]);

  return enabled;
}
