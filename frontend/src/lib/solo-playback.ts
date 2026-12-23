/**
 * Only one player at a time: when a media element marked with `data-solo-playback` starts playing, every other
 * marked element is paused and listeners (the clip editor's player) are told to stop. The editor's own decks
 * and followers are not marked: they play together on purpose.
 */
import { useEffect } from "react";

export const SOLO_ATTR = "data-solo-playback";
const SOLO_EVENT = "clipper:solo-play";

let installed = false;

/** Pause every marked element except `keep`. */
export function pauseSoloPlayers(keep?: Element | null): void {
  if (typeof document === "undefined") return;
  document.querySelectorAll<HTMLMediaElement>(`video[${SOLO_ATTR}], audio[${SOLO_ATTR}]`).forEach((m) => {
    if (m !== keep && !m.paused) m.pause();
  });
}

function install(): void {
  if (installed || typeof document === "undefined") return;
  installed = true;
  // `play` does not bubble: listen in the capture phase
  document.addEventListener(
    "play",
    (e) => {
      const target = e.target;
      if (!(target instanceof HTMLMediaElement) || !target.hasAttribute(SOLO_ATTR)) return;
      pauseSoloPlayers(target);
      window.dispatchEvent(new CustomEvent(SOLO_EVENT));
    },
    true,
  );
}

/** Mount once in any component that renders marked players. */
export function useSoloPlayback(): void {
  useEffect(install, []);
}

/** Run `onOtherPlay` whenever a marked player starts (e.g. pause the clip editor). */
export function useOnSoloPlay(onOtherPlay: () => void): void {
  useEffect(() => {
    install();
    window.addEventListener(SOLO_EVENT, onOtherPlay);
    return () => window.removeEventListener(SOLO_EVENT, onOtherPlay);
  }, [onOtherPlay]);
}
