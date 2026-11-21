import { describe, expect, it } from "vitest";
import { topAnchoredViewport } from "./canvasFit";

describe("topAnchoredViewport", () => {
  it("centres the graph across and starts it below the toolbars", () => {
    // 200px-wide graph at x=50, y=10, shown at 85% on a 1000px canvas.
    const v = topAnchoredViewport({ x: 50, y: 10, width: 200 }, 1000, 0.85, 72);
    expect(v.zoom).toBe(0.85);
    expect(v.x + 50 * 0.85).toBeCloseTo((1000 - 200 * 0.85) / 2); // left edge on screen
    expect(v.y + 10 * 0.85).toBeCloseTo(72); // top edge on screen
  });
});
