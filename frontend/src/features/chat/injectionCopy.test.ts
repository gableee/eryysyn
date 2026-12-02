import { describe, expect, it } from 'vitest'
import { DATAMARKED, pagesText, READER_TAG, sourceNote } from './injectionCopy'

describe('injectionCopy', () => {
  it('library line: 1, 2 and 3 pages', () => {
    expect(pagesText([7])).toBe('Page 7 contains text that looks like instructions to an AI.')
    expect(pagesText([7, 12])).toBe('Pages 7 and 12 contain text that looks like instructions to an AI.')
    expect(pagesText([7, 12, 15])).toBe('Pages 7, 12 and 15 contain text that looks like instructions to an AI.')
  })

  it('answer note: cited passage, with and without datamarking', () => {
    const src = { n: 2, filename: 'ethics.pdf', page: 7 }
    expect(sourceNote(src, false)).toBe('Passage [2] contains text that looks like instructions to an AI. Check the answer against the source.')
    expect(sourceNote(src, true)).toBe('Passage [2] contains text that looks like instructions to an AI. Ery treats it as document text; check the answer against the source.')
  })

  it('answer note: uncited passage, with and without datamarking', () => {
    const src = { n: null, filename: 'ethics.pdf', page: 7 }
    expect(sourceNote(src, false)).toBe('A source used for this answer (ethics.pdf, page 7) contains text that looks like instructions to an AI. Check the answer against the source.')
    expect(sourceNote(src, true)).toBe('A source used for this answer (ethics.pdf, page 7) contains text that looks like instructions to an AI. Ery treats it as document text; check the answer against the source.')
  })

  it('reader tag and the datamarking flag (not shipped)', () => {
    expect(READER_TAG).toBe('Looks like instructions to an AI')
    expect(DATAMARKED).toBe(false)
  })

  it('never uses the words the copy rules forbid', () => {
    const all = [pagesText([1]), sourceNote({ n: 1, filename: 'a.pdf', page: 1 }, false), sourceNote({ n: null, filename: 'a.pdf', page: 1 }, true), READER_TAG].join(' ')
    expect(all).not.toMatch(/malicious|attack|blocked|protected|not followed/i)
  })
})
