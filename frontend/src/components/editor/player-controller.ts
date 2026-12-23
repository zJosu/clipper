"use client";

/**
 * Playback engine of the editor — plays the clip's OUTPUT timeline (segments concatenated, ARCHITECTURE §16.1).
 *
 * - `time` is OUTPUT time (0 … total). `sourceTime()` is the source frame shown (out→src of lib/timeline).
 * - Two "deck" <video> elements on the source (the live preview) alternate: the active deck plays the current
 *   segment while the other one is pre-rolled (paused, already seeked) at the start of the next segment; at the
 *   boundary the decks swap, so cuts play without a seek stall. Contiguous segments keep the same deck.
 * - The active deck carries the audio (unless a follower with `audio` — the rendered preview — is attached).
 * - Followers (source panel, rendered preview) are kept in sync on the output or the source time base.
 * Time is exposed through a tiny external store (useSyncExternalStore with primitive selectors) and per-frame
 * callbacks (`onFrame`) for imperative DOM updates.
 */
import { useSyncExternalStore } from "react";

import { pauseSoloPlayers } from "@/lib/solo-playback";
import { segmentIndexAt, segmentOffsets, totalDuration, type SegmentSpan } from "@/lib/timeline";

export interface Follower {
  el: HTMLVideoElement;
  /** "output" (default): follower time = output time − offset(); "source": follower shows the mapped source time */
  timebase?: "output" | "source";
  offset?: () => number;
  /** playable follower range [lo, hi]; outside it the follower pauses on the nearest edge */
  bounds?: () => [number, number];
  /** looping follower (split-screen filler): the target time wraps around the follower's own duration */
  wrap?: boolean;
  /**
   * The follower carries the audio to hear (the rendered preview, with the real output audio): while attached the
   * decks are silenced and this follower plays unmuted.
   */
  audio?: boolean;
}

type Listener = () => void;

const SHUTTLE_RATES = [1, 2, 4, 8] as const;
/** Two segments closer than this (s, source time) are contiguous: the same deck keeps playing. */
const CONTIGUOUS_S = 0.04;
/** A pre-rolled deck within this distance (s) of the wanted frame can take over without seeking. */
const PREROLL_TOLERANCE_S = 0.06;

export class PlayerController {
  private readonly listeners = new Set<Listener>();
  private readonly frameListeners = new Set<(time: number) => void>();
  private readonly followers = new Set<Follower>();
  private readonly decks: Array<HTMLVideoElement | null> = [null, null];
  private readonly deckCleanup: Array<(() => void) | null> = [null, null];
  private raf = 0;
  private lastTick = 0;
  private audioFollower: Follower | null = null;
  private segments: SegmentSpan[] = [];
  private offsets: number[] = [];
  /** wall-clock fallback when no deck is mounted */
  private clockOnly = false;

  /** output time (s) */
  time = 0;
  /** output duration (s) */
  duration = 0;
  playing = false;
  /** >0 while the J shuttle plays backwards (x speed) */
  reverse = 0;
  rate = 1;
  fps = 30;
  loop = true;
  ready = false;
  /** user mute state (M key / mute button); applies to whichever element is the audio source */
  muted = false;
  /** clip volume (0–1 in the browser; the render applies boosts above 100 %) */
  volume = 1;
  /** extra gain while an audio-dipping transition plays (fade to black) */
  private transitionGain = 1;
  /** index of the visible deck */
  active = 0;
  /** index of the segment being played */
  segmentIndex = 0;
  /** monotonically increasing version for the external store */
  version = 0;

  // ------------------------------------------------------------------ store
  subscribe = (fn: Listener): (() => void) => {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  };

  /** Called on every animation frame / seek with the current output time (imperative DOM updates). */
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

  // ------------------------------------------------------------------ composition
  /** Segments of the output timeline (source time). Keeps the playhead on the same output time (clamped). */
  setSegments(segs: readonly SegmentSpan[]): void {
    const same =
      segs.length === this.segments.length && segs.every((s, i) => s.start === this.segments[i].start && s.end === this.segments[i].end);
    if (same) return;
    this.segments = segs.map((s) => ({ start: s.start, end: s.end }));
    this.offsets = segmentOffsets(this.segments);
    this.duration = totalDuration(this.segments);
    const t = Math.min(this.time, this.duration);
    this.locate(t, true);
    this.emit();
  }

  getSegments(): readonly SegmentSpan[] {
    return this.segments;
  }

  /** Source time of the frame at output time t (default: the playhead). */
  sourceTime(t: number = this.time): number {
    if (this.segments.length === 0) return t;
    const i = t === this.time ? this.segmentIndex : segmentIndexAt(t, this.segments, this.offsets);
    const seg = this.segments[i];
    return seg.start + (Math.min(t, this.duration) - this.offsets[i]);
  }

  // ------------------------------------------------------------------ decks
  /** Register deck 0 or 1 (a muted-by-default <video> on the source). Pass null to detach. */
  attachDeck(index: 0 | 1, el: HTMLVideoElement | null): void {
    this.deckCleanup[index]?.();
    this.deckCleanup[index] = null;
    this.decks[index] = el;
    if (!el) {
      if (this.active === index && this.decks[1 - index]) this.active = 1 - index;
      return;
    }
    el.muted = true;
    const onMeta = () => {
      this.ready = this.decks.some((d) => d && d.readyState >= 1);
      if (index === this.active) this.seekDeck(el, this.sourceTime());
      else this.preroll();
      this.emit();
    };
    const onWaiting = () => this.emit();
    el.addEventListener("loadedmetadata", onMeta);
    el.addEventListener("waiting", onWaiting);
    el.addEventListener("playing", onWaiting);
    this.deckCleanup[index] = () => {
      el.removeEventListener("loadedmetadata", onMeta);
      el.removeEventListener("waiting", onWaiting);
      el.removeEventListener("playing", onWaiting);
    };
    if (el.readyState >= 1) onMeta();
    this.applyAudio();
  }

  getDeck(index: 0 | 1): HTMLVideoElement | null {
    return this.decks[index];
  }

  getActiveDeck(): HTMLVideoElement | null {
    return this.decks[this.active] ?? this.decks[1 - this.active] ?? null;
  }

  /** Back-compat: the element whose frame is on screen. */
  getMaster(): HTMLVideoElement | null {
    return this.getActiveDeck();
  }

  private seekDeck(el: HTMLVideoElement, src: number): void {
    if (el.readyState < 1) return;
    if (Math.abs(el.currentTime - src) > 0.001) el.currentTime = src;
  }

  /** Cue the inactive deck at the start of the next non-contiguous segment. */
  private preroll(): void {
    const other = this.decks[1 - this.active];
    if (!other || other.readyState < 1) return;
    const next = this.segments[this.segmentIndex + 1] ?? (this.loop ? this.segments[0] : undefined);
    if (!next) return;
    if (!other.paused) other.pause();
    if (!other.seeking && Math.abs(other.currentTime - next.start) > 0.01) other.currentTime = next.start;
  }

  // ------------------------------------------------------------------ followers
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
    if (this.duration <= 0) return;
    pauseSoloPlayers(); // one player at a time (clip cards, source video, fragment picker)
    this.stopReverse();
    if (this.time >= this.duration - 0.02) this.locate(0, true);
    this.playing = true;
    const deck = this.getActiveDeck();
    this.clockOnly = !deck;
    if (deck) {
      deck.playbackRate = this.rate;
      this.applyAudio();
      void deck.play().catch(() => {
        /* autoplay policy / interrupted by a pause: the loop keeps the clock consistent */
      });
    }
    this.preroll();
    this.startLoop();
    this.emit();
  }

  pause(): void {
    this.stopReverse();
    this.rate = 1;
    const wasPlaying = this.playing;
    this.playing = false;
    for (const d of this.decks) {
      if (d) {
        d.playbackRate = 1;
        if (!d.paused) d.pause();
      }
    }
    if (wasPlaying) {
      // settle the clock on the deck's real frame
      const deck = this.getActiveDeck();
      if (deck && this.segments.length) this.time = this.outFromDeck(deck.currentTime);
      this.syncFollowers();
      this.emit();
    }
  }

  toggle(): void {
    if (this.playing || this.reverse) this.pause();
    else this.play();
  }

  /** Jump to output time t. */
  seek(t: number): void {
    this.locate(t, false);
    this.syncFollowers();
    this.emit();
  }

  /** Step whole frames of the output (pauses playback). */
  step(frames: number): void {
    this.pause();
    const fps = this.fps > 0 ? this.fps : 30;
    // land on the middle of the target frame so decoders show exactly that frame
    const frame = Math.floor(this.time * fps + 1e-6) + frames;
    this.seek(Math.min(this.duration, (Math.max(0, frame) + 0.5) / fps));
  }

  /** L: play forward; pressing again speeds up (1×, 2×, 4×, 8×). */
  shuttleForward(): void {
    if (this.reverse) this.stopReverse();
    if (this.playing) {
      const idx = SHUTTLE_RATES.indexOf(this.rate as (typeof SHUTTLE_RATES)[number]);
      this.rate = SHUTTLE_RATES[Math.min(SHUTTLE_RATES.length - 1, idx + 1)];
      const deck = this.getActiveDeck();
      if (deck) deck.playbackRate = this.rate;
      this.emit();
      return;
    }
    this.rate = 1;
    this.play();
  }

  /** J: play backwards (emulated with seeks — browsers do not decode in reverse); again → faster. */
  shuttleReverse(): void {
    if (this.playing) {
      this.playing = false;
      for (const d of this.decks) d?.pause();
    }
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

  setVolume(v: number): void {
    this.volume = Math.min(1, Math.max(0, v));
    this.applyAudio();
  }

  /** Gain multiplier of the current transition (1 = none). */
  setTransitionGain(g: number): void {
    const v = Math.min(1, Math.max(0, g));
    if (Math.abs(v - this.transitionGain) < 0.01) return;
    this.transitionGain = v;
    this.applyAudio();
  }

  toggleMute(): void {
    this.muted = !this.muted;
    this.applyAudio();
    this.emit();
  }

  /** Route the audio: the audio follower when attached (decks silent), the active deck otherwise. */
  private applyAudio(): void {
    const audio = this.audioFollower;
    for (const [i, d] of this.decks.entries()) {
      if (!d) continue;
      const isAudio = !audio && i === this.active;
      d.muted = isAudio ? this.muted : true;
      if (isAudio) d.volume = this.volume * this.transitionGain;
    }
    if (audio) {
      audio.el.muted = this.muted;
      audio.el.volume = 1;
    }
  }

  setLoop(loop: boolean): void {
    this.loop = loop;
    this.preroll();
    this.emit();
  }

  // ------------------------------------------------------------------ internals
  private outFromDeck(src: number): number {
    const i = this.segmentIndex;
    const seg = this.segments[i];
    if (!seg) return this.time;
    const t = this.offsets[i] + (Math.min(Math.max(src, seg.start), seg.end) - seg.start);
    return Math.min(this.duration, Math.max(0, t));
  }

  /** Position the active deck at output time t (paused or not). */
  private locate(t: number, keepDeck: boolean): void {
    const v = Math.min(Math.max(0, t), this.duration);
    this.time = v;
    if (this.segments.length === 0) return;
    this.segmentIndex = segmentIndexAt(v, this.segments, this.offsets);
    const src = this.sourceTime(v);
    let deck = this.decks[this.active];
    if (!keepDeck) {
      // if the other deck is already cued here (pre-rolled), switch to it instead of seeking
      const other = this.decks[1 - this.active];
      if (other && other.readyState >= 2 && Math.abs(other.currentTime - src) < 0.5 / this.fps) {
        this.swapTo(1 - this.active);
        deck = other;
      }
    }
    if (deck) this.seekDeck(deck, src);
    this.preroll();
  }

  private swapTo(index: number): void {
    const prev = this.decks[this.active];
    this.active = index;
    const next = this.decks[index];
    if (next) {
      next.playbackRate = this.rate;
      if (this.playing) void next.play().catch(() => undefined);
    }
    this.applyAudio();
    if (prev && prev !== next && !prev.paused) prev.pause();
  }

  /** Playing: the active deck reached the end of its segment → continue with the next one. */
  private advance(): void {
    const n = this.segments.length;
    const next = this.segmentIndex + 1;
    if (next >= n) {
      if (this.loop) {
        this.segmentIndex = 0;
        this.enterSegment(0);
      } else {
        this.time = this.duration;
        this.pause();
      }
      return;
    }
    this.segmentIndex = next;
    this.enterSegment(next);
  }

  private enterSegment(i: number): void {
    const seg = this.segments[i];
    const cur = this.decks[this.active];
    const other = this.decks[1 - this.active];
    if (cur && Math.abs(cur.currentTime - seg.start) < CONTIGUOUS_S && i > 0) {
      // contiguous cut (e.g. after a split): keep playing on the same deck
    } else if (other && other.readyState >= 2 && Math.abs(other.currentTime - seg.start) < PREROLL_TOLERANCE_S) {
      this.swapTo(1 - this.active);
    } else if (cur) {
      cur.currentTime = seg.start;
    }
    this.time = this.offsets[i];
    this.preroll();
  }

  private startLoop(): void {
    if (this.raf) return;
    this.lastTick = performance.now();
    const tick = (now: number) => {
      this.raf = 0;
      const dt = Math.min(0.25, (now - this.lastTick) / 1000);
      this.lastTick = now;
      if (this.reverse) {
        const next = this.time - dt * this.reverse;
        const deck = this.getActiveDeck();
        if (next <= 0) {
          this.locate(0, true);
          this.reverse = 0;
        } else if (!deck || !deck.seeking) {
          this.locate(next, true);
        }
      } else if (this.playing && this.segments.length) {
        const deck = this.getActiveDeck();
        if (!deck || this.clockOnly) {
          this.time = Math.min(this.duration, this.time + dt * this.rate);
          this.segmentIndex = segmentIndexAt(this.time, this.segments, this.offsets);
          if (this.time >= this.duration) {
            if (this.loop) this.locate(0, true);
            else this.pause();
          }
        } else {
          const seg = this.segments[this.segmentIndex];
          const halfFrame = 0.5 / (this.fps > 0 ? this.fps : 30);
          if (deck.currentTime >= seg.end - halfFrame || deck.ended) {
            this.advance();
          } else {
            this.time = this.outFromDeck(deck.currentTime);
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
    let target = f.timebase === "source" ? this.sourceTime() : this.time - (f.offset?.() ?? 0);
    if (f.wrap && Number.isFinite(el.duration) && el.duration > 1) {
      target = ((target % el.duration) + el.duration) % el.duration;
    }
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
   * Stop the frame loop. Subscriptions are removed by their own unsubscribe functions and the decks by
   * `attachDeck(i, null)` (ref cleanup), so a StrictMode effect replay keeps working.
   */
  dispose(): void {
    if (this.raf) cancelAnimationFrame(this.raf);
    this.raf = 0;
    this.reverse = 0;
  }
}

/** Re-render when `selector(controller)` changes (return primitives). */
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
