/**
 * Where to draw the "couldn't confirm" underline. The backend's spans are the only source (no second copy of the
 * claim split here): this file converts them to JS string indices and refuses any span that doesn't fit.
 */
import type { AnswerCheck } from './types'

export type UnconfirmedSpan = { k: number; start: number; end: number; cites: number[] }

/**
 * For each code point i of text (0..count), the UTF-16 index where it starts; the last entry is text.length.
 * Python counts "𝑥" as 1 character, JS as 2 (a surrogate pair), so a Python offset can't be used directly.
 */
export function utf16Offsets(text: string): number[] {
  const out: number[] = []
  let i = 0
  for (const ch of text) {   // for...of walks code points, not UTF-16 units
    out.push(i)
    i += ch.length
  }
  out.push(i)
  return out
}

const MARKER = /\[\d{1,3}\]/g
/** Words only: markers and whitespace dropped, so "said [1]" and "said." compare by their words. */
const squash = (s: string) => s.replace(MARKER, '').replace(/\s+/g, '')

/**
 * The unsupported claims of a checked answer whose spans fit the content, as UTF-16 ranges, in order.
 * A span is skipped (not underlined, still counted by the caller) when it is out of range, empty, overlaps the
 * one before, cuts a [n] marker in half, or covers words that aren't the start of its claim's text.
 * Nothing is logged: a bad span is a quiet, safe no-underline.
 */
export function unconfirmedSpans(content: string, check: AnswerCheck | null): UnconfirmedSpan[] {
  if (check?.state !== 'checked') return []
  const at = utf16Offsets(content)
  const markers = [...content.matchAll(MARKER)].map((m) => [m.index!, m.index! + m[0].length])
  const insideMarker = (i: number) => markers.some(([a, b]) => a < i && i < b)
  const out: UnconfirmedSpan[] = []
  for (const c of [...check.claims].sort((a, b) => a.k - b.k)) {
    if (c.supported) continue
    if (!Number.isInteger(c.start) || !Number.isInteger(c.end) || c.start < 0 || c.end >= at.length) continue
    const start = at[c.start]
    const end = at[c.end]
    if (start >= end || (out.length > 0 && start < out[out.length - 1].end)) continue
    if (insideMarker(start) || insideMarker(end)) continue
    const words = squash(content.slice(start, end))
    if (!words || !squash(c.text).startsWith(words)) continue
    out.push({ k: c.k, start, end, cites: c.cites })
  }
  return out
}
