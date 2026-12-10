import { CircleAlert, CircleCheck, CirclePause, FileText, LoaderCircle, ShieldOff, ShieldQuestionMark, Trash2 } from 'lucide-react'
import { motion, useReducedMotion } from 'motion/react'
import { useId, useState } from 'react'
import { Link } from 'react-router'
import { Button } from '../../shared/ui/Button'
import { InlineConfirm } from '../../shared/ui/InlineConfirm'
import { readerPath } from '../../shared/readerPath'
import {
  CHECKING_TEXT, JUDGE_OFF_DIGEST, NOT_RESPONDING, pagesText, PAUSED_FOR_ANSWERS, progressText, uncheckedPagesText,
} from '../chat/injectionCopy'
import { formatAdded } from './formatAdded'
import { NO_TEXT_NOTE, NO_TEXT_STATUS } from './readableCopy'
import styles from './Library.module.css'
import type { DocumentCheck, LibraryDocument, UploadingDocument } from './types'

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

  // indexed, but a scanned PDF: "Ready" would be untrue, the student would think the answer is just not in the file
  const noText = 'readable' in doc && doc.readable === false && doc.status === 'indexed'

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
      <Status status={doc.status} stuck={doc.status === 'uploaded' && !!onRetry} noText={noText} />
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
      {noText && <p className={styles.flagNote}><span className={styles.flagMark} aria-hidden="true">!</span>{NO_TEXT_NOTE}</p>}
      {'flagged_pages' in doc && doc.flagged_pages && doc.flagged_pages.length > 0 && (
        <p className={styles.flagNote}><span className={styles.flagMark} aria-hidden="true">!</span>{pagesText(doc.flagged_pages)}</p>
      )}
      {'check' in doc && doc.check && <CheckLines check={doc.check} indexed={doc.status === 'indexed'} />}
    </motion.li>
  )
}

function Status({ status, stuck, noText }: { status: LibraryDocument['status'] | 'uploading'; stuck?: boolean; noText?: boolean }) {
  if (noText) return <span className={`${styles.status} ${styles.warn}`}><CircleAlert size={16} aria-hidden="true" />{NO_TEXT_STATUS}</span>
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

/**
 * The background check for hidden instructions, under the row (full width). While it runs: a heading, a bar and the
 * same numbers as text. Paused: why, and nothing else (no bar, no stale estimate). Done or off by the setting: nothing.
 * A document still being read shows only the reading status: its check has not really started.
 */
function CheckLines({ check, indexed }: { check: DocumentCheck; indexed: boolean }) {
  const headingId = useId()
  const paused = check.worker === 'paused_answers' || check.worker === 'not_responding'
  const percent = check.total > 0 ? Math.min(100, (check.checked / check.total) * 100) : 0
  const progress = progressText(check.checked, check.total, check.seconds_left)
  return (
    <>
      {indexed && check.state === 'checking' && (paused ? (
        <p className={styles.checkLine}>
          {check.worker === 'paused_answers'
            ? <><CirclePause size={16} aria-hidden="true" className={styles.checkIcon} />{PAUSED_FOR_ANSWERS}</>
            : <><CircleAlert size={16} aria-hidden="true" className={styles.checkIcon} />{NOT_RESPONDING}</>}
        </p>
      ) : (
        <div className={styles.checking}>
          <p id={headingId} className={styles.checkLine}>
            <LoaderCircle size={16} aria-hidden="true" className={`${styles.checkIcon} ${styles.spin}`} />{CHECKING_TEXT}
          </p>
          <div className={styles.progressRow}>
            <div role="progressbar" aria-labelledby={headingId} aria-valuemin={0} aria-valuemax={check.total}
              aria-valuenow={check.checked} aria-valuetext={progress} className={styles.bar}>
              <span className={styles.barFill} style={{ width: `${percent}%` }} />
            </div>
            <span className={styles.progressText}>{progress}</span>
          </div>
        </div>
      ))}
      {check.state === 'off' && check.worker === 'off_digest' && (
        <p className={styles.checkLine}><ShieldOff size={16} aria-hidden="true" className={styles.checkIcon} />{JUDGE_OFF_DIGEST}</p>
      )}
      {check.failed_pages.length > 0 && (
        <p className={styles.checkLine}>
          <ShieldQuestionMark size={16} aria-hidden="true" className={styles.checkIcon} />{uncheckedPagesText(check.failed_passages, check.failed_pages)}
        </p>
      )}
    </>
  )
}
