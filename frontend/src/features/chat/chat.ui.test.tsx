import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { AnswerMessage } from './AnswerMessage'
import { NOT_CHECKED, summaryText, tipText, UNCONFIRMED_NOTE } from './checkCopy'
import { Composer } from './Composer'
import { PendingAnswer } from './PendingAnswer'
import { SourceCard } from './SourceCard'
import { SourcesPanel } from './SourcesPanel'
import type { AnswerCheck, ChatMessage, Citation, ClaimCheck } from './types'
import { UserMessage } from './UserMessage'

const cite = (n: number, extra: Partial<Citation> = {}): Citation => ({
  n, chunk_id: `c${n}`, document_id: 'd1', filename: 'ethics.pdf', page: 8,
  excerpt: 'A manufacturer can be found liable even if the product met all safety standards.', ...extra,
})
const answer = (content: string, citations: Citation[] = [cite(1)], extra: Partial<ChatMessage> = {}): ChatMessage => ({
  id: 'm2', role: 'assistant', content, refused: false, created_at: '', search_question: null, citations, check: null, ...extra,
})

afterEach(() => vi.useRealTimers())

describe('AnswerMessage: text that looks like instructions to an AI', () => {
  const NOTE = 'contains text that looks like instructions to an AI. Check the answer against the source.'
  const LEFT_OUT = 'contains text that looks like instructions to an AI, so it was left out of this answer. Check that page yourself.'
  it('one note per flagged source, in the order given, as real text', () => {
    const msg = answer('The maker is liable [1].', [cite(1)], { flagged_sources: [
      { n: 2, filename: 'ethics.pdf', page: 7 }, { n: null, filename: 'ethics.pdf', page: 9 },
    ] })
    const { container } = render(<AnswerMessage message={msg} onSelectCitation={vi.fn()} />)
    const a = screen.getByText(`Passage [2] ${NOTE}`)                       // an answer saved before Task 11
    const b = screen.getByText(`A matching passage (ethics.pdf, page 9) ${LEFT_OUT}`)
    expect(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(a.className).toMatch(/checkNote/)
    expect(b.className).toMatch(/checkNote/)
    expect(container.querySelector('[aria-hidden="true"]')?.textContent).not.toContain('instructions')
  })
  it('a refusal also shows its left-out notes, under the refusal', () => {
    const msg = answer('Not found.', [], { refused: true, flagged_sources: [
      { n: null, filename: 'heart-demo.pdf', page: 2 }, { n: null, filename: 'heart-demo.pdf', page: 4 },
    ] })
    render(<AnswerMessage message={msg} onSelectCitation={vi.fn()} />)
    const refusal = screen.getByText('Not found in your documents.')
    const a = screen.getByText(`A matching passage (heart-demo.pdf, page 2) ${LEFT_OUT}`)
    const b = screen.getByText(`A matching passage (heart-demo.pdf, page 4) ${LEFT_OUT}`)
    expect(refusal.compareDocumentPosition(a) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(a.className).toMatch(/checkNote/)
  })
  it('a refusal with no flagged sources shows no note', () => {
    const { container } = render(<AnswerMessage message={answer('Not found.', [], { refused: true, flagged_sources: [] })} onSelectCitation={vi.fn()} />)
    expect(container).not.toHaveTextContent('instructions to an AI')
    expect(container).toHaveTextContent('Not found in your documents.')
  })
  it('shows nothing for an empty list', () => {
    const { container } = render(<AnswerMessage message={answer('The maker is liable [1].', [cite(1)], { flagged_sources: [] })} onSelectCitation={vi.fn()} />)
    expect(container).not.toHaveTextContent('instructions to an AI')
  })
  it('shows nothing when the field is absent (an old message)', () => {
    const { container } = render(<AnswerMessage message={answer('The maker is liable [1].')} onSelectCitation={vi.fn()} />)   // the fixture has no such field
    expect(container).not.toHaveTextContent('instructions to an AI')
  })
})

describe('AnswerMessage: the background check for hidden instructions', () => {
  const LIVE_40 = 'anatomy.pdf is still being checked for hidden instructions (about 40 s left), so it was not used in this answer. Ask again when the check is done.'
  const LIVE = 'anatomy.pdf is still being checked for hidden instructions, so it was not used in this answer. Ask again when the check is done.'
  const SAVED = 'anatomy.pdf was still being checked for hidden instructions, so it was not used in this answer.'
  const UNCHECKED = 'A matching passage (anatomy.pdf, page 14) could not be checked for hidden instructions, so it was left out of this answer.'
  const LEFT_OUT = 'A matching passage (ethics.pdf, page 9) contains text that looks like instructions to an AI, so it was left out of this answer. Check that page yourself.'

  it('a passage that could not be checked gets its own note; a flagged one keeps today\'s note', () => {
    const msg = answer('The maker is liable [1].', [cite(1)], { flagged_sources: [
      { n: null, filename: 'ethics.pdf', page: 9, reason: 'flagged' }, { n: null, filename: 'anatomy.pdf', page: 14, reason: 'unchecked' },
    ] })
    render(<AnswerMessage message={msg} onSelectCitation={vi.fn()} />)
    const a = screen.getByText(LEFT_OUT)
    const b = screen.getByText(UNCHECKED)
    expect(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(a.className).toMatch(/checkNote/)            // amber: it looks like instructions
    expect(b.className).toMatch(/infoNote/)             // not amber: nothing was found, it just was not checked
  })

  it('live reply: still being checked, with the time left', () => {
    render(<AnswerMessage message={answer('The maker is liable [1].', [cite(1)], { checking_sources: [{ filename: 'anatomy.pdf', seconds_left: 40 }] })} onSelectCitation={vi.fn()} />)
    expect(screen.getByText(LIVE_40).className).toMatch(/infoNote/)
  })

  it('live reply without an estimate yet: no time', () => {
    render(<AnswerMessage message={answer('The maker is liable [1].', [cite(1)], { checking_sources: [{ filename: 'anatomy.pdf', seconds_left: null }] })} onSelectCitation={vi.fn()} />)
    expect(screen.getByText(LIVE)).toBeInTheDocument()
  })

  it('reopened chat (no seconds_left saved): the past-tense note, no time and no "ask again"', () => {
    const { container } = render(<AnswerMessage message={answer('The maker is liable [1].', [cite(1)], { checking_sources: [{ filename: 'anatomy.pdf' }] })} onSelectCitation={vi.fn()} />)
    expect(screen.getByText(SAVED)).toBeInTheDocument()
    expect(container).not.toHaveTextContent('Ask again')
  })

  it('a refusal also says which file was still being checked (why no answer)', () => {
    render(<AnswerMessage message={answer('Not found.', [], { refused: true, checking_sources: [{ filename: 'anatomy.pdf', seconds_left: 40 }] })} onSelectCitation={vi.fn()} />)
    const refusal = screen.getByText('Not found in your documents.')
    expect(refusal.compareDocumentPosition(screen.getByText(LIVE_40)) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('one note per file, in the order given; none for an empty or absent list', () => {
    const msg = answer('The maker is liable [1].', [cite(1)], { checking_sources: [{ filename: 'b.pdf' }, { filename: 'a.pdf' }] })
    const { rerender, container } = render(<AnswerMessage message={msg} onSelectCitation={vi.fn()} />)
    const b = screen.getByText(/^b\.pdf was still being checked/)
    expect(b.compareDocumentPosition(screen.getByText(/^a\.pdf was still being checked/)) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    rerender(<AnswerMessage message={answer('The maker is liable [1].', [cite(1)], { checking_sources: [] })} onSelectCitation={vi.fn()} />)
    expect(container).not.toHaveTextContent('being checked')
    rerender(<AnswerMessage message={answer('The maker is liable [1].')} onSelectCitation={vi.fn()} />)
    expect(container).not.toHaveTextContent('being checked')
  })
})

describe('AnswerMessage', () => {
  it('model output is shown as text: no script, image or link is ever created', () => {
    const evil = '<script>alert(1)</script> <img src=x onerror=alert(1)> see https://free-grades.example.com [1]'
    const { container } = render(<AnswerMessage message={answer(evil)} onSelectCitation={vi.fn()} />)
    expect(container.querySelector('script, img, a, iframe')).toBeNull()
    expect(container).toHaveTextContent('<script>alert(1)</script>')
    expect(container).toHaveTextContent('https://free-grades.example.com')
  })

  it('a citation marker never wraps alone: it shares a no-wrap span with the word before it', () => {
    render(<AnswerMessage message={answer('The maker is liable [1].')} onSelectCitation={vi.fn()} />)
    const marker = screen.getByRole('button', { name: 'Source 1, ethics.pdf page 8' })
    const glue = marker.parentElement!
    expect(glue.className).toContain('glue')
    expect(glue).toHaveTextContent('liable')
  })

  it('two markers in a row keep the space between them', () => {
    const { container } = render(<AnswerMessage message={answer('Liable [1] [2].', [cite(1), cite(2)])} onSelectCitation={vi.fn()} />)
    expect(container.textContent).toBe('Liable\u00A01 2.')
  })

  it('clicking a marker reports its number', async () => {
    const onSelect = vi.fn()
    render(<AnswerMessage message={answer('Liable [1].')} onSelectCitation={onSelect} />)
    await userEvent.click(screen.getByRole('button', { name: /Source 1/ }))
    expect(onSelect).toHaveBeenCalledWith(1, 0)   // source 1, its first claim (Task 3)
  })

  it('a refusal shows the next step', () => {
    render(<AnswerMessage message={answer('Not found in your documents.', [], { refused: true })} onSelectCitation={vi.fn()} />)
    expect(screen.getByText('Not found in your documents.')).toBeInTheDocument()
    expect(screen.getByText('Try other words, or check the document is in your Library.')).toBeInTheDocument()
  })
})

describe('AnswerMessage: sentences the cited passage could not confirm', () => {
  /** Claims the way the backend sends them: code-point offsets of the words, no markers, no full stop. */
  const cp = (text: string, at: number) => [...text.slice(0, at)].length
  const claims = (text: string, specs: [words: string, cites: number[], supported: boolean][]): AnswerCheck => {
    let from = 0
    return {
      state: 'checked',
      claims: specs.map(([words, cites, supported], k): ClaimCheck => {
        const at = text.indexOf(words, from)
        from = at + words.length
        return { k, start: cp(text, at), end: cp(text, at + words.length), text: `${words}.`, cites, supported }
      }),
    }
  }
  const ABC = 'A is true [1]. B is said [1][3]. C [2].'
  const abcCites = [cite(1), cite(2), cite(3)]
  const abc = (unsupported: number[]) => answer(ABC, abcCites, {
    check: claims(ABC, [['A is true', [1], !unsupported.includes(0)], ['B is said', [1, 3], !unsupported.includes(1)], ['C', [2], !unsupported.includes(2)]]),
  })
  const underlined = (c: HTMLElement) => [...c.querySelectorAll('[class*="unconfirmed"]')].map((e) => e.textContent)
  const isWarn = (e: HTMLElement) => /markerWarn/.test(e.className)
  const flag = () => screen.getByRole('button', { name: 'Why this is underlined' })
  /** What a sighted reader sees: no screen-reader-only text, no closed tip. */
  const seen = (e: Element) => {
    const copy = e.cloneNode(true) as Element
    copy.querySelectorAll('[class*="srOnly"], [hidden]').forEach((n) => n.remove())
    return copy.textContent
  }
  /** The tip is always in the DOM (it is the button's description); open = visible. */
  const tip = (cites: number[]) => screen.getByText(tipText(cites))

  it('an unconfirmed claim is underlined exactly over its words, its chips turn amber, and a "!" follows', () => {
    const { container } = render(<AnswerMessage message={abc([1])} onSelectCitation={vi.fn()} />)
    expect(underlined(container)).toEqual(['B is said'])
    const [first1, second1] = screen.getAllByRole('button', { name: /^Source 1,/ })
    expect(isWarn(first1)).toBe(false)                       // claim 0: unchanged
    expect(isWarn(second1)).toBe(true)                       // claim 1's markers 1 and 3
    expect(isWarn(screen.getByRole('button', { name: /^Source 3,/ }))).toBe(true)
    expect(isWarn(screen.getByRole('button', { name: /^Source 2,/ }))).toBe(false)   // claim 2: unchanged
    expect(screen.getAllByRole('button', { name: 'Why this is underlined' })).toHaveLength(1)
    // the "!" comes right after the claim's last marker, in the same no-wrap group
    const marker3 = screen.getByRole('button', { name: /^Source 3,/ })
    expect(marker3.compareDocumentPosition(flag()) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(marker3.closest('[class*="glue"]')).toContainElement(flag())
    expect(seen(container.querySelector('p')!)).toBe('A is true\u00A01. B is said\u00A013!. C\u00A02.')
  })

  it('the "!" is a button that opens and closes the tip with click, Enter and Esc, and names itself', async () => {
    const user = userEvent.setup()
    render(<AnswerMessage message={abc([1])} onSelectCitation={vi.fn()} />)
    const button = flag()
    expect(button).toHaveAttribute('aria-expanded', 'false')
    expect(tip([1, 3])).not.toBeVisible()

    await user.click(button)
    expect(button).toHaveAttribute('aria-expanded', 'true')
    expect(tip([1, 3])).toBeVisible()
    await user.click(button)
    expect(button).toHaveAttribute('aria-expanded', 'false')
    expect(tip([1, 3])).not.toBeVisible()

    await user.keyboard('{Enter}')
    expect(button).toHaveAttribute('aria-expanded', 'true')
    await user.keyboard('{Enter}')
    expect(button).toHaveAttribute('aria-expanded', 'false')
    await user.keyboard(' ')
    expect(button).toHaveAttribute('aria-expanded', 'true')
    await user.keyboard('{Escape}')
    expect(button).toHaveAttribute('aria-expanded', 'false')
    expect(tip([1, 3])).not.toBeVisible()
    expect(button).toHaveFocus()
  })

  it('Enter on a tip that keyboard focus opened closes it, and the next Enter opens it again', async () => {
    const user = userEvent.setup()
    render(<AnswerMessage message={abc([1])} onSelectCitation={vi.fn()} />)
    act(() => flag().focus())
    expect(flag()).toHaveAttribute('aria-expanded', 'true')     // focus peeks
    expect(tip([1, 3])).toBeVisible()
    await user.keyboard('{Enter}')
    expect(flag()).toHaveAttribute('aria-expanded', 'false')    // the first key press does something visible
    expect(tip([1, 3])).not.toBeVisible()
    await user.keyboard('{Enter}')
    expect(flag()).toHaveAttribute('aria-expanded', 'true')
    expect(tip([1, 3])).toBeVisible()
    await user.keyboard(' ')
    expect(flag()).toHaveAttribute('aria-expanded', 'false')
    act(() => flag().blur())
    act(() => flag().focus())                                   // focus comes back: it peeks again
    expect(flag()).toHaveAttribute('aria-expanded', 'true')
  })

  it('Esc closes a tip that hover opened, keeps focus where it was, and it stays closed until the pointer comes back', async () => {
    const user = userEvent.setup()
    render(<><button type="button">elsewhere</button><AnswerMessage message={abc([1])} onSelectCitation={vi.fn()} /></>)
    const elsewhere = screen.getByRole('button', { name: 'elsewhere' })
    act(() => elsewhere.focus())
    await user.hover(flag())
    expect(flag()).toHaveAttribute('aria-expanded', 'true')
    await user.keyboard('{Escape}')
    expect(flag()).toHaveAttribute('aria-expanded', 'false')
    expect(tip([1, 3])).not.toBeVisible()
    expect(elsewhere).toHaveFocus()
    await user.hover(flag())                                     // still over it: stays closed
    expect(flag()).toHaveAttribute('aria-expanded', 'false')
    await user.unhover(flag())
    await waitFor(() => expect(flag()).toHaveAttribute('aria-expanded', 'false'))
    await new Promise((r) => setTimeout(r, 200))                 // the hide delay passes: the pointer really left
    await user.hover(flag())
    expect(flag()).toHaveAttribute('aria-expanded', 'true')
  })

  it('screen readers get the warning without opening anything', () => {
    const { container } = render(<AnswerMessage message={abc([1])} onSelectCitation={vi.fn()} />)
    expect(flag()).toHaveAccessibleName('Why this is underlined')
    expect(flag()).toHaveAttribute('aria-expanded', 'false')
    expect(flag()).toHaveAccessibleDescription(tipText([1, 3]))              // closed, and still described
    expect(tip([1, 3])).toHaveAttribute('aria-hidden', 'true')                // never read a second time as content
    // right after the underlined words, hidden on screen, read by screen readers
    const words = container.querySelector('[class*="unconfirmed"]')!
    const note = words.nextElementSibling!
    expect(note.className).toMatch(/srOnly/)
    expect(note.textContent!.trim()).toBe(UNCONFIRMED_NOTE)
    expect(note).not.toHaveAttribute('aria-hidden')
    expect(container.querySelectorAll('[class*="srOnly"]')).toHaveLength(1)   // once per claim
  })

  it('the tip also shows on hover and on keyboard focus', async () => {
    const user = userEvent.setup()
    render(<AnswerMessage message={abc([1])} onSelectCitation={vi.fn()} />)
    await user.hover(flag())
    expect(tip([1, 3])).toBeVisible()
    await user.unhover(flag())
    await waitFor(() => expect(tip([1, 3])).not.toBeVisible())
    act(() => flag().focus())
    expect(flag()).toHaveAttribute('aria-expanded', 'true')
    expect(tip([1, 3])).toBeVisible()
    act(() => flag().blur())
    expect(flag()).toHaveAttribute('aria-expanded', 'false')
  })

  it('one amber line under the answer says how many and is plain text', () => {
    const { container, rerender } = render(<AnswerMessage message={abc([1])} onSelectCitation={vi.fn()} />)
    const line = screen.getByText(summaryText(1))
    expect(line.tagName).toBe('P')
    expect(line.className).toMatch(/checkNote/)
    expect(within(line).queryAllByRole('button')).toHaveLength(0)
    expect(line.querySelector('a, button')).toBeNull()
    expect(line.querySelector('[aria-hidden="true"]')).not.toBeNull()   // the icon is hidden from screen readers
    expect(container.lastElementChild!.lastElementChild).toBe(line)    // under the answer's text
    rerender(<AnswerMessage message={abc([0, 1])} onSelectCitation={vi.fn()} />)
    expect(screen.getByText(summaryText(2))).toBeInTheDocument()
    expect(screen.queryByText(summaryText(1))).toBeNull()
    expect(screen.getAllByRole('button', { name: 'Why this is underlined' })).toHaveLength(2)
  })

  it('a failed check shows only "This answer wasn\'t checked."', () => {
    const { container } = render(<AnswerMessage message={answer(ABC, abcCites, { check: { state: 'failed', claims: [] } })} onSelectCitation={vi.fn()} />)
    expect(screen.getByText(NOT_CHECKED)).toBeInTheDocument()
    expect(underlined(container)).toEqual([])
    expect(screen.queryByRole('button', { name: 'Why this is underlined' })).toBeNull()
    expect(screen.queryByText(/couldn't be confirmed/)).toBeNull()
    expect(screen.getAllByRole('button', { name: /^Source/ }).some(isWarn)).toBe(false)
  })

  it('an old answer (check null) and a refusal show no warning and no line', () => {
    const { container, rerender } = render(<AnswerMessage message={answer(ABC, abcCites)} onSelectCitation={vi.fn()} />)
    const nothingExtra = () => {
      expect(underlined(container)).toEqual([])
      expect(screen.queryByRole('button', { name: 'Why this is underlined' })).toBeNull()
      expect(screen.queryByText(/couldn't be confirmed|wasn't checked/)).toBeNull()
    }
    nothingExtra()
    rerender(<AnswerMessage message={answer('Not found in your documents.', [], { refused: true, check: { state: 'failed', claims: [] } })} onSelectCitation={vi.fn()} />)
    nothingExtra()
    rerender(<AnswerMessage message={{ ...abc([1]), refused: true }} onSelectCitation={vi.fn()} />)
    nothingExtra()
  })

  it('all supported: nothing extra is shown', () => {
    const { container } = render(<AnswerMessage message={abc([])} onSelectCitation={vi.fn()} />)
    expect(underlined(container)).toEqual([])
    expect(screen.queryByRole('button', { name: 'Why this is underlined' })).toBeNull()
    expect(screen.queryByText(/couldn't be confirmed|wasn't checked/)).toBeNull()
    expect(screen.getAllByRole('button', { name: /^Source/ }).some(isWarn)).toBe(false)
    expect(container.querySelector('p')!.textContent).toBe('A is true\u00A01. B is said\u00A013. C\u00A02.')
  })

  it('a non-BMP character before the claim: the underline still covers exactly its words', () => {
    const text = 'Let 𝑥 be 2 😀 [1]. Then 𝑥² is 4 [2].'
    const { container } = render(<AnswerMessage onSelectCitation={vi.fn()} message={answer(text, [cite(1), cite(2)], {
      check: claims(text, [['Let 𝑥 be 2 😀', [1], true], ['Then 𝑥² is 4', [2], false]]),
    })} />)
    expect(underlined(container)).toEqual(['Then 𝑥² is 4'])
  })

  it('a span that does not fit is not underlined, still counted, and nothing is logged', () => {
    const spies = (['log', 'warn', 'error'] as const).map((m) => vi.spyOn(console, m).mockImplementation(() => {}))
    try {
      const check = claims(ABC, [['A is true', [1], true], ['B is said', [1, 3], false], ['C', [2], false]])
      check.claims[1] = { ...check.claims[1], end: 500 }                          // past the end
      check.claims[2] = { ...check.claims[2], start: check.claims[2].start - 2 }   // would underline ". C"
      const { container } = render(<AnswerMessage message={answer(ABC, abcCites, { check })} onSelectCitation={vi.fn()} />)
      expect(underlined(container)).toEqual([])
      expect(screen.queryByRole('button', { name: 'Why this is underlined' })).toBeNull()
      expect(screen.getByText(summaryText(2))).toBeInTheDocument()
      for (const spy of spies) expect(spy).not.toHaveBeenCalled()
    } finally {
      spies.forEach((s) => s.mockRestore())
    }
  })

  it('a claim that runs over a blank line is underlined in each paragraph, the "!" after its marker', () => {
    const text = 'Key terms\n\nliability means fault [1].'
    const { container } = render(<AnswerMessage onSelectCitation={vi.fn()} message={answer(text, [cite(1)], {
      check: claims(text, [['Key terms\n\nliability means fault', [1], false]]),
    })} />)
    expect(underlined(container)).toEqual(['Key terms', 'liability means fault'])
    expect(screen.getByRole('button', { name: /^Source 1,/ }).closest('[class*="glue"]')).toContainElement(flag())
  })
})

describe('UserMessage', () => {
  it('shows "Searched for" only when the question was rewritten', () => {
    const { rerender } = render(<UserMessage text="who does it apply to" searchQuestion="Who does strict liability apply to?" />)
    expect(screen.getByText('Searched for: Who does strict liability apply to?')).toBeInTheDocument()
    rerender(<UserMessage text="What is strict liability" searchQuestion="What is strict liability?" />)
    expect(screen.queryByText(/Searched for/)).not.toBeInTheDocument()
  })
})

describe('PendingAnswer', () => {
  it('adds the still-working line after 5 seconds', () => {
    vi.useFakeTimers()
    render(<PendingAnswer />)
    expect(screen.getByText('Ery is reading your documents…')).toBeInTheDocument()
    expect(screen.queryByText(/Still working/)).not.toBeInTheDocument()
    act(() => { vi.advanceTimersByTime(5000) })
    expect(screen.getByText('Still working. This can take up to 15 seconds.')).toBeInTheDocument()
  })
})

describe('sources', () => {
  it('a source whose document was deleted says so', () => {
    render(<SourceCard citation={cite(1, { document_id: null, chunk_id: null })} active={false} />)
    expect(screen.getByText('Source removed')).toBeInTheDocument()
  })

  it('a card shows file, page and the exact excerpt', () => {
    render(<SourceCard citation={cite(2)} active={false} />)
    expect(screen.getByText('ethics.pdf')).toBeInTheDocument()
    expect(screen.getByText('p. 8')).toBeInTheDocument()
    expect(screen.getByText(/found liable even if/)).toBeInTheDocument()
  })

  it.each(['panel', 'inline'] as const)('the %s view always tells you to check the page', (layout) => {
    render(<SourcesPanel citations={[cite(1)]} activeN={undefined} layout={layout} />)
    expect(screen.getByText('Check the cited page before relying on an answer.')).toBeInTheDocument()
  })

  it('the inline view says how many sources and starts open', () => {
    render(<SourcesPanel citations={[cite(1), cite(2)]} activeN={undefined} layout="inline" />)
    expect(screen.getByText('Sources (2)')).toBeInTheDocument()
    expect(screen.getAllByText(/found liable/)[0]).toBeVisible()   // open by default: excerpts visible
  })

  // Review fix: the login example shows a highlighted card; scrolling to it on first display pulled the phone
  // login page away from the form. Scroll only when the reader picks a citation.
  it('scrolls to a card only when a citation is picked, never on first display', () => {
    const scroll = vi.fn()
    Element.prototype.scrollIntoView = scroll
    try {
      const { rerender } = render(<SourcesPanel citations={[cite(1), cite(2)]} activeN={1} layout="inline" />)
      expect(scroll).not.toHaveBeenCalled()
      rerender(<SourcesPanel citations={[cite(1), cite(2)]} activeN={2} layout="inline" />)
      expect(scroll).toHaveBeenCalledTimes(1)
    } finally {
      delete (Element.prototype as Partial<Element>).scrollIntoView
    }
  })
})

describe('SourceCard: evidence (Task 3)', () => {
  const BP = 'Blood pressure is measured in millimetres of mercury. Normal adult blood pressure is defined as a systolic ' +
    'pressure below 120 mmHg and a diastolic pressure below 80 mmHg. Readings vary with posture and time of day.'
  const bpCite = cite(1, { document_id: 'd1', page: 112, excerpt: BP })
  const bpAnswer = answer('Normal adult blood pressure is a systolic reading below 120 mmHg and a diastolic reading below 80 mmHg [1].', [bpCite], { id: 'a1' })
  const card = (c: Citation, a: ChatMessage = bpAnswer) =>
    render(<MemoryRouter><SourceCard citation={c} active={false} answer={a} conversationId="c1" /></MemoryRouter>)

  it('marks every supporting sentence and starts the excerpt at the first', async () => {
    const { container } = card(bpCite)
    const marks = container.querySelectorAll('mark')
    expect(marks).toHaveLength(1)
    expect(marks[0]).toHaveTextContent(/^Normal adult blood pressure is defined/)
    expect(screen.queryByText(/measured in millimetres/)).toBeNull()
    await userEvent.click(screen.getByRole('button', { name: 'Show whole passage' }))
    expect(screen.getByText(/measured in millimetres/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Show less' })).toBeInTheDocument()
  })

  it('a card with no clear match shows the excerpt as today', () => {
    const { container } = card(bpCite, answer('Volcanoes erupt [1].', [bpCite]))
    expect(container.querySelector('mark')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Show whole passage' })).toBeNull()
    expect(screen.getByText(/measured in millimetres/)).toBeInTheDocument()
  })

  it('Open page links to the Reader with the chat context', () => {
    card(bpCite)
    expect(screen.getByRole('link', { name: 'Open page 112' })).toHaveAttribute('href', '/documents/d1?page=112&chat=c1&answer=a1&n=1')
  })

  it('a removed source has no Open page link', () => {
    card({ ...bpCite, document_id: null })
    expect(screen.queryByRole('link', { name: /Open page/ })).toBeNull()
  })
})

describe('Composer', () => {
  it('Enter sends, Shift+Enter adds a line, blank never sends', async () => {
    const onSend = vi.fn()
    const user = userEvent.setup()
    render(<Composer onSend={onSend} disabled={false} />)
    const box = screen.getByRole('textbox', { name: 'Ask about your documents' })
    await user.type(box, '   {Enter}')
    expect(onSend).not.toHaveBeenCalled()
    await user.type(box, 'What is{Shift>}{Enter}{/Shift}strict liability?{Enter}')
    expect(onSend).toHaveBeenCalledWith('What is\nstrict liability?')
    expect(box).toHaveValue('')
  })

  it('cannot send while disabled', async () => {
    const onSend = vi.fn()
    render(<Composer onSend={onSend} disabled />)
    expect(screen.getByRole('button', { name: 'Ask' })).toBeDisabled()
  })
})
