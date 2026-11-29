import { describe, expect, it } from 'vitest'
import { parseCitations as parseWithOffsets, type Segment } from './parseCitations'
import { showSearchedFor } from './searchedFor'

/** The shape tests below check kinds and text; the offsets have their own test. */
const parseCitations = (text: string, known: number[]) =>
  parseWithOffsets(text, known).map((p) => p.map((s) => (s.kind === 'text' ? { kind: s.kind, text: s.text } : { kind: s.kind, n: s.n })))

describe('parseCitations', () => {
  it('parseCitations offsets point into the full answer text', () => {
    const text = 'A is true [1]. B [2][3]\n\n  Next items[1] para [9] [1].\n\n\nLast.'
    const paragraphs = parseWithOffsets(text, [1, 2, 3])
    expect(paragraphs).toHaveLength(3)
    const all: Segment[] = paragraphs.flat()
    for (const seg of all) {
      expect(text.slice(seg.start, seg.end)).toBe(seg.kind === 'text' ? seg.text : `[${seg.n}]`)
    }
    // pieces follow each other without gaps inside a paragraph
    for (const p of paragraphs) p.slice(1).forEach((seg, i) => expect(seg.start).toBe(p[i].end))
    expect(paragraphs[1][0]).toMatchObject({ kind: 'text', text: '  Next items[1] para [9] ', start: text.indexOf('  Next') })
    expect(paragraphs[2]).toEqual([{ kind: 'text', text: 'Last.', start: text.length - 5, end: text.length }])
  })

  it('splits text and known markers', () => {
    expect(parseCitations('A is true [1]. B is true [2].', [1, 2])).toEqual([[
      { kind: 'text', text: 'A is true ' }, { kind: 'cite', n: 1 },
      { kind: 'text', text: '. B is true ' }, { kind: 'cite', n: 2 }, { kind: 'text', text: '.' },
    ]])
  })

  it('a marker with no matching source stays plain text', () => {
    expect(parseCitations('Invented [9].', [1])).toEqual([[{ kind: 'text', text: 'Invented [9].' }]])
  })

  it('a marker glued to a word (code like items[1]) stays text', () => {
    expect(parseCitations('use items[1] here [1]', [1])).toEqual([[
      { kind: 'text', text: 'use items[1] here ' }, { kind: 'cite', n: 1 },
    ]])
  })

  it('markers right after punctuation or another marker count', () => {
    expect(parseCitations('Both.[1][2]', [1, 2])).toEqual([[
      { kind: 'text', text: 'Both.' }, { kind: 'cite', n: 1 }, { kind: 'cite', n: 2 },
    ]])
  })

  it('blank lines split paragraphs; single line breaks stay in the text', () => {
    expect(parseCitations('One [1].\nStill one.\n\nTwo.', [1])).toEqual([
      [{ kind: 'text', text: 'One ' }, { kind: 'cite', n: 1 }, { kind: 'text', text: '.\nStill one.' }],
      [{ kind: 'text', text: 'Two.' }],
    ])
  })
})

describe('showSearchedFor', () => {
  it.each([
    ['why', null, false],                                                         // old message: nothing saved
    ['What is strict liability', 'What is strict liability?', false],             // only a "?" added
    ['what  is STRICT liability?', 'What is strict liability?', false],           // case and spacing
    ['who does it apply to', 'Who does strict liability apply to?', true],        // really rewritten
  ])('typed %j, searched %j -> %s', (typed, searched, expected) => {
    expect(showSearchedFor(typed, searched)).toBe(expected)
  })
})
