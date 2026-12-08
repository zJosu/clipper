/**
 * Server-safe constants for UI preferences (no "use client": imported by the root layout).
 * The inline script applies the persisted theme class and sidebar state to <html> before first paint.
 */
export const THEME_STORAGE_KEY = "clipstudio-theme";
export const SIDEBAR_STORAGE_KEY = "clipstudio-sidebar";

export const PREFERENCES_SCRIPT = `(function(){try{var d=document.documentElement,c=d.classList;var t=localStorage.getItem("${THEME_STORAGE_KEY}");if(t==="light"){c.remove("dark");c.add("light")}else{c.remove("light");c.add("dark")}var s=localStorage.getItem("${SIDEBAR_STORAGE_KEY}");d.setAttribute("data-sidebar",s==="collapsed"?"collapsed":"expanded")}catch(e){}})()`;
