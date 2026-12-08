import { SAFE_BOTTOM, SAFE_RIGHT, SAFE_TOP } from "@/lib/subtitle-render";

const pct = (v: number) => `${v * 100}%`;
const HATCH = "repeating-linear-gradient(135deg, rgb(255 255 255 / 0.07) 0 6px, transparent 6px 12px)";

/**
 * Areas covered by TikTok / Reels / Shorts UI: top 10 % (header), bottom 25 % (caption, music, buttons) and the
 * right 12 % (action buttons). Keep faces and captions out of them.
 */
export function SafeZones() {
  return (
    <div className="pointer-events-none absolute inset-0 animate-fade-in" aria-hidden>
      <div
        className="absolute inset-x-0 top-0 border-b border-dashed border-amber-300/60"
        style={{ height: pct(SAFE_TOP), backgroundImage: HATCH }}
      />
      <div
        className="absolute right-0 border-l border-dashed border-amber-300/60"
        style={{ top: pct(SAFE_TOP), bottom: pct(SAFE_BOTTOM), width: pct(SAFE_RIGHT), backgroundImage: HATCH }}
      />
      <div
        className="absolute inset-x-0 bottom-0 border-t border-dashed border-amber-300/60"
        style={{ height: pct(SAFE_BOTTOM), backgroundImage: HATCH }}
      />
      <span className="absolute top-1 left-1.5 rounded bg-black/60 px-1 py-px text-[9px] font-medium tracking-wide text-amber-200 uppercase">
        Platform UI
      </span>
      <span className="absolute bottom-1 left-1.5 rounded bg-black/60 px-1 py-px text-[9px] font-medium tracking-wide text-amber-200 uppercase">
        Captions &amp; buttons
      </span>
    </div>
  );
}
