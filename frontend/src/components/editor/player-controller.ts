"use client";

/**
 * Playback engine of the editor. One master <video> (the source, with audio) drives the clock; follower videos
 * (live vertical preview, rendered preview) are kept in sync. Time is exposed through a tiny external store so
 * only the components that need the playhead re-render (useSyncExternalStore with primitive selectors).
 */
import { useSyncExternalStore } from "react";

export interface Follower {
  el: HTMLVideoElement;
  /** follower time = master time − offset() */
  offset: () => number;
  /** playable follower range [lo, hi] (follower time); outside it the follower pauses on the nearest edge */
  bounds?: () => [number, number];
  /**
   * The follower carries the audio to hear (e.g. the rendered preview, whose audio has the volume boost and
   * removed silences applied): while attached, the master is silenced and this follower plays unmuted.
   */
  audio?: boolean;
}

type Listener = () => void;

const SHUTTLE_RATES = [1, 2, 4, 8] as const;

export class PlayerController {
  private master: HTMLVideoElement | null = null;
  private readonly listeners = new Set<Listener>();
  private readonly frameListeners = new Set<(time: number) => void>();
  private readonly followers = new Set<Follower>();
  private raf = 0;
  private lastTick = 0;
  private detachMaster: (() => void) | null = null;
  /** time where the current playback started (range stop logic) */
  private playFrom: number | null = null;

  time = 0;
  playing = false;
  /** >0 while the J shuttle plays backwards (x speed) */
  reverse = 0;
  rate = 1;
  duration = 0;
  fps = 30;
  loop = true;
  ready = false;
  /** user mute state (M key / mute button); applies to whichever element is the audio source */
  muted = false;
  private audioFollower: Follower | null = null;
  range: { start: number; end: number } = { start: 0, end: 0 };
  /** monotonically increasing version for the external store */
  version = 0;

  // ------------------------------------------------------------------ store
  subscribe = (fn: Listener): (() => void) => {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  };

  /** Called on every animation frame / seek with the current time (imperative DOM updates). */
  onFrame(fn: (time: number) => void): () => void {
    this.frameListeners.add(fn);
    fn(this.time);
    return () => this.frameListeners.delete(fn);
  }

  private emit(): void {
    this.version++;
    for (const fn of this.frameListeners) fn(this.time);
    for (const fn of this.listeners) fn();
  }

  // ------------------------------------------------------------------ master
  attachMaster(el: HTMLVideoElement | null): void {
    this.detachMaster?.();
    this.detachMaster = null;
    this.master = el;
    if (!el) return;
    this.applyAudio();
    const sync = () => {
      this.time = el.currentTime;
      this.duration = Number.isFinite(el.duration) ? el.duration : this.duration;
      this.ready = el.readyState >= 1;
      if (!this.audioFollower) this.muted = el.muted;
      this.syncFollowers();
      this.emit();
    };
    const onPlay = () => {
      this.playing = true;
      this.playFrom = el.currentTime;
      this.startLoop();
      this.emit();
    };
    const onPause = () => {
      this.playing = false;
      this.playFrom = null;
      this.syncFollowers();
      this.emit();
    };
    const events: Array<[string, () => void]> = [
      ["loadedmetadata", sync],
      ["durationchange", sync],
      ["seeked", sync],
      ["seeking", sync],
      ["timeupdate", sync],
      ["play", onPlay],
      ["pause", onPause],
      ["ended", onPause],
      ["ratechange", sync],
      ["volumechange", sync],
    ];
    for (const [ev, fn] of events) el.addEventListener(ev, fn);
    this.detachMaster = () => {
      for (const [ev, fn] of events) el.removeEventListener(ev, fn);
    };
    sync();
  }

  getMaster(): HTMLVideoElement | null {
    return this.master;
  }

  addFollower(f: Follower): () => void {
    f.el.muted = true;
    this.followers.add(f);
    if (f.audio) {
      this.audioFollower = f;
      this.applyAudio();
    }
    const onReady = () => this.syncFollower(f);
    f.el.addEventListener("loadedmetadata", onReady);
    f.el.addEventListener("loadeddata", onReady);
    this.syncFollower(f);
    return () => {
      f.el.removeEventListener("loadedmetadata", onReady);
      f.el.removeEventListener("loadeddata", onReady);
      this.followers.delete(f);
      if (this.audioFollower === f) {
        this.audioFollower = null;
        f.el.muted = true;
        this.applyAudio();
      }
    };
  }

  // ------------------------------------------------------------------ transport
  play(): void {
    const el = this.master;
    if (!el) return;
    this.stopReverse();
    // starting at (or past) the out point while looping → restart from the in point
    if (this.loop && this.range.end > this.range.start && (el.currentTime >= this.range.end - 0.02 || el.currentTime < this.range.start - 0.02)) {
      el.currentTime = this.range.start;
    }
    el.playbackRate = this.rate;
    void el.play().catch(() => {
      /* autoplay policies / aborted by a pause: state stays paused */
    });
  }

  pause(): void {
    this.stopReverse();
    this.rate = 1;
    if (this.master) {
      this.master.playbackRate = 1;
      this.master.pause();
    }
  }

  toggle(): void {
    if (this.playing || this.reverse) this.pause();
    else this.play();
  }

  seek(t: number): void {
    const el = this.master;
    const max = this.duration || el?.duration || 0;
    const v = Math.min(Math.max(0, t), Number.isFinite(max) && max > 0 ? max : t);
    this.time = v;
    if (el) el.currentTime = v;
    this.syncFollowers();
    this.emit();
  }

  /** Step whole frames (pauses playback). */
  step(frames: number): void {
    this.pause();
    const fps = this.fps > 0 ? this.fps : 30;
    // land on the middle of the target frame so decoders show exactly that frame
    const frame = Math.floor(this.time * fps + 1e-6) + frames;
    this.seek((Math.max(0, frame) + 0.5) / fps);
  }

  /** L: play forward; pressing again speeds up (1×, 2×, 4×, 8×). */
  shuttleForward(): void {
    if (this.reverse) this.stopReverse();
    if (this.playing) {
      const idx = SHUTTLE_RATES.indexOf(this.rate as (typeof SHUTTLE_RATES)[number]);
      this.rate = SHUTTLE_RATES[Math.min(SHUTTLE_RATES.length - 1, idx + 1)];
      if (this.master) this.master.playbackRate = this.rate;
      this.emit();
      return;
    }
    this.rate = 1;
    this.play();
  }

  /** J: play backwards (emulated with seeks — browsers do not decode in reverse); again → faster. */
  shuttleReverse(): void {
    if (this.playing) this.master?.pause();
    const idx = SHUTTLE_RATES.indexOf(this.reverse as (typeof SHUTTLE_RATES)[number]);
    this.reverse = this.reverse ? SHUTTLE_RATES[Math.min(SHUTTLE_RATES.length - 1, idx + 1)] : 1;
    this.startLoop();
    this.emit();
  }

  private stopReverse(): void {
    if (this.reverse) {
      this.reverse = 0;
      this.emit();
    }
  }

  setFps(fps: number): void {
    this.fps = fps > 0 && Number.isFinite(fps) ? fps : 30;
  }

  toggleMute(): void {
    this.muted = !this.muted;
    this.applyAudio();
    this.emit();
  }

  /** Route the audio: the audio follower when one is attached (master silenced), the master otherwise. */
  private applyAudio(): void {
    const audio = this.audioFollower;
    if (audio) {
      audio.el.muted = this.muted;
      audio.el.volume = 1;
      if (this.master) this.master.muted = true;
    } else if (this.master) {
      this.master.muted = this.muted;
    }
  }

  setLoop(loop: boolean): void {
    this.loop = loop;
    this.emit();
  }

  setRange(start: number, end: number): void {
    this.range = { start, end };
  }

  // ------------------------------------------------------------------ frame loop
  private startLoop(): void {
    if (this.raf) return;
    this.lastTick = performance.now();
    const tick = (now: number) => {
      this.raf = 0;
      const el = this.master;
      if (!el) return;
      const dt = (now - this.lastTick) / 1000;
      this.lastTick = now;
      if (this.reverse) {
        const lo = this.loop && this.range.end > this.range.start ? this.range.start : 0;
        const next = el.currentTime - dt * this.reverse;
        if (next <= lo) {
          el.currentTime = lo;
          this.reverse = 0;
        } else if (!el.seeking) {
          el.currentTime = next;
        }
        this.time = el.currentTime;
      } else {
        this.time = el.currentTime;
        const { start, end } = this.range;
        if (this.playing && end > start && this.playFrom !== null && this.playFrom < end - 0.02 && this.time >= end) {
          if (this.loop) {
            el.currentTime = start;
            this.time = start;
            this.playFrom = start;
          } else {
            el.pause();
            el.currentTime = end;
            this.time = end;
          }
        }
      }
      this.syncFollowers();
      this.emit();
      if (this.playing || this.reverse) this.raf = requestAnimationFrame(tick);
    };
    this.raf = requestAnimationFrame(tick);
  }

  private syncFollowers(): void {
    for (const f of this.followers) this.syncFollower(f);
  }

  private syncFollower(f: Follower): void {
    const el = f.el;
    if (el.readyState < 1) return;
    const target = this.time - f.offset();
    const [lo, hi] = f.bounds?.() ?? [0, Number.POSITIVE_INFINITY];
    const max = Number.isFinite(el.duration) ? Math.min(hi, el.duration) : hi;
    const clamped = Math.min(Math.max(target, lo), max);
    const inside = target >= lo && target <= max;
    if (this.playing && inside) {
      if (el.paused) void el.play().catch(() => undefined);
      const drift = el.currentTime - clamped;
      if (Math.abs(drift) > 0.3) {
        if (!el.seeking) el.currentTime = clamped;
      } else {
        const r = this.rate * Math.min(1.1, Math.max(0.9, 1 - drift * 0.8));
        if (Math.abs(el.playbackRate - r) > 0.004) el.playbackRate = r;
      }
    } else {
      if (!el.paused) el.pause();
      if (el.playbackRate !== 1) el.playbackRate = 1;
      if (Math.abs(el.currentTime - clamped) > 0.015 && !el.seeking) el.currentTime = clamped;
    }
  }

  /**
   * Stop the frame loop. Subscriptions are removed by their own unsubscribe functions and the master by
   * `attachMaster(null)` (ref cleanup), so a StrictMode effect replay keeps working.
   */
  dispose(): void {
    if (this.raf) cancelAnimationFrame(this.raf);
    this.raf = 0;
    this.reverse = 0;
  }
}

/** Re-render when `selector(time)` changes (return primitives). */
export function usePlayerSelector<T>(controller: PlayerController, selector: (c: PlayerController) => T): T {
  return useSyncExternalStore(
    controller.subscribe,
    () => selector(controller),
    () => selector(controller),
  );
}

export function usePlaying(controller: PlayerController): boolean {
  return usePlayerSelector(controller, (c) => c.playing || c.reverse > 0);
}
