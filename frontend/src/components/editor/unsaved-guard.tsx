"use client";

import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";

import type { ClipDraftStore } from "./draft-store";

/**
 * Protects unsaved edits:
 * - reload / tab close → native "leave site?" prompt while changes are pending or saving;
 * - in-app links (sidebar, back link…) → saves first, then navigates; if saving fails a dialog offers to retry or
 *   leave without saving;
 * - unmount (e.g. browser back) → pending edits are flushed in the background.
 */
export function UnsavedChangesGuard({ store }: { store: ClipDraftStore }) {
  const router = useRouter();
  const [blockedHref, setBlockedHref] = useState<string | null>(null);
  const [retrying, setRetrying] = useState(false);

  useEffect(() => {
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      if (!store.isDirty) return;
      e.preventDefault();
      // legacy browsers need a return value to show the prompt
      e.returnValue = "";
    };
    const onClick = (e: MouseEvent) => {
      if (!store.isDirty || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) {
        return;
      }
      const a = e.target instanceof Element ? e.target.closest("a[href]") : null;
      if (!(a instanceof HTMLAnchorElement)) return;
      if ((a.target && a.target !== "_self") || a.hasAttribute("download")) return;
      const url = new URL(a.href, window.location.href);
      if (url.origin !== window.location.origin) return;
      if (url.pathname === window.location.pathname && url.search === window.location.search) return;
      e.preventDefault();
      e.stopPropagation();
      const href = `${url.pathname}${url.search}${url.hash}`;
      void store.flush().then((ok) => {
        if (ok) router.push(href);
        else setBlockedHref(href);
      });
    };
    window.addEventListener("beforeunload", onBeforeUnload);
    document.addEventListener("click", onClick, true);
    return () => {
      window.removeEventListener("beforeunload", onBeforeUnload);
      document.removeEventListener("click", onClick, true);
      store.flushOnLeave();
    };
  }, [store, router]);

  const error = store.getState().error;
  return (
    <AlertDialog open={blockedHref !== null} onOpenChange={(open) => !open && setBlockedHref(null)}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>Unsaved changes</AlertDialogTitle>
          <AlertDialogDescription>
            Your latest edits couldn&apos;t be saved{error ? `: ${error.message}` : "."} Leaving now discards them.
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel>Stay</AlertDialogCancel>
          <Button
            variant="outline"
            disabled={retrying}
            onClick={async () => {
              setRetrying(true);
              const ok = await store.flush();
              setRetrying(false);
              if (ok && blockedHref) {
                const href = blockedHref;
                setBlockedHref(null);
                router.push(href);
              }
            }}
          >
            {retrying ? "Saving…" : "Retry save"}
          </Button>
          <AlertDialogAction
            variant="destructive"
            onClick={() => {
              const href = blockedHref;
              setBlockedHref(null);
              store.discard();
              if (href) router.push(href);
            }}
          >
            Leave without saving
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
