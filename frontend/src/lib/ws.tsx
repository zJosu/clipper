"use client";

/**
 * Real-time connection to `WS /api/ws`.
 *
 * - Reconnects with exponential backoff (0.5 s → 15 s, ±20 % jitter); reconnects immediately when the
 *   browser comes back online or the tab becomes visible while disconnected.
 * - Applies events to the React Query cache (job/project/clip upserts, deletions, invalidations).
 * - After a reconnect, invalidates every active query (events may have been missed while offline).
 * - Exposes the connection status (`useWsStatus`) and an event subscription hook (`useWsEvent`).
 */
import { useQueryClient, type QueryClient } from "@tanstack/react-query";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";

import {
  applyJobUpdate,
  invalidateProjectClips,
  removeClip,
  removeProject,
  upsertClip,
  upsertProjectSummary,
} from "@/lib/api/cache";
import { wsUrl } from "@/lib/api/client";
import { queryKeys } from "@/lib/api/keys";
import type { WsEvent, WsEventOf, WsEventType } from "@/lib/api/types";

export type WsStatus = "connecting" | "open" | "reconnecting";

export interface WsState {
  status: WsStatus;
  /** consecutive failed attempts since the last successful connection */
  attempt: number;
  /** epoch ms of the next scheduled reconnect attempt (null when open/connecting) */
  nextRetryAt: number | null;
  /** epoch ms of the last successful connection */
  connectedAt: number | null;
}

type Listener = (event: WsEvent) => void;

interface WsContextValue extends WsState {
  /** Force an immediate reconnect attempt (e.g. from a "Retry" button). */
  reconnect: () => void;
  subscribe: (listener: Listener) => () => void;
}

const WsContext = createContext<WsContextValue | null>(null);

const BASE_DELAY_MS = 500;
const MAX_DELAY_MS = 15_000;

function backoffDelay(attempt: number): number {
  const raw = Math.min(MAX_DELAY_MS, BASE_DELAY_MS * 2 ** attempt);
  return Math.round(raw * (0.8 + Math.random() * 0.4));
}

const WS_EVENT_TYPES: ReadonlySet<string> = new Set<WsEventType>([
  "job.updated",
  "project.updated",
  "project.deleted",
  "clip.updated",
  "clip.deleted",
  "clips.changed",
  "upload.progress",
  "ping",
]);

function parseEvent(raw: unknown): WsEvent | null {
  if (typeof raw !== "string") return null;
  try {
    const msg = JSON.parse(raw) as unknown;
    if (
      typeof msg === "object" &&
      msg !== null &&
      "type" in msg &&
      typeof (msg as { type: unknown }).type === "string" &&
      WS_EVENT_TYPES.has((msg as { type: string }).type) &&
      "data" in msg &&
      typeof (msg as { data: unknown }).data === "object" &&
      (msg as { data: unknown }).data !== null
    ) {
      return msg as WsEvent;
    }
  } catch {
    /* ignore malformed frames */
  }
  return null;
}

/** Apply one event to the React Query cache. Exported for tests and for manual replays. */
export function applyWsEvent(qc: QueryClient, event: WsEvent): void {
  switch (event.type) {
    case "job.updated":
      applyJobUpdate(qc, event.data);
      break;
    case "project.updated": {
      const found = upsertProjectSummary(qc, event.data);
      if (!found) void qc.invalidateQueries({ queryKey: queryKeys.projectsAll() }, { cancelRefetch: false });
      void qc.invalidateQueries({ queryKey: queryKeys.project(event.data.id) }, { cancelRefetch: false });
      break;
    }
    case "project.deleted":
      removeProject(qc, event.data.id);
      break;
    case "clip.updated": {
      const found = upsertClip(qc, event.data);
      if (!found) invalidateProjectClips(qc, event.data.project_id);
      break;
    }
    case "clip.deleted":
      removeClip(qc, event.data.id);
      if (event.data.project_id) invalidateProjectClips(qc, event.data.project_id);
      break;
    case "clips.changed":
      invalidateProjectClips(qc, event.data.project_id);
      break;
    case "upload.progress":
      // Consumed through useWsEvent by upload UIs; nothing cached.
      break;
    case "ping":
      // Server keep-alive: proves the socket is alive, nothing to cache.
      break;
  }
}

export function WebSocketProvider({ children }: { children: ReactNode }) {
  const qc = useQueryClient();
  const [state, setState] = useState<WsState>({
    status: "connecting",
    attempt: 0,
    nextRetryAt: null,
    connectedAt: null,
  });
  const listeners = useRef(new Set<Listener>());
  const reconnectRef = useRef<() => void>(() => {});

  useEffect(() => {
    let disposed = false;
    let socket: WebSocket | null = null;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let attempt = 0;
    let hasConnectedBefore = false;
    // a failed attempt means the backend was unreachable: queries may have errored meanwhile
    let failedSinceOpen = false;

    const clearTimer = () => {
      if (timer !== null) {
        clearTimeout(timer);
        timer = null;
      }
    };

    const scheduleReconnect = () => {
      if (disposed) return;
      clearTimer();
      const delay = backoffDelay(attempt);
      attempt += 1;
      failedSinceOpen = true;
      setState((s) => ({ ...s, status: "reconnecting", attempt, nextRetryAt: Date.now() + delay }));
      timer = setTimeout(connect, delay);
    };

    function connect() {
      if (disposed) return;
      clearTimer();
      setState((s) => ({ ...s, status: s.status === "open" ? "reconnecting" : s.status, nextRetryAt: null }));
      let ws: WebSocket;
      try {
        ws = new WebSocket(wsUrl());
      } catch {
        scheduleReconnect();
        return;
      }
      socket = ws;

      ws.onopen = () => {
        if (disposed || socket !== ws) return;
        attempt = 0;
        setState({ status: "open", attempt: 0, nextRetryAt: null, connectedAt: Date.now() });
        if (hasConnectedBefore || failedSinceOpen) {
          // Events may have been missed (or requests failed) while disconnected: refresh whatever is on screen,
          // including queries that errored because the backend was down when the page loaded.
          void qc.invalidateQueries();
        }
        hasConnectedBefore = true;
        failedSinceOpen = false;
      };

      ws.onmessage = (msg: MessageEvent) => {
        const event = parseEvent(msg.data);
        if (!event) return;
        applyWsEvent(qc, event);
        for (const listener of listeners.current) {
          try {
            listener(event);
          } catch (err) {
            console.error("[ws] listener failed", err);
          }
        }
      };

      ws.onclose = () => {
        if (socket !== ws) return;
        socket = null;
        scheduleReconnect();
      };

      ws.onerror = () => {
        // onclose follows; closing explicitly makes sure it does in every browser.
        try {
          ws.close();
        } catch {
          /* already closed */
        }
      };
    }

    const reconnectNow = () => {
      if (disposed) return;
      if (socket && (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING)) return;
      attempt = 0;
      connect();
    };
    reconnectRef.current = reconnectNow;

    const onOnline = () => reconnectNow();
    const onVisible = () => {
      if (document.visibilityState === "visible") reconnectNow();
    };
    window.addEventListener("online", onOnline);
    document.addEventListener("visibilitychange", onVisible);

    connect();

    return () => {
      disposed = true;
      clearTimer();
      window.removeEventListener("online", onOnline);
      document.removeEventListener("visibilitychange", onVisible);
      reconnectRef.current = () => {};
      if (socket) {
        const s = socket;
        socket = null;
        s.onopen = null;
        s.onmessage = null;
        s.onclose = null;
        s.onerror = null;
        if (s.readyState === WebSocket.OPEN || s.readyState === WebSocket.CONNECTING) s.close();
      }
    };
  }, [qc]);

  const reconnect = useCallback(() => reconnectRef.current(), []);
  const subscribe = useCallback((listener: Listener) => {
    listeners.current.add(listener);
    return () => {
      listeners.current.delete(listener);
    };
  }, []);

  const value = useMemo<WsContextValue>(() => ({ ...state, reconnect, subscribe }), [state, reconnect, subscribe]);

  return <WsContext.Provider value={value}>{children}</WsContext.Provider>;
}

function useWsContext(): WsContextValue {
  const ctx = useContext(WsContext);
  if (!ctx) throw new Error("useWs* hooks must be used inside <WebSocketProvider>");
  return ctx;
}

/** Connection status + `reconnect()`. */
export function useWsStatus(): WsState & { reconnect: () => void; isOpen: boolean } {
  const { status, attempt, nextRetryAt, connectedAt, reconnect } = useWsContext();
  return { status, attempt, nextRetryAt, connectedAt, reconnect, isOpen: status === "open" };
}

/** Non-throwing variant for hooks that may run outside the provider (returns false then). */
export function useWsIsOpen(): boolean {
  return useContext(WsContext)?.status === "open";
}

/**
 * Subscribe to WebSocket events of one type. The handler may change between renders
 * without re-subscribing.
 */
export function useWsEvent<T extends WsEventType>(type: T, handler: (event: WsEventOf<T>) => void): void {
  const { subscribe } = useWsContext();
  const handlerRef = useRef(handler);
  useEffect(() => {
    handlerRef.current = handler;
  });
  useEffect(
    () =>
      subscribe((event) => {
        if (event.type === type) handlerRef.current(event as WsEventOf<T>);
      }),
    [subscribe, type],
  );
}
