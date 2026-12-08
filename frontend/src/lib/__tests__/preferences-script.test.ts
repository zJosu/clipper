import { describe, expect, it } from "vitest";

import {
  LEGACY_STORAGE_KEYS,
  LOGO_STORAGE_KEY,
  PREFERENCES_SCRIPT,
  SIDEBAR_STORAGE_KEY,
  THEME_STORAGE_KEY,
} from "../preferences-script";

/** Run the inline <head> script against an in-memory localStorage and a minimal <html> element. */
function run(initial: Record<string, string>) {
  const store = new Map(Object.entries(initial));
  const localStorage = {
    getItem: (k: string) => (store.has(k) ? (store.get(k) as string) : null),
    setItem: (k: string, v: string) => void store.set(k, String(v)),
    removeItem: (k: string) => void store.delete(k),
  };
  const classes = new Set<string>();
  const attrs = new Map<string, string>();
  const document = {
    documentElement: {
      classList: { add: (c: string) => void classes.add(c), remove: (c: string) => void classes.delete(c) },
      setAttribute: (k: string, v: string) => void attrs.set(k, v),
    },
  };
  new Function("localStorage", "document", PREFERENCES_SCRIPT)(localStorage, document);
  return { store, classes, attrs };
}

describe("PREFERENCES_SCRIPT", () => {
  it("uses Clipper storage keys", () => {
    expect(THEME_STORAGE_KEY).toBe("clipper-theme");
    expect(SIDEBAR_STORAGE_KEY).toBe("clipper-sidebar");
    expect(LOGO_STORAGE_KEY).toBe("clipper-logo");
  });

  it("defaults to dark + expanded sidebar", () => {
    const { classes, attrs } = run({});
    expect([...classes]).toEqual(["dark"]);
    expect(attrs.get("data-sidebar")).toBe("expanded");
    expect(attrs.has("data-logo")).toBe(false);
  });

  it("migrates the pre-rename keys once and applies them", () => {
    const { store, classes, attrs } = run({
      [LEGACY_STORAGE_KEYS[THEME_STORAGE_KEY]]: "light",
      [LEGACY_STORAGE_KEYS[SIDEBAR_STORAGE_KEY]]: "collapsed",
      [LOGO_STORAGE_KEY]: "c",
    });
    expect(classes.has("light")).toBe(true);
    expect(classes.has("dark")).toBe(false);
    expect(attrs.get("data-sidebar")).toBe("collapsed");
    expect(attrs.get("data-logo")).toBe("c");
    expect(store.get(THEME_STORAGE_KEY)).toBe("light");
    expect(store.get(SIDEBAR_STORAGE_KEY)).toBe("collapsed");
    for (const legacy of Object.values(LEGACY_STORAGE_KEYS)) expect(store.has(legacy)).toBe(false);
  });

  it("never overwrites a value already stored under the new key", () => {
    const { store, classes } = run({ [THEME_STORAGE_KEY]: "dark", [LEGACY_STORAGE_KEYS[THEME_STORAGE_KEY]]: "light" });
    expect(classes.has("dark")).toBe(true);
    expect(store.get(THEME_STORAGE_KEY)).toBe("dark");
    expect(store.has(LEGACY_STORAGE_KEYS[THEME_STORAGE_KEY])).toBe(false);
  });

  it("ignores an invalid logo variant", () => {
    expect(run({ [LOGO_STORAGE_KEY]: "<script>" }).attrs.has("data-logo")).toBe(false);
  });
});
