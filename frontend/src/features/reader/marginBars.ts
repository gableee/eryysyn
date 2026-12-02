/** A marked piece of text, in pixels relative to its page. */
export type MarkRect = { top: number; bottom: number; left: number }
/** The margin bar drawn beside a marked sentence, in pixels relative to its page. */
export type Bar = { top: number; height: number; left: number }

/**
 * One bar covering all lines of a sentence, `gap` pixels left of its leftmost text, never closer than 2px to
 * the page edge. No rectangles (nothing was marked) means no bar.
 */
export function barFor(rects: MarkRect[], gap = 10): Bar | null {
  if (rects.length === 0) return null
  const top = Math.min(...rects.map((r) => r.top))
  const bottom = Math.max(...rects.map((r) => r.bottom))
  const left = Math.min(...rects.map((r) => r.left))
  return { top, height: bottom - top, left: Math.max(2, left - gap) }
}

/** A box in pixels relative to its page. */
export type Box = { left: number; top: number; width: number; height: number }
export type Size = { width: number; height: number }

/**
 * Where the "looks like instructions to an AI" tag goes, so it never covers page text and never leaves the page.
 * All boxes are in pixels relative to the page; `mark` is the box around all lines of the flagged text, `textBoxes`
 * the page's text pieces (the PDF.js text layer, measured at draw time like the margin bars).
 *
 * 1. Above the mark's first line, `gap` px up; 2. else below its last line. Each only if the tag stays inside the
 *    page and touches no text box (sharing an edge is fine). The tag starts at the mark's left, moved left just
 *    enough to end at the right edge of the page's text (on a phone the view shows the text column, not the page's
 *    right margin), and never left of the page.
 * 3. Else "banner": a strip as wide as the page, inside the top of the page (in its top margin), as tall as the tag.
 *    It is used when it covers no text. If it would (text at the very top of the page) and neither 1 nor 2 is
 *    free, the place among 1, 2 and the banner that covers the least text area wins (1, 2, banner on a tie);
 *    1 and 2 must still fit inside the page, the banner always does.
 */
export function placeTag(mark: Box, tag: Size, page: Size, textBoxes: Box[], gap = 4): { left: number; top: number } | 'banner' {
  const textRight = Math.max(mark.left + mark.width, ...textBoxes.map((t) => t.left + t.width))
  const left = Math.max(0, Math.min(mark.left, Math.min(textRight, page.width) - tag.width))
  const candidates: { at: { left: number; top: number } | 'banner'; box: Box }[] = []
  for (const top of [mark.top - gap - tag.height, mark.top + mark.height + gap]) {
    const box = { left, top, ...tag }
    if (inside(box, page)) candidates.push({ at: { left, top }, box })
  }
  candidates.push({ at: 'banner', box: { left: 0, top: 0, width: page.width, height: tag.height } })
  const covered = candidates.map((c) => ({ ...c, area: textBoxes.reduce((sum, t) => sum + overlap(c.box, t), 0) }))
  const free = covered.find((c) => c.area === 0)
  if (free) return free.at
  return covered.reduce((best, c) => (c.area < best.area ? c : best)).at
}

const inside = (b: Box, page: Size) => b.left >= 0 && b.top >= 0 && b.left + b.width <= page.width && b.top + b.height <= page.height

/** The area two boxes share; 0 when they only touch. */
function overlap(a: Box, b: Box): number {
  const w = Math.min(a.left + a.width, b.left + b.width) - Math.max(a.left, b.left)
  const h = Math.min(a.top + a.height, b.top + b.height) - Math.max(a.top, b.top)
  return w > 0 && h > 0 ? w * h : 0
}
