"use client";

import { useEffect, type RefObject } from "react";

export const NEW_PROJECT_HREF = "/#new";
export const NEW_PROJECT_HASH = "#new";
/** Focus the source input when Projects links to /#new. */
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
    window.addEventListener("hashchange", onHash);
    return () => {
      window.removeEventListener("hashchange", onHash);
    };
  }, [ref]);
}
