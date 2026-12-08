"use client";

import { useEffect, useRef } from "react";

import type { ClipDraftStore } from "./draft-store";
import type { PlayerController } from "./player-controller";
import type { EditorActions } from "./use-editor-actions";

export interface Shortcut {
  keys: string[];
  label: string;
}

export const SHORTCUT_GROUPS: Array<{ title: string; items: Shortcut[] }> = [
  {
    title: "Playback",
    items: [
      { keys: ["Space"], label: "Play / pause" },
      { keys: ["J"], label: "Play backwards (press again: faster)" },
      { keys: ["K"], label: "Pause" },
      { keys: ["L"], label: "Play forwards (press again: faster)" },
      { keys: [","], label: "Previous frame" },
      { keys: ["."], label: "Next frame" },
      { keys: ["←", "→"], label: "Seek 1 s (Shift: 5 s)" },
      { keys: ["Home"], label: "Go to clip start" },
      { keys: ["End"], label: "Go to clip end" },
      { keys: ["M"], label: "Mute / unmute" },
    ],
  },
  {
    title: "Editing",
    items: [
      { keys: ["S"], label: "Split the segment at the playhead" },
      { keys: ["Del"], label: "Delete the selected segment, text, zoom or keyframe" },
      { keys: ["I"], label: "Cut the segment before the playhead" },
      { keys: ["O"], label: "Cut the segment after the playhead" },
      { keys: ["F"], label: "Add a fragment from the source" },
      { keys: ["T"], label: "Add a text at the playhead" },
      { keys: ["Z"], label: "Add a zoom at the playhead" },
      { keys: ["⌘", "Z"], label: "Undo" },
      { keys: ["⇧", "⌘", "Z"], label: "Redo" },
      { keys: ["Esc"], label: "Clear the selection" },
      { keys: ["G"], label: "Toggle safe-zone guides" },
      { keys: ["⌘", "S"], label: "Save now" },
    ],
  },
  {
    title: "Timeline",
    items: [
      { keys: ["Drag"], label: "Move texts / zooms / captions; drag a segment to reorder it" },
      { keys: ["Edges"], label: "Drag a block edge to trim or resize it" },
      { keys: ["Alt"], label: "Hold while dragging to disable snapping" },
      { keys: ["Dbl-click"], label: "Edit a text inline" },
      { keys: ["⌘", "Scroll"], label: "Zoom around the pointer" },
      { keys: ["="], label: "Zoom in" },
      { keys: ["-"], label: "Zoom out" },
      { keys: ["Shift", "Scroll"], label: "Scroll horizontally" },
    ],
  },
  { title: "Help", items: [{ keys: ["?"], label: "Show keyboard shortcuts" }] },
];

/** True when the key event belongs to a text field / slider / menu and must not trigger editor shortcuts. */
export function isTypingTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  if (target.isContentEditable) return true;
  const tag = target.tagName;
  if (tag === "INPUT") {
    const type = (target as HTMLInputElement).type;
    return !["checkbox", "radio", "button", "range", "color"].includes(type);
  }
  if (tag === "TEXTAREA" || tag === "SELECT") return true;
  const role = target.getAttribute("role");
  return role === "slider" || role === "combobox" || role === "menuitem" || role === "option" || role === "listbox";
}

const ACTIVATABLE =
  "button,a[href],summary,input,select,textarea,[role=button],[role=tab],[role=switch],[role=checkbox],[role=radio],[role=menuitem],[role=link],[aria-pressed]";

/** True when Space/Enter on this target must activate it (native button semantics), not the player. */
export function isActivatableTarget(target: EventTarget | null): boolean {
  return target instanceof Element && target.closest(ACTIVATABLE) !== null;
}

interface ShortcutDeps {
  controller: PlayerController;
  store: ClipDraftStore;
  actions: EditorActions;
  selectedKeyframe: number | null;
  hasSelection: boolean;
  toggleSafeZones: () => void;
  openHelp: () => void;
  openFragment: () => void;
  clearSelection: () => void;
}

export function useEditorShortcuts(deps: ShortcutDeps): void {
  const ref = useRef(deps);
  useEffect(() => {
    ref.current = deps;
  });

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const { controller, store, actions, selectedKeyframe, hasSelection, toggleSafeZones, openHelp, openFragment, clearSelection } =
        ref.current;
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "s") {
        e.preventDefault();
        void store.flush();
        return;
      }
      // undo / redo over the whole draft (text fields keep their native undo)
      if ((e.metaKey || e.ctrlKey) && !e.altKey && !isTypingTarget(e.target)) {
        const k = e.key.toLowerCase();
        if (k === "z" || k === "y") {
          if (e.target instanceof HTMLElement && e.target.closest("[role=dialog],[role=alertdialog]")) return;
          e.preventDefault();
          if (k === "y" || e.shiftKey) store.redo();
          else store.undo();
          return;
        }
      }
      if (e.defaultPrevented || e.metaKey || e.ctrlKey || e.altKey || isTypingTarget(e.target)) return;
      if (e.target instanceof HTMLElement) {
        const role = e.target.getAttribute("role");
        // arrow keys move focus inside tab lists / radio groups; Space toggles focused switches and checkboxes
        if (e.key.startsWith("Arrow") && (role === "tab" || role === "radio")) return;
      }
      // Space / Enter activate the focused control (buttons, toggles, links…): keyboard users must be able to
      // press any button with Space, as everywhere else on the platform.
      if ((e.key === " " || e.key === "Enter") && isActivatableTarget(e.target)) return;
      // keys pressed inside open menus / dialogs belong to them
      if (e.target instanceof HTMLElement && e.target.closest("[role=dialog],[role=menu],[role=alertdialog]")) return;
      const key = e.key;
      let handled = true;
      switch (key) {
        case " ":
          controller.toggle();
          break;
        case "k":
        case "K":
          controller.pause();
          break;
        case "j":
        case "J":
          controller.shuttleReverse();
          break;
        case "l":
        case "L":
          controller.shuttleForward();
          break;
        case ",":
        case "<":
          controller.step(-1);
          break;
        case ".":
        case ">":
          controller.step(1);
          break;
        case "ArrowLeft":
          controller.seek(controller.time - (e.shiftKey ? 5 : 1));
          break;
        case "ArrowRight":
          controller.seek(controller.time + (e.shiftKey ? 5 : 1));
          break;
        case "Home":
          controller.pause();
          controller.seek(0);
          break;
        case "End":
          controller.pause();
          controller.seek(controller.duration);
          break;
        case "s":
        case "S":
          controller.pause();
          actions.splitAtPlayhead();
          break;
        case "i":
        case "I":
          controller.pause();
          actions.trimAtPlayhead("start");
          break;
        case "o":
        case "O":
          controller.pause();
          actions.trimAtPlayhead("end");
          break;
        case "f":
        case "F":
          controller.pause();
          openFragment();
          break;
        case "t":
        case "T":
          controller.pause();
          actions.addOverlay("text");
          break;
        case "z":
        case "Z":
          controller.pause();
          actions.addZoomAtPlayhead();
          break;
        case "Escape":
          if (hasSelection) clearSelection();
          else handled = false;
          break;
        case "m":
        case "M":
          controller.toggleMute();
          break;
        case "g":
        case "G":
          toggleSafeZones();
          break;
        case "Delete":
        case "Backspace":
          if (hasSelection) actions.deleteSelection();
          else if (selectedKeyframe !== null) actions.deleteKeyframe(selectedKeyframe);
          else handled = false;
          break;
        case "?":
          openHelp();
          break;
        default:
          handled = false;
      }
      if (handled) e.preventDefault();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
}
