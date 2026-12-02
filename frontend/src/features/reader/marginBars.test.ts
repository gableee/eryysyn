import { describe, expect, it } from 'vitest'
import { barFor, placeTag } from './marginBars'

describe('barFor', () => {
  it('one bar from the first line to the last, just left of the text', () => {
    expect(barFor([{ top: 100, bottom: 118, left: 72 }, { top: 120, bottom: 138, left: 60 }])).toEqual({ top: 100, height: 38, left: 50 })
  })

  it('never leaves the page on the left', () => {
    expect(barFor([{ top: 0, bottom: 10, left: 4 }])!.left).toBe(2)
  })

  it('no rectangles: no bar', () => {
    expect(barFor([])).toBeNull()
  })
})

describe('placeTag', () => {
  // a 600 x 800 page; the flagged sentence is one line at 100..114 from the page top, starting 72 px in; the tag is 177 x 18
  const page = { width: 600, height: 800 }
  const tag = { width: 177, height: 18 }
  const mark = { left: 72, top: 100, width: 300, height: 14 }
  const line = (top: number, left = 72, width = 456) => ({ left, top, width, height: 14 })

  it('above the first line of the mark when nothing is there', () => {
    expect(placeTag(mark, tag, page, [line(60), mark, line(140)])).toEqual({ left: 72, top: 78 })   // 100 - 4 gap - 18
  })

  it('text directly above: below the last line instead', () => {
    expect(placeTag(mark, tag, page, [line(82), mark, line(140)])).toEqual({ left: 72, top: 118 })   // 114 + 4 gap
  })

  it('below the LAST line of a mark over several lines', () => {
    const twoLines = { left: 72, top: 100, width: 456, height: 34 }   // 100..134
    expect(placeTag(twoLines, tag, page, [line(82), line(100), line(120), line(170)])).toEqual({ left: 72, top: 138 })
  })

  it('text directly above and below: a banner at the top of the page', () => {
    expect(placeTag(mark, tag, page, [line(40), line(82), mark, line(118)])).toBe('banner')
  })

  it('the first line of the page: no room above inside the page, so below', () => {
    const first = { left: 72, top: 10, width: 300, height: 14 }
    expect(placeTag(first, tag, page, [first, line(60)])).toEqual({ left: 72, top: 28 })
  })

  it('the first line of the page with text right under it: a banner would cover the line, so the least covering place', () => {
    const first = { left: 72, top: 6, width: 300, height: 14 }   // the banner (0..18) would cover 12 px of this line
    // below (24..42) touches 6 px of the next line (36..50): less than the banner, and above is off the page
    expect(placeTag(first, tag, page, [first, line(36)])).toEqual({ left: 72, top: 24 })
  })

  it('touching a line is not covering it', () => {
    expect(placeTag(mark, tag, page, [line(64), mark])).toEqual({ left: 72, top: 78 })   // the line above ends at 78
  })

  it('near the right edge: moves left to end at the page edge, and only the text under the moved tag counts', () => {
    const right = { left: 500, top: 100, width: 100, height: 14 }   // text up to the page edge
    expect(placeTag(right, tag, page, [right, line(80, 72, 200)])).toEqual({ left: 423, top: 78 })   // 600 - 177
    expect(placeTag(right, tag, page, [right, line(80, 72, 400)])).toEqual({ left: 423, top: 118 })  // 72..472 is under it
  })

  it('a narrow page (390 px screen): the tag stays inside the page', () => {
    // measured at 390 px: text at 220 px of a 311 px page, tag 177 px wide -> ended 86 px past the page with no clamp
    const narrow = { width: 311, height: 402 }
    const m = { left: 220, top: 200, width: 91, height: 9 }   // the text runs to the page edge
    expect(placeTag(m, tag, narrow, [m])).toEqual({ left: 134, top: 178 })
    expect(placeTag(m, { width: 400, height: 18 }, narrow, [m])).toBe('banner')   // wider than the page: only the banner (it wraps) fits
  })

  it("ends no further right than the page's text: on a phone the view shows the text column, not the page's margin", () => {
    // measured at 390 px (column fit): a 466 px page whose text ends at 442 px; the tag ended at the page edge, off screen
    const wide = { width: 466, height: 659 }
    const m = { left: 288, top: 54, width: 154, height: 8 }
    expect(placeTag(m, tag, wide, [line(10, 22, 420), m])).toEqual({ left: 265, top: 32 })   // 442 - 177
  })

  it('the last line of the page with text directly above: no room below, so a banner', () => {
    const last = { left: 72, top: 780, width: 300, height: 14 }
    expect(placeTag(last, tag, page, [line(40), line(762), last])).toBe('banner')
  })
})
