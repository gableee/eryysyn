// The colours are checked by code, not by eye: WCAG 2.2 AA needs text >= 4.5:1 and
// control borders / focus rings >= 3:1, in light AND dark.
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

const here = resolve(process.cwd(), 'src/styles')
const tokens = readFileSync(resolve(here, 'tokens.css'), 'utf8')
const base = readFileSync(resolve(here, 'base.css'), 'utf8')

/** The hex values declared inside the block whose selector contains `selector`. */
function block(selector: string): Record<string, string> {
  const start = tokens.indexOf(selector)
  if (start < 0) throw new Error(`no block for ${selector}`)
  const body = tokens.slice(tokens.indexOf('{', start) + 1, tokens.indexOf('}', start))
  return Object.fromEntries([...body.matchAll(/(--[\w-]+)\s*:\s*(#[0-9a-fA-F]{6})/g)].map((m) => [m[1], m[2]]))
}

function luminance(hex: string): number {
  const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255)
    .map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4))
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}

function contrast(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x)
  return (hi + 0.05) / (lo + 0.05)
}

describe.each([
  ['light', 'html[data-mode="light"]'],
  ['dark', 'html[data-mode="dark"]'],
])('%s mode', (_mode, selector) => {
  const t = block(selector)
  it.each([
    ['--ink', '--surface', 4.5],
    ['--ink', '--bg', 4.5],
    ['--ink', '--hl', 4.5],              // the evidence mark (Task 3)
    ['--muted', '--surface', 4.5],
    ['--muted', '--bg', 4.5],
    ['--muted', '--side', 4.5],
    ['--on-accent', '--accent', 4.5],
    ['--accent', '--surface', 4.5],
    ['--err', '--surface', 4.5],
    ['--warn', '--surface', 4.5],
    ['--warn', '--warn-soft', 4.5],       // the claim checker's amber chips, "!" and line
    ['--warn-soft', '--warn', 4.5],       // an open "!" / an active amber chip: the colours swap
    ['--ok', '--surface', 4.5],
    ['--line-strong', '--surface', 3],
    ['--accent', '--soft', 3],            // the hidden-instruction check's progress bar: fill on its track
    ['--focus', '--bg', 3],
    ['--focus', '--surface', 3],
  ])('%s on %s is at least %s:1', (fg, bg, min) => {
    expect(t[fg], `${fg} missing`).toBeDefined()
    expect(t[bg], `${bg} missing`).toBeDefined()
    expect(contrast(t[fg], t[bg])).toBeGreaterThanOrEqual(min as number)
  })
})

describe("the Reader's fixed amber (PDF pages are white in both themes)", () => {
  const css = readFileSync(resolve(process.cwd(), 'src/features/reader/Reader.module.css'), 'utf8')
  const light = block('html[data-mode="light"]')
  it('uses the light --warn on --warn-soft for the tag, and that pair has AA contrast', () => {
    const tag = css.slice(css.indexOf('.flagTag'))
    expect(tag).toContain(`background: ${light['--warn-soft']}`)
    expect(tag).toContain(`color: ${light['--warn']}`)
    expect(contrast(light['--warn'], light['--warn-soft'])).toBeGreaterThanOrEqual(4.5)
  })
  it('the mark underline is the light --warn, readable on white', () => {
    expect(css.slice(css.indexOf('.flagMark'))).toContain(light['--warn'])
    expect(contrast(light['--warn'], '#FFFFFF')).toBeGreaterThanOrEqual(4.5)
  })
})

describe('base.css', () => {
  it('lets long words wrap instead of overflowing', () => {
    expect(base).toContain('overflow-wrap: anywhere')
  })
  it('turns motion off for people who ask for less motion', () => {
    expect(base).toContain('prefers-reduced-motion')
  })
})

describe('focus on the question box', () => {
  // The textarea hides its own outline, so the whole composer must show the 2px focus ring instead
  // (found in the keyboard-only check: the box had only a 1px colour change).
  it('the composer shows the focus ring while its textarea has focus', () => {
    const css = readFileSync(resolve(process.cwd(), 'src/features/chat/Chat.module.css'), 'utf8')
    const rule = css.match(/\.composer:focus-within\s*\{([^}]*)\}/)?.[1] ?? ''
    expect(rule).toMatch(/outline:\s*2px solid var\(--focus\)/)
  })
})

describe('the claim checker\'s line under the answer', () => {
  // Design rule: no coloured side stripe as an accent; the line gets a full 1px border and a tinted background.
  it('has a full border and the amber tint, never a thick left or right border', () => {
    const css = readFileSync(resolve(process.cwd(), 'src/features/chat/Chat.module.css'), 'utf8')
    const rule = css.match(/^\.checkNote\s*\{([^}]*)\}/m)?.[1] ?? ''
    expect(rule).toMatch(/(^|[\s;])border:\s*1px solid/)
    expect(rule).toMatch(/background:\s*var\(--warn-soft\)/)
    expect(rule).toMatch(/color:\s*var\(--warn\)/)
    expect(css).not.toMatch(/border-(left|right|inline-start|inline-end)(-width)?:\s*([2-9]|\d{2,})px/)
  })
})

describe('phone: the question box is never under the tab bar', () => {
  // Found in the critique on the real app: composer and tab bar were both sticky at bottom: 0.
  it('the composer dock sits above the tabs (their height comes from the shell)', () => {
    const chat = readFileSync(resolve(process.cwd(), 'src/features/chat/Chat.module.css'), 'utf8')
    const shell = readFileSync(resolve(process.cwd(), 'src/app/AppShell.module.css'), 'utf8')
    expect(chat.match(/^\.composerDock\s*\{([^}]*)\}/m)?.[1]).toMatch(/bottom:\s*var\(--tabs-h,\s*0px\)/)
    expect(shell).toMatch(/--tabs-h:\s*calc\(57px \+ env\(safe-area-inset-bottom\)\)/)
  })
})
