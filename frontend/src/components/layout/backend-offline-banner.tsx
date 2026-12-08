"use client";

import { Loader2, RotateCw, ServerOff } from "lucide-react";
import { useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { API_BASE_URL } from "@/lib/api/client";
import { useWsStatus } from "@/lib/ws";

/** Delay before announcing the outage, so a quick reconnect (backend reload) doesn't flash the banner. */
const SHOW_AFTER_MS = 1500;

/**
 * Global "backend not reachable" banner, driven by the WebSocket connection state. Data already on screen stays
 * visible (cached); the banner disappears as soon as the socket reconnects, which also refreshes every query.
 */
export function BackendOfflineBanner() {
  const { status, nextRetryAt, reconnect } = useWsStatus();
  const offline = status === "reconnecting";
  const [visible, setVisible] = useState(false);
  const [now, setNow] = useState(() => Date.now());

  useEffect(() => {
    if (!offline) return;
    const t = setTimeout(() => setVisible(true), SHOW_AFTER_MS);
    return () => {
      clearTimeout(t);
      setVisible(false); // back online (or unmounting): hide and re-arm the delay for the next outage
    };
  }, [offline]);

  useEffect(() => {
    if (!visible) return;
    const t = setInterval(() => setNow(Date.now()), 500);
    return () => clearInterval(t);
  }, [visible]);

  if (!offline || !visible) return null;
  const seconds = nextRetryAt ? Math.max(0, Math.ceil((nextRetryAt - now) / 1000)) : 0;

  return (
    <div
      className="sticky top-14 z-20 flex animate-fade-in items-center gap-3 border-b border-destructive/25 bg-[color-mix(in_oklab,var(--background)_88%,var(--destructive))] px-4 py-2 text-sm backdrop-blur-md md:top-0 md:px-8"
    >
      <ServerOff className="size-4 shrink-0 text-destructive" aria-hidden />
      <p className="min-w-0 flex-1">
        {/* only the static message is a live region: the countdown below changes every second and must not be
            re-announced by screen readers */}
        <span role="alert">
          <span className="font-medium text-foreground">Backend not reachable.</span>{" "}
          <span className="sr-only text-muted-foreground sm:not-sr-only">
            Can&apos;t reach the local backend at {API_BASE_URL}.{" "}
          </span>
        </span>
        <span className="text-muted-foreground" aria-hidden>
          {seconds > 0 ? `Retrying in ${seconds} s…` : "Reconnecting…"}
        </span>
      </p>
      <Button size="xs" variant="outline" onClick={reconnect} className="shrink-0">
        {seconds > 0 ? <RotateCw aria-hidden /> : <Loader2 className="animate-spin" aria-hidden />}
        Retry now
      </Button>
    </div>
  );
}
