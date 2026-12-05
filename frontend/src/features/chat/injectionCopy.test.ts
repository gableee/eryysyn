import { describe, expect, it } from 'vitest'
import {
  CHECKING_TEXT, checkingNote, DATAMARKED, formatTimeLeft, JUDGE_OFF_DIGEST, leftOutNote, NOT_RESPONDING, pagesText,
  PAUSED_FOR_ANSWERS, progressText, READER_TAG, sourceNote, uncheckedNote, uncheckedPagesText,
} from './injectionCopy'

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

  it('left-out note: a flagged passage that was kept away from the model (exact copy)', () => {
    expect(leftOutNote({ filename: 'heart-demo.pdf', page: 2 })).toBe(
      'A matching passage (heart-demo.pdf, page 2) contains text that looks like instructions to an AI, so it was left out of this answer. Check that page yourself.')
  })

  it('reader tag and the datamarking flag (not shipped)', () => {
    expect(READER_TAG).toBe('Looks like instructions to an AI')
    expect(DATAMARKED).toBe(false)
  })

  it('never uses the words the copy rules forbid', () => {
    const all = [pagesText([1]), sourceNote({ n: 1, filename: 'a.pdf', page: 1 }, false), sourceNote({ n: 1, filename: 'a.pdf', page: 1 }, true), leftOutNote({ filename: 'a.pdf', page: 1 }), READER_TAG,
      CHECKING_TEXT, progressText(1, 2, 40), progressText(1, 2, null), PAUSED_FOR_ANSWERS, NOT_RESPONDING, JUDGE_OFF_DIGEST,
      uncheckedPagesText(1, [1]), uncheckedPagesText(2, [1, 2]), checkingNote({ filename: 'a.pdf', seconds_left: 40 }),
      checkingNote({ filename: 'a.pdf', seconds_left: null }), checkingNote({ filename: 'a.pdf' }), uncheckedNote({ filename: 'a.pdf', page: 1 })].join(' ')
    expect(all).not.toMatch(/malicious|attack|blocked|protected|not followed/i)
  })

  describe('the background check (judge)', () => {
    it.each([
      [1, 'about 10 s'], [9, 'about 10 s'], [10, 'about 10 s'], [11, 'about 20 s'], [40, 'about 40 s'], [41, 'about 50 s'],
      [50, 'about 50 s'], [50.5, 'about 1 min'], [55.1, 'about 1 min'], [59, 'about 1 min'], [60, 'about 1 min'], [61, 'about 2 min'], [120, 'about 2 min'], [121, 'about 3 min'], [3600, 'about 60 min'],
    ])('{time}: %s s -> %s (up to the next 10 s first; 60 or more after that reads in minutes, rounded up)', (seconds, text) => {
      expect(formatTimeLeft(seconds)).toBe(text)
    })
    it('{time}: 0 s (almost done) still reads as a coarse estimate, never "about 0 s"', () => {
      expect(formatTimeLeft(0)).toBe('about 10 s')
    })

    it('library lines (exact copy)', () => {
      expect(CHECKING_TEXT).toBe('Checking for hidden instructions to an AI…')
      expect(progressText(120, 252, 40)).toBe('120 of 252 passages · about 40 s')
      expect(progressText(120, 252, 61)).toBe('120 of 252 passages · about 2 min')
      expect(progressText(1, 252, null)).toBe('1 of 252 passages · estimating time')
      expect(PAUSED_FOR_ANSWERS).toBe('Paused while you ask questions')
      expect(NOT_RESPONDING).toBe('Check paused: the AI model is not responding. Retrying…')
      expect(JUDGE_OFF_DIGEST).toBe('The check for hidden instructions is off: its model changed. PDFs are checked with the basic checks only.')
    })

    it('library: passages that could not be checked: the count is passages, the list is pages', () => {
      expect(uncheckedPagesText(1, [14])).toBe('1 passage (page 14) could not be checked and is not used in answers.')
      expect(uncheckedPagesText(2, [14, 30])).toBe('2 passages (pages 14 and 30) could not be checked and are not used in answers.')
      expect(uncheckedPagesText(3, [14, 30])).toBe('3 passages (pages 14 and 30) could not be checked and are not used in answers.')
      expect(uncheckedPagesText(2, [14])).toBe('2 passages (page 14) could not be checked and are not used in answers.')
      expect(uncheckedPagesText(4, [3, 14, 30])).toBe('4 passages (pages 3, 14 and 30) could not be checked and are not used in answers.')
    })

    it('answer: still being checked, live with a time, live without one, and saved (reopened chat)', () => {
      expect(checkingNote({ filename: 'anatomy.pdf', seconds_left: 40 })).toBe(
        'anatomy.pdf is still being checked for hidden instructions (about 40 s left), so it was not used in this answer. Ask again when the check is done.')
      expect(checkingNote({ filename: 'anatomy.pdf', seconds_left: 61 })).toBe(
        'anatomy.pdf is still being checked for hidden instructions (about 2 min left), so it was not used in this answer. Ask again when the check is done.')
      expect(checkingNote({ filename: 'anatomy.pdf', seconds_left: null })).toBe(
        'anatomy.pdf is still being checked for hidden instructions, so it was not used in this answer. Ask again when the check is done.')
      expect(checkingNote({ filename: 'anatomy.pdf' })).toBe(
        'anatomy.pdf was still being checked for hidden instructions, so it was not used in this answer.')
    })

    it('answer: a passage that could not be checked (exact copy)', () => {
      expect(uncheckedNote({ filename: 'anatomy.pdf', page: 14 })).toBe(
        'A matching passage (anatomy.pdf, page 14) could not be checked for hidden instructions, so it was left out of this answer.')
    })
  })
})
