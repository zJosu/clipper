import { afterEach, describe, expect, it, vi } from "vitest";

import { pauseSoloPlayers, SOLO_ATTR } from "@/lib/solo-playback";

const player = (paused: boolean) => ({ paused, pause: vi.fn() });

describe("solo playback", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("pauses every other marked player that is playing", () => {
    const a = player(false);
    const b = player(false);
    const idle = player(true);
    const querySelectorAll = vi.fn(() => [a, b, idle]);
    vi.stubGlobal("document", { querySelectorAll });
    pauseSoloPlayers(a as unknown as Element);
    expect(querySelectorAll).toHaveBeenCalledWith(`video[${SOLO_ATTR}], audio[${SOLO_ATTR}]`);
    expect(a.pause).not.toHaveBeenCalled();
    expect(b.pause).toHaveBeenCalledOnce();
    expect(idle.pause).not.toHaveBeenCalled();
  });
});
