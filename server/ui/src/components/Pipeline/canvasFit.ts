/**
 * Room around the graph when framing it, in screen pixels: the floating
 * toolbars sit over the top corners and the filter bar and zoom controls over
 * the bottom, so a fraction of the graph's size left the first and last cards
 * under them.
 */
export const FIT_PADDING = { top: "72px", right: "40px", bottom: "112px", left: "40px" } as const;
/** Where the top of a graph too tall to frame starts, below the toolbars. */
export const FIT_TOP_PX = 72;
/** Never zoom past 1:1 when framing — the cards are designed at a size. */
export const FIT_MAX_ZOOM = 1;
/**
 * A band's label sits above its first card, outside the bounds the fit measures
 * (nodes only) — without this room the top band's label landed under the toolbar.
 */
export const FIT_BAND_LABEL_PX = 40;

/**
 * Below this a pipeline's cards cannot be read (a 3-node pipeline was framed at
 * 60%): the pipeline canvas never fits smaller and shows a tall graph from its
 * top, to scroll, instead.
 */
export const PIPELINE_FIT_MIN_ZOOM = 0.85;

/** The viewport that shows `bounds` at `zoom` from its top, centred across a canvas `width` wide. */
export function topAnchoredViewport(
  bounds: { x: number; y: number; width: number },
  width: number,
  zoom: number,
  topPx: number = FIT_TOP_PX,
): { x: number; y: number; zoom: number } {
  return { zoom, x: (width - bounds.width * zoom) / 2 - bounds.x * zoom, y: topPx - bounds.y * zoom };
}
