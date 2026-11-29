import styles from './Chat.module.css'
import type { Citation } from './types'

/**
 * A small numbered button after a claim. Screen readers hear the source, not just "1".
 * warn: the claim it belongs to couldn't be confirmed in its cited passage (amber chip, Task 8).
 */
export function CitationMarker({ citation, active, warn = false, onSelect }:
  { citation: Citation; active: boolean; warn?: boolean; onSelect(): void }) {
  return (
    <button type="button" className={[styles.marker, warn && styles.markerWarn, active && styles.markerActive].filter(Boolean).join(' ')}
      aria-label={`Source ${citation.n}, ${citation.filename} page ${citation.page}`} aria-pressed={active}
      onClick={onSelect}>
      {citation.n}
    </button>
  )
}
