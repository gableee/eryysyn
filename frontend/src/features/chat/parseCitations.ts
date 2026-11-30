/**
 * Split an answer into plain text and citation markers. Text stays TEXT: the result is rendered with
 * React text nodes and buttons only, never as HTML, so model output can't inject markup or links.
 *
 * A marker counts only when it is a number we have a source for, and it follows the start, whitespace,
 * punctuation or another marker. "items[1]" (code) stays text; "[9]" with no source 9 stays text.
 *
 * Every segment knows where it sits in the FULL answer text (start/end, UTF-16 indices, end exclusive), so the
 * claim checker's spans (claimSpans.ts) can be laid over the pieces: text.slice(seg.start, seg.end) is the segment.
 */
export type Segment =
  | { kind: 'text'; text: string; start: number; end: number }
  | { kind: 'cite'; n: number; start: number; end: number }

const MARKER = /\[(\d{1,3})\]/g
const PARAGRAPH_BREAK = /\n\s*\n/g

export function parseCitations(text: string, known: number[]): Segment[][] {
  const ok = new Set(known)
  return paragraphs(text).map(([from, paragraph]) => {
    const out: Segment[] = []
    let last = 0
    const piece = (a: number, b: number): Segment => ({ kind: 'text', text: paragraph.slice(a, b), start: from + a, end: from + b })
    for (const m of paragraph.matchAll(MARKER)) {
      const start = m.index!
      const before = start === 0 ? '' : paragraph[start - 1]
      const glued = /[\p{L}\p{N}_]/u.test(before)      // a letter, digit or _ right before: code, not a citation
      const n = Number(m[1])
      if (glued || !ok.has(n)) continue
      if (start > last) out.push(piece(last, start))
      out.push({ kind: 'cite', n, start: from + start, end: from + start + m[0].length })
      last = start + m[0].length
    }
    if (last < paragraph.length) out.push(piece(last, paragraph.length))
    return mergeText(out)
  }).filter((p) => p.length > 0)
}

/** The paragraphs (split at blank lines) with the offset where each starts in the full text. */
function paragraphs(text: string): [number, string][] {
  const out: [number, string][] = []
  let from = 0
  for (const m of text.matchAll(PARAGRAPH_BREAK)) {
    out.push([from, text.slice(from, m.index!)])
    from = m.index! + m[0].length
  }
  out.push([from, text.slice(from)])
  return out
}

/** Skipped markers leave neighbouring text pieces: join them back into one. */
function mergeText(segments: Segment[]): Segment[] {
  const merged: Segment[] = []
  for (const s of segments) {
    const prev = merged[merged.length - 1]
    if (s.kind === 'text' && prev?.kind === 'text') { prev.text += s.text; prev.end = s.end }
    else merged.push({ ...s })
  }
  return merged
}
