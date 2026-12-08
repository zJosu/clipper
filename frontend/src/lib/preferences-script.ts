/**
 * Server-safe constants for UI preferences (no "use client": imported by the root layout).
 * The inline script applies the persisted theme class and sidebar state to <html> before first paint.
 */
export const THEME_STORAGE_KEY = "clipper-theme";
export const SIDEBAR_STORAGE_KEY = "clipper-sidebar";
/** Keys used before the rename to Clipper: migrated once (copied to the new key, then removed) by the inline script. */
export const LEGACY_STORAGE_KEYS: Readonly<Record<string, string>> = {
  [THEME_STORAGE_KEY]: "clipstudio-theme",
  [SIDEBAR_STORAGE_KEY]: "clipstudio-sidebar",
};
/** Last logo variant seen in AppSettings.logo_variant (avoids a flash of the default logo before settings load). */
export const LOGO_STORAGE_KEY = "clipper-logo";

const MIGRATE = Object.entries(LEGACY_STORAGE_KEYS)
  .map(([key, legacy]) => `m("${key}","${legacy}");`)
  .join("");

export const PREFERENCES_SCRIPT = `(function(){try{var d=document.documentElement,c=d.classList;function m(k,o){var v=localStorage.getItem(o);if(v!==null){if(localStorage.getItem(k)===null)localStorage.setItem(k,v);localStorage.removeItem(o)}}${MIGRATE}var t=localStorage.getItem("${THEME_STORAGE_KEY}");if(t==="light"){c.remove("dark");c.add("light")}else{c.remove("light");c.add("dark")}var s=localStorage.getItem("${SIDEBAR_STORAGE_KEY}");d.setAttribute("data-sidebar",s==="collapsed"?"collapsed":"expanded");var l=localStorage.getItem("${LOGO_STORAGE_KEY}");if(l&&/^[a-d]$/.test(l))d.setAttribute("data-logo",l)}catch(e){}})()`;
