import { describe, expect, it } from 'vitest'
import { NOT_CHECKED, NOT_IN_PASSAGE, summaryText, tipText } from './checkCopy'

describe('checkCopy', () => {
  it('tipText names one or several passages', () => {
    expect(tipText([1])).toBe("Couldn't confirm this in passage [1]. Check the source before relying on it.")
    expect(tipText([1, 3])).toBe("Couldn't confirm this in passages [1] and [3]. Check the source before relying on it.")
    expect(tipText([1, 2, 3])).toBe("Couldn't confirm this in passages [1], [2] and [3]. Check the source before relying on it.")
  })

  it('summaryText is singular for one and plural for more', () => {
    expect(summaryText(1)).toBe("1 sentence couldn't be confirmed in its cited passage (underlined). Check the source before relying on it.")
    expect(summaryText(2)).toBe("2 sentences couldn't be confirmed in their cited passages (underlined). Check the source before relying on it.")
    expect(summaryText(5)).toBe("5 sentences couldn't be confirmed in their cited passages (underlined). Check the source before relying on it.")
  })

  it('the fixed strings never say wrong, verified or conflicts', () => {
    expect(NOT_CHECKED).toBe("This answer wasn't checked.")
    expect(NOT_IN_PASSAGE).toBe('Not in this passage')
    for (const s of [NOT_CHECKED, NOT_IN_PASSAGE, tipText([1, 2]), summaryText(1), summaryText(3)]) {
      expect(s).not.toMatch(/wrong|verified|conflict/i)
    }
  })
})
