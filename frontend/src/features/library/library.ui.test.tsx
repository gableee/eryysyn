import { render as rtlRender, screen } from '@testing-library/react'
import type { ReactNode } from 'react'
import { MemoryRouter } from 'react-router'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { DocumentRow } from './DocumentRow'
import { NO_TEXT_NOTE, NO_TEXT_STATUS } from './readableCopy'
import { pollInterval } from './hooks'
import { EmptyLibrary } from './EmptyLibrary'
import { UploadZone } from './UploadZone'
import { MAX_UPLOAD_BYTES, validateFile } from './validateFile'
import type { DocumentCheck, LibraryDocument } from './types'

// rows link to the Reader (Task 4), so every render needs a router
const render = (ui: ReactNode) => rtlRender(<MemoryRouter>{ui}</MemoryRouter>)

const file = (name: string, type: string, bytes = 10) => {
  const f = new File(['x'], name, { type })
  Object.defineProperty(f, 'size', { value: bytes })
  return f
}
const doc = (status: LibraryDocument['status'], filename = 'Vital Signs, ch. 12.pdf'): LibraryDocument =>
  ({ id: 'd1', filename, status, created_at: '2026-11-22T10:00:00Z' })

describe('validateFile', () => {
  it.each([
    ['notes.pdf', 'application/pdf', 1000, null],
    ['NOTES.PDF', '', 1000, null],                                   // some systems send no type
    ['photo.png', 'image/png', 1000, 'Only PDF files for now.'],
    ['big.pdf', 'application/pdf', MAX_UPLOAD_BYTES + 1, 'This file is over 20 MB.'],
  ])('%s (%s, %i bytes) -> %s', (name, type, bytes, expected) => {
    expect(validateFile(file(name, type, bytes))).toBe(expected)
  })

  it('the limit is the backend one: 20 MB', () => {
    expect(MAX_UPLOAD_BYTES).toBe(20 * 1024 * 1024)
  })
})

describe('DocumentRow: text that looks like instructions to an AI', () => {
  const flagged = (pages: number[] | null | undefined): LibraryDocument => ({ ...doc('indexed'), flagged_pages: pages })
  it('shows the line as real text for flagged pages', () => {
    const { rerender } = render(<DocumentRow doc={flagged([7])} />)
    expect(screen.getByText('Page 7 contains text that looks like instructions to an AI.')).toBeInTheDocument()
    rerender(<MemoryRouter><DocumentRow doc={flagged([7, 12])} /></MemoryRouter>)
    expect(screen.getByText('Pages 7 and 12 contain text that looks like instructions to an AI.')).toBeInTheDocument()
    rerender(<MemoryRouter><DocumentRow doc={flagged([7, 12, 15])} /></MemoryRouter>)
    expect(screen.getByText('Pages 7, 12 and 15 contain text that looks like instructions to an AI.')).toBeInTheDocument()
  })
  it.each([[null], [[]]])('shows nothing for %j', (pages) => {
    const { container } = render(<DocumentRow doc={flagged(pages)} />)
    expect(container).not.toHaveTextContent('instructions to an AI')
  })
  it('shows nothing when the backend sends no flagged_pages at all', () => {
    const { container } = render(<DocumentRow doc={doc('indexed')} />)   // the fixture has no such field
    expect(container).not.toHaveTextContent('instructions to an AI')
  })
})

describe('DocumentRow: a PDF with no readable text (scanned)', () => {
  const scanned = (readable: boolean | null | undefined, status: LibraryDocument['status'] = 'indexed'): LibraryDocument =>
    ({ ...doc(status), readable })
  it('says so, in words, instead of Ready', () => {
    render(<DocumentRow doc={scanned(false)} />)
    expect(screen.getByText(NO_TEXT_STATUS)).toBeInTheDocument()
    expect(screen.getByText(NO_TEXT_NOTE)).toBeInTheDocument()
    expect(screen.queryByText('Ready')).not.toBeInTheDocument()
  })
  it.each([[true], [null], [undefined]])('shows Ready and no note when readable is %s', (readable) => {
    render(<DocumentRow doc={scanned(readable)} />)
    expect(screen.getByText('Ready')).toBeInTheDocument()
    expect(screen.queryByText(NO_TEXT_NOTE)).not.toBeInTheDocument()
  })
  it('a failed document keeps its own message, never the no-text one', () => {
    render(<DocumentRow doc={scanned(false, 'failed')} />)
    expect(screen.getByText("Couldn't read it")).toBeInTheDocument()
    expect(screen.queryByText(NO_TEXT_NOTE)).not.toBeInTheDocument()
  })
  it('the note names a reason and what the student can do', () => {
    expect(NO_TEXT_NOTE).toMatch(/scanned/i)
    expect(NO_TEXT_NOTE).toMatch(/text/i)
  })
})

describe('DocumentRow', () => {
  it('ready shows an icon and text, not colour only', () => {
    render(<DocumentRow doc={doc('indexed')} />)
    expect(screen.getByText('Ready')).toBeInTheDocument()
  })

  it('failed offers Try again', async () => {
    const onRetry = vi.fn()
    render(<DocumentRow doc={doc('failed')} onRetry={onRetry} />)
    expect(screen.getByText("Couldn't read it")).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(onRetry).toHaveBeenCalledTimes(1)
  })

  it('delete asks before deleting', async () => {
    const onDelete = vi.fn()
    const user = userEvent.setup()
    render(<DocumentRow doc={doc('indexed')} onDelete={onDelete} />)
    await user.click(screen.getByRole('button', { name: 'Delete Vital Signs, ch. 12.pdf' }))
    expect(onDelete).not.toHaveBeenCalled()
    expect(screen.getByText('Delete Vital Signs, ch. 12.pdf? Answers that cite it will show "Source removed".')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Delete' }))
    expect(onDelete).toHaveBeenCalledTimes(1)
  })

  it('cancel keeps the document', async () => {
    const onDelete = vi.fn()
    const user = userEvent.setup()
    render(<DocumentRow doc={doc('indexed')} onDelete={onDelete} />)
    await user.click(screen.getByRole('button', { name: 'Delete Vital Signs, ch. 12.pdf' }))
    await user.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(onDelete).not.toHaveBeenCalled()
    expect(screen.getByText('Ready')).toBeInTheDocument()
  })

  it('an uploading row shows the long-wait text and no actions', () => {
    render(<DocumentRow doc={{ filename: 'notes.pdf', status: 'uploading' }} />)
    expect(screen.getByText('Uploading and reading… this can take a minute')).toBeInTheDocument()
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
  })

  it('a very long file name is shown in full', () => {
    const long = 'Pharmacology lecture 7 – antihypertensives, beta blockers, ACE inhibitors and diuretics (final).pdf'
    render(<DocumentRow doc={doc('indexed', long)} />)
    expect(screen.getByText(long)).toBeInTheDocument()
  })
})

describe('UploadZone', () => {
  it('a chosen file is passed on', async () => {
    const onFile = vi.fn()
    render(<UploadZone onFile={onFile} disabled={false} />)
    await userEvent.upload(screen.getByLabelText('Choose a file'), file('notes.pdf', 'application/pdf'))
    expect(onFile).toHaveBeenCalledWith(expect.objectContaining({ name: 'notes.pdf' }))
  })

  it('shows the limits and an error in words', () => {
    render(<UploadZone onFile={vi.fn()} disabled={false} error="Only PDF files for now." />)
    expect(screen.getByText('PDF · up to 20 MB')).toBeInTheDocument()
    expect(screen.getByRole('alert')).toHaveTextContent('Only PDF files for now.')
  })

  it('cannot be used while disabled', () => {
    render(<UploadZone onFile={vi.fn()} disabled />)
    expect(screen.getByLabelText('Choose a file')).toBeDisabled()
  })
})

describe('EmptyLibrary', () => {
  it('teaches the first step', () => {
    render(<EmptyLibrary upload={<p>zone</p>} />)
    expect(screen.getByText('After uploading, ask questions in Chat.')).toBeInTheDocument()
    expect(screen.getByText('zone')).toBeInTheDocument()
  })
})

describe('opening a document (Task 4)', () => {
  it("a stored document's name links to the Reader at page 1", () => {
    render(<DocumentRow doc={doc('indexed', 'notes.pdf')} onDelete={vi.fn()} />)
    expect(screen.getByRole('link', { name: 'notes.pdf' })).toHaveAttribute('href', '/documents/d1')
  })

  it('a failed document can still be opened (a scanned PDF is still readable as pages)', () => {
    render(<DocumentRow doc={doc('failed', 'scan.pdf')} onRetry={vi.fn()} onDelete={vi.fn()} />)
    expect(screen.getByRole('link', { name: 'scan.pdf' })).toBeInTheDocument()
  })

  it('a file still uploading has no link (nothing stored yet)', () => {
    render(<DocumentRow doc={{ filename: 'new.pdf', status: 'uploading' }} />)
    expect(screen.queryByRole('link')).toBeNull()
    expect(screen.getByText('new.pdf')).toBeInTheDocument()
  })
})

describe('DocumentRow: the background check for hidden instructions', () => {
  const check = (extra: Partial<DocumentCheck> = {}): DocumentCheck =>
    ({ state: 'checking', checked: 120, total: 252, failed_pages: [], failed_passages: 0, seconds_left: 40, worker: 'running', ...extra })
  const checked = (c: DocumentCheck, status: LibraryDocument['status'] = 'indexed'): LibraryDocument => ({ ...doc(status), check: c })
  const CHECKING = 'Checking for hidden instructions to an AI…'

  it('while checking: the heading, a progress bar with its numbers, and the same numbers as visible text', () => {
    render(<DocumentRow doc={checked(check())} />)
    expect(screen.getByText(CHECKING)).toBeInTheDocument()
    const bar = screen.getByRole('progressbar')
    expect(bar).toHaveAttribute('aria-valuenow', '120')
    expect(bar).toHaveAttribute('aria-valuemin', '0')
    expect(bar).toHaveAttribute('aria-valuemax', '252')
    expect(bar).toHaveAccessibleName(CHECKING)
    expect(screen.getByText('120 of 252 passages · about 40 s')).toBeInTheDocument()
  })

  it('while checking, before a speed is known: estimating time', () => {
    render(<DocumentRow doc={checked(check({ checked: 1, seconds_left: null }))} />)
    expect(screen.getByText('1 of 252 passages · estimating time')).toBeInTheDocument()
    expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '1')
  })

  it('the bar and its numbers move when the next poll brings new numbers', () => {
    const { rerender } = render(<DocumentRow doc={checked(check())} />)
    rerender(<MemoryRouter><DocumentRow doc={checked(check({ checked: 200, seconds_left: 9 }))} /></MemoryRouter>)
    expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '200')
    expect(screen.getByText('200 of 252 passages · about 10 s')).toBeInTheDocument()
  })

  it.each([
    ['paused_answers', 'Paused while you ask questions'],
    ['not_responding', 'Check paused: the AI model is not responding. Retrying…'],
  ] as const)('worker %s: says why it is paused, no bar and no estimate', (worker, text) => {
    const { container } = render(<DocumentRow doc={checked(check({ worker }))} />)
    expect(screen.getByText(text)).toBeInTheDocument()
    expect(screen.queryByRole('progressbar')).toBeNull()
    expect(container).not.toHaveTextContent(CHECKING)
    expect(container).not.toHaveTextContent('passages ·')
  })

  it('done: today\'s row, no bar and no check line', () => {
    const { container } = render(<DocumentRow doc={checked(check({ state: 'done', checked: 252, seconds_left: null, worker: 'idle' }))} />)
    expect(screen.getByText('Ready')).toBeInTheDocument()
    expect(screen.queryByRole('progressbar')).toBeNull()
    expect(container).not.toHaveTextContent('hidden instructions')
  })

  it('off by the setting: nothing new', () => {
    const { container } = render(<DocumentRow doc={checked(check({ state: 'off', checked: 0, seconds_left: null, worker: 'off_setting' }))} />)
    expect(screen.queryByRole('progressbar')).toBeNull()
    expect(container).not.toHaveTextContent('hidden instructions')
  })

  it('off because the model changed: says so, no bar', () => {
    render(<DocumentRow doc={checked(check({ state: 'off', checked: 3, seconds_left: null, worker: 'off_digest' }))} />)
    expect(screen.getByText('The check for hidden instructions is off: its model changed. PDFs are checked with the basic checks only.')).toBeInTheDocument()
    expect(screen.queryByRole('progressbar')).toBeNull()
  })

  it('passages that could not be checked: one line, the count from failed_passages, the pages from failed_pages, in any state', () => {
    const { rerender } = render(<DocumentRow doc={checked(check({ state: 'done', failed_pages: [14], failed_passages: 1, worker: 'idle' }))} />)
    expect(screen.getByText('1 passage (page 14) could not be checked and is not used in answers.')).toBeInTheDocument()
    rerender(<MemoryRouter><DocumentRow doc={checked(check({ state: 'done', failed_pages: [14], failed_passages: 2, worker: 'idle' }))} /></MemoryRouter>)
    expect(screen.getByText('2 passages (page 14) could not be checked and are not used in answers.')).toBeInTheDocument()
    rerender(<MemoryRouter><DocumentRow doc={checked(check({ failed_pages: [14, 30], failed_passages: 3 }))} /></MemoryRouter>)
    expect(screen.getByText('3 passages (pages 14 and 30) could not be checked and are not used in answers.')).toBeInTheDocument()
    expect(screen.getByRole('progressbar')).toBeInTheDocument()   // still checking the rest
  })

  it('a document still being read shows the reading text, not the check', () => {
    render(<DocumentRow doc={checked(check(), 'uploaded')} />)
    expect(screen.queryByRole('progressbar')).toBeNull()
    expect(screen.queryByText(CHECKING)).toBeNull()
  })

  it('a backend from before the check sends no check: nothing new', () => {
    const { container } = render(<DocumentRow doc={doc('indexed')} />)
    expect(screen.queryByRole('progressbar')).toBeNull()
    expect(container).not.toHaveTextContent('hidden instructions')
  })
})

describe('pollInterval: the Library looks again every 5 s while something is still in progress', () => {
  const now = Date.parse('2026-11-22T10:01:00Z')                  // a minute after doc()'s created_at
  const withCheck = (state: DocumentCheck['state'], worker: DocumentCheck['worker'] = 'running'): LibraryDocument =>
    ({ ...doc('indexed'), check: { state, checked: 1, total: 2, failed_pages: [], failed_passages: 0, seconds_left: null, worker } })
  it.each([
    ['no data yet', undefined, false],
    ['all done', [withCheck('done', 'idle'), doc('indexed')], false],
    ['check off', [withCheck('off', 'off_digest')], false],
    ['one still being read', [doc('indexed'), doc('uploaded')], 5000],
    ['one still being checked', [withCheck('done', 'idle'), withCheck('checking')], 5000],
    ['checking, paused for answers (it must notice the pause ending)', [withCheck('checking', 'paused_answers')], 5000],
    ['checking, model not responding (it must notice it come back)', [withCheck('checking', 'not_responding')], 5000],
  ] as const)('%s', (_name, docs, expected) => {
    expect(pollInterval(docs as LibraryDocument[] | undefined, now)).toBe(expected)
  })
  it('a document stuck reading for over 10 minutes does not keep it polling', () => {
    expect(pollInterval([doc('uploaded')], now + 60 * 60_000)).toBe(false)
  })
})
