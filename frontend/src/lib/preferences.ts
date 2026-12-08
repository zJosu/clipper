"use client";

/**
 * UI preferences persisted in localStorage and mirrored on <html> (theme class, sidebar attribute).
 * `PREFERENCES_SCRIPT` (preferences-script.ts) runs inline in <head> before first paint, so there is no flash;
 * React reads the live DOM state through useSyncExternalStore (server snapshot = defaults).
 */
import { useCallback, useSyncExternalStore } from "react";

import { SIDEBAR_STORAGE_KEY, THEME_STORAGE_KEY } from "./preferences-script";

export type Theme = "dark" | "light";

function subscribeHtmlAttributes(callback: () => void): () => void {
  const observer = new MutationObserver(callback);
  observer.observe(document.documentElement, { attributes: true, attributeFilter: ["class", "data-sidebar"] });
  const onStorage = (e: StorageEvent) => {
    if (e.key === THEME_STORAGE_KEY && (e.newValue === "light" || e.newValue === "dark")) applyTheme(e.newValue);
    if (e.key === SIDEBAR_STORAGE_KEY) applySidebar(e.newValue === "collapsed");
  };
  window.addEventListener("storage", onStorage);
  return () => {
    observer.disconnect();
    window.removeEventListener("storage", onStorage);
  };
}

function applyTheme(theme: Theme): void {
  const c = document.documentElement.classList;
  c.remove(theme === "dark" ? "light" : "dark");
  c.add(theme);
}

function applySidebar(collapsed: boolean): void {
  document.documentElement.setAttribute("data-sidebar", collapsed ? "collapsed" : "expanded");
}

function persist(key: string, value: string): void {
  try {
    localStorage.setItem(key, value);
  } catch {
    /* storage unavailable (private mode): preference lasts for this page only */
  }
}

// ----------------------------------------------------------------------------- theme
const getTheme = (): Theme => (document.documentElement.classList.contains("light") ? "light" : "dark");
const getServerTheme = (): Theme => "dark";

export function useTheme(): { theme: Theme; setTheme: (t: Theme) => void; toggleTheme: () => void } {
  const theme = useSyncExternalStore(subscribeHtmlAttributes, getTheme, getServerTheme);
  const setTheme = useCallback((t: Theme) => {
    applyTheme(t);
    persist(THEME_STORAGE_KEY, t);
  }, []);
  const toggleTheme = useCallback(() => setTheme(getTheme() === "dark" ? "light" : "dark"), [setTheme]);
  return { theme, setTheme, toggleTheme };
}

// ----------------------------------------------------------------------------- sidebar
const getSidebarCollapsed = (): boolean => document.documentElement.getAttribute("data-sidebar") === "collapsed";
const getServerSidebarCollapsed = (): boolean => false;

export function useSidebarCollapsed(): {
  collapsed: boolean;
  setCollapsed: (v: boolean) => void;
  toggleCollapsed: () => void;
} {
  const collapsed = useSyncExternalStore(subscribeHtmlAttributes, getSidebarCollapsed, getServerSidebarCollapsed);
  const setCollapsed = useCallback((v: boolean) => {
    applySidebar(v);
    persist(SIDEBAR_STORAGE_KEY, v ? "collapsed" : "expanded");
  }, []);
  const toggleCollapsed = useCallback(() => setCollapsed(!getSidebarCollapsed()), [setCollapsed]);
  return { collapsed, setCollapsed, toggleCollapsed };
}
