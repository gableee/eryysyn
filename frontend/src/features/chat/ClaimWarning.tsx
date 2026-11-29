import { useEffect, useId, useRef, useState, type KeyboardEvent, type MouseEvent } from 'react'
import styles from './Chat.module.css'
import { tipText } from './checkCopy'

const HIDE_DELAY = 150   // ms: time to move the pointer from the "!" onto its tip (WCAG 1.4.13, hoverable)

/**
 * The "!" after a sentence its cited passage couldn't confirm, with the reason as a tip.
 *
 * The tip peeks on hover and on focus, and a click or tap pins it open; the next click closes it. Pinning (not a
 * plain toggle) is what makes a tap work: a tap also fires focus, which would open the tip and let the click
 * close it again in the same gesture. A KEYBOARD click (Enter/Space, detail 0) on a tip that focus opened closes
 * it, so the first key press always does something. Esc closes it however it was opened (WCAG 1.4.13), and it
 * stays closed until the pointer comes back in or focus comes back.
 *
 * Screen readers: the reason is the button's description at all times (aria-describedby), so nothing has to be
 * opened to hear it. The tip node is always there (hidden when closed) and aria-hidden, so its text is read once,
 * as that description, never a second time as page content when it opens.
 */
export function ClaimWarning({ cites }: { cites: number[] }) {
  const id = useId()
  const wrap = useRef<HTMLSpanElement>(null)
  const hideTimer = useRef<number | undefined>(undefined)
  const [pinned, setPinned] = useState(false)
  const [hovered, setHovered] = useState(false)
  const [focused, setFocused] = useState(false)
  const [dismissed, setDismissed] = useState(false)   // closed by click, key or Esc: no peek until pointer/focus return
  const shown = pinned || ((hovered || focused) && !dismissed)

  useEffect(() => () => window.clearTimeout(hideTimer.current), [])

  // Pinned and the button lost no focus (Safari doesn't focus buttons on click): a press outside closes it.
  useEffect(() => {
    if (!pinned) return
    const outside = (e: PointerEvent) => { if (!wrap.current?.contains(e.target as Node)) setPinned(false) }
    document.addEventListener('pointerdown', outside)
    return () => document.removeEventListener('pointerdown', outside)
  }, [pinned])

  // Esc closes a tip that hover (or a pin) opened while focus is somewhere else; focus is not moved.
  useEffect(() => {
    if (!shown || focused) return
    const esc = (e: globalThis.KeyboardEvent) => {
      if (e.key !== 'Escape') return
      setPinned(false)
      setDismissed(true)
    }
    document.addEventListener('keydown', esc)
    return () => document.removeEventListener('keydown', esc)
  }, [shown, focused])

  function close() {
    setPinned(false)
    setDismissed(true)
  }
  const onClick = (e: MouseEvent) => {
    if (pinned || (e.detail === 0 && shown)) close()   // detail 0: Enter/Space, not a pointer
    else { setPinned(true); setDismissed(false) }
  }
  const onKeyDown = (e: KeyboardEvent) => {
    if (e.key !== 'Escape' || !shown) return
    e.stopPropagation()   // Esc closes the tip first, not a panel around it; focus stays on the button
    close()
  }

  return (
    <span ref={wrap} className={styles.flagWrap}
      onMouseEnter={() => { window.clearTimeout(hideTimer.current); setHovered(true); setDismissed(false) }}
      onMouseLeave={() => { hideTimer.current = window.setTimeout(() => setHovered(false), HIDE_DELAY) }}>
      <button type="button" className={styles.flag} aria-label="Why this is underlined" aria-expanded={shown}
        aria-describedby={id} onClick={onClick} onKeyDown={onKeyDown}
        onFocus={() => { setFocused(true); setDismissed(false) }}
        onBlur={() => { setFocused(false); setPinned(false) }}>
        <span aria-hidden="true">!</span>
      </button>
      <span id={id} className={styles.tip} hidden={!shown} aria-hidden="true">{tipText(cites)}</span>
    </span>
  )
}
