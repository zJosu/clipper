"use client";

/**
 * "New project" entry point shared by the sidebar and the dashboard.
 * The sidebar links to `/#new`; when already on `/` it dispatches NEW_PROJECT_EVENT instead.
 * The dashboard calls `useNewProjectFocus(ref)` on its URL input to focus it in both cases.
 */
import { useEffect, type RefObject } from "react";

export const NEW_PROJECT_HREF = "/#new";
export const NEW_PROJECT_HASH = "#new";
export const NEW_PROJECT_EVENT = "clipstudio:new-project";

export function requestNewProjectFocus(): void {
  window.dispatchEvent(new Event(NEW_PROJECT_EVENT));
}

/** Focus (and scroll to) the given element when `#new` is in the URL or the sidebar requests it. */
export function useNewProjectFocus(ref: RefObject<HTMLElement | null>): void {
  useEffect(() => {
    const focus = () => {
      const el = ref.current;
      if (!el) return;
      el.scrollIntoView({ block: "center", behavior: "smooth" });
      el.focus({ preventScroll: true });
    };
    const onHash = () => {
      if (window.location.hash === NEW_PROJECT_HASH) focus();
    };
    onHash();
    window.addEventListener(NEW_PROJECT_EVENT, focus);
    window.addEventListener("hashchange", onHash);
    return () => {
      window.removeEventListener(NEW_PROJECT_EVENT, focus);
      window.removeEventListener("hashchange", onHash);
    };
  }, [ref]);
}
