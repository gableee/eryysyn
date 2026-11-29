import { describe, expect, it } from 'vitest'
import { unconfirmedSpans, utf16Offsets } from './claimSpans'
import type { AnswerCheck, ClaimCheck } from './types'

/** Code-point offset of `sub` in `text`, the way the backend (Python) counts. */
const cp = (text: string, sub: string) => [...text.slice(0, text.indexOf(sub))].length
const claim = (text: string, words: string, extra: Partial<ClaimCheck> = {}): ClaimCheck => ({
  k: 0, start: cp(text, words), end: cp(text, words) + [...words].length, text: `${words}.`, cites: [1], supported: false, ...extra,
})
const checked = (...claims: ClaimCheck[]): AnswerCheck => ({ state: 'checked', claims: claims.map((c, k) => ({ ...c, k })) })

describe('utf16Offsets', () => {
  it('maps each code point to its UTF-16 index (a non-BMP character is two units)', () => {
    expect(utf16Offsets('a𝑥b')).toEqual([0, 1, 3, 4])
    expect(utf16Offsets('')).toEqual([0])
    expect(utf16Offsets('abc')).toEqual([0, 1, 2, 3])
  })
})

describe('unconfirmedSpans', () => {
  it('converts code-point offsets so the span covers exactly the words after a non-BMP character', () => {
    const text = 'Let 𝑥 be 2 [1]. Then 𝑥² is 4 😀 [2].'
    const spans = unconfirmedSpans(text, checked(claim(text, 'Let 𝑥 be 2', { supported: true }), claim(text, 'Then 𝑥² is 4 😀', { cites: [2] })))
    expect(spans).toHaveLength(1)
    expect(text.slice(spans[0].start, spans[0].end)).toBe('Then 𝑥² is 4 😀')
    expect(spans[0]).toMatchObject({ k: 1, cites: [2] })
  })

  it('no check, a failed check or all supported: nothing to underline', () => {
    const text = 'A is true [1].'
    expect(unconfirmedSpans(text, null)).toEqual([])
    expect(unconfirmedSpans(text, { state: 'failed', claims: [] })).toEqual([])
    expect(unconfirmedSpans(text, checked(claim(text, 'A is true', { supported: true })))).toEqual([])
  })

  it('a span that does not fit the content is skipped, the others are kept', () => {
    const text = 'A is true [1]. B is said [1]. C is so [1].'
    const spans = unconfirmedSpans(text, checked(
      { ...claim(text, 'A is true'), end: 999 },                        // past the end
      { ...claim(text, 'B is said'), start: cp(text, 'B') + 3 },         // lands on the wrong words
      claim(text, 'C is so'),
    ))
    expect(spans.map((s) => text.slice(s.start, s.end))).toEqual(['C is so'])
  })

  it('a span that cuts a marker in half, is empty, or overlaps the one before is skipped', () => {
    const text = 'A is true [1]. B is said [1].'
    const a = claim(text, 'A is true')
    expect(unconfirmedSpans(text, checked({ ...a, end: a.end + 2 }))).toEqual([])          // "A is true [" 
    expect(unconfirmedSpans(text, checked({ ...a, end: a.start }))).toEqual([])            // empty
    expect(unconfirmedSpans(text, checked({ ...a, start: -1 }))).toEqual([])               // negative
    const spans = unconfirmedSpans(text, checked(a, { ...a, text: 'A is true.' }))        // the same words twice
    expect(spans).toHaveLength(1)
  })

  it('a claim whose span keeps its full stop (marker after the stop) and a glued items[1] still fit', () => {
    const moved = 'Normal is below 120. [1] Next.'
    expect(unconfirmedSpans(moved, checked({ ...claim(moved, 'Normal is below 120.'), text: 'Normal is below 120.' }))).toHaveLength(1)
    const code = 'Use items[1] here [1].'
    expect(unconfirmedSpans(code, checked({ ...claim(code, 'Use items[1] here'), text: 'Use items[1] here.' }))).toHaveLength(1)
  })
})
