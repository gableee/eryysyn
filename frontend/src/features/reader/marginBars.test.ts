import { describe, expect, it } from 'vitest'
import { barFor, tagLeft } from './marginBars'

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

describe('tagLeft', () => {
  it('starts the tag at the flagged text', () => {
    expect(tagLeft(72, 177, 841)).toBe(72)
  })

  it('never leaves the page on the right: a tag near the right edge moves left to end at the edge', () => {
    // measured at 390 px: text at 220 px of a 311 px page, tag 177 px wide -> ended 86 px past the page
    expect(tagLeft(220, 177, 311)).toBe(134)
  })

  it('never leaves the page on the left, even when the tag is wider than the page', () => {
    expect(tagLeft(-5, 50, 300)).toBe(0)
    expect(tagLeft(40, 400, 300)).toBe(0)
  })
})
