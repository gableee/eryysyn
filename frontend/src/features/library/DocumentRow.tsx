import { CircleAlert, CircleCheck, FileText, LoaderCircle, Trash2 } from 'lucide-react'
import { motion, useReducedMotion } from 'motion/react'
import { useState } from 'react'
import { Link } from 'react-router'
import { Button } from '../../shared/ui/Button'
import { InlineConfirm } from '../../shared/ui/InlineConfirm'
import { readerPath } from '../../shared/readerPath'
import { pagesText } from '../chat/injectionCopy'
import { formatAdded } from './formatAdded'
import styles from './Library.module.css'
import type { LibraryDocument, UploadingDocument } from './types'

type Props = { doc: LibraryDocument | UploadingDocument; onRetry?(): void; onDelete?(): void; busy?: boolean }

/** One document. Status is always an icon AND words, never colour alone. */
export function DocumentRow({ doc, onRetry, onDelete, busy = false }: Props) {
  const [confirming, setConfirming] = useState(false)
  // Rows slide to their new place when one is added or removed (Motion layout animation).
  const reduce = useReducedMotion()
  const motionProps = reduce ? {} : {
    layout: true as const,
    initial: { opacity: 0, y: -6 }, animate: { opacity: 1, y: 0 }, exit: { opacity: 0 },
    transition: { type: 'spring' as const, bounce: 0, duration: 0.25 },
  }

  if (confirming && onDelete) {
    return (
      <motion.li className={styles.row} {...motionProps}>
        <InlineConfirm question={`Delete ${doc.filename}? Answers that cite it will show "Source removed".`} confirmLabel="Delete"
          onConfirm={() => { setConfirming(false); onDelete() }} onCancel={() => setConfirming(false)} />
      </motion.li>
    )
  }

  return (
    <motion.li className={styles.row} {...motionProps}>
      <span className={styles.title}>
        <FileText size={20} aria-hidden="true" className={styles.fileIcon} />
        {/* a stored file opens in the Reader (even a failed one: its pages can still be looked at) */}
        {'id' in doc
          ? <Link to={readerPath({ documentId: doc.id })} className={`${styles.name} ${styles.nameLink}`}>{doc.filename}</Link>
          : <span className={styles.name}>{doc.filename}</span>}
      </span>
      <span className={styles.added}>
        {'created_at' in doc && <><span className={styles.addedLabel}>Added </span>{formatAdded(doc.created_at)}</>}
      </span>
      <Status status={doc.status} stuck={doc.status === 'uploaded' && !!onRetry} />
      <span className={styles.actions}>
        {(doc.status === 'failed' || doc.status === 'uploaded') && onRetry && (
          <Button variant="secondary" onClick={onRetry} busy={busy}>Try again</Button>
        )}
        {doc.status !== 'uploading' && onDelete && (
          // a quiet icon, not a bold word on every row; the name says what it deletes
          <Button variant="quiet" className={styles.iconButton} aria-label={`Delete ${doc.filename}`} title="Delete"
            onClick={() => setConfirming(true)}><Trash2 size={18} aria-hidden="true" /></Button>
        )}
      </span>
      {'flagged_pages' in doc && doc.flagged_pages && doc.flagged_pages.length > 0 && (
        <p className={styles.flagNote}><span className={styles.flagMark} aria-hidden="true">!</span>{pagesText(doc.flagged_pages)}</p>
      )}
    </motion.li>
  )
}

function Status({ status, stuck }: { status: LibraryDocument['status'] | 'uploading'; stuck?: boolean }) {
  if (stuck) return <span className={`${styles.status} ${styles.bad}`}><CircleAlert size={16} aria-hidden="true" />Didn't finish reading</span>
  if (status === 'indexed') return <span className={`${styles.status} ${styles.ok}`}><CircleCheck size={16} aria-hidden="true" />Ready</span>
  if (status === 'failed') return <span className={`${styles.status} ${styles.bad}`}><CircleAlert size={16} aria-hidden="true" />Couldn't read it</span>
  // 'uploading' (in the browser) and 'uploaded' (stored, not indexed yet): both mean "still working"
  return (
    <span className={`${styles.status} ${styles.statusWide}`} aria-live="polite">
      <LoaderCircle size={16} aria-hidden="true" className={styles.spin} />Uploading and reading… this can take a minute
    </span>
  )
}
