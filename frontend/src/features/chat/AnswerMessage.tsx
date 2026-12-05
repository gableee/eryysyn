import { Clock, ShieldQuestionMark } from 'lucide-react'
import { Fragment, type ReactNode } from 'react'
import styles from './Chat.module.css'
import { CitationMarker } from './CitationMarker'
import { ClaimWarning } from './ClaimWarning'
import { NOT_CHECKED, summaryText, UNCONFIRMED_NOTE } from './checkCopy'
import { unconfirmedSpans, type UnconfirmedSpan } from './claimSpans'
import { checkingNote, DATAMARKED, leftOutNote, sourceNote, uncheckedNote } from './injectionCopy'
import { parseCitations, type Segment } from './parseCitations'
import type { ChatMessage, CheckingSource, FlaggedSource } from './types'

/** k: which [n] of this answer was clicked (0 = the first [n]); the k-th [n] belongs to the k-th claim. */
type Props = { message: ChatMessage; onSelectCitation(n: number, k: number): void; activeN?: number }

/**
 * What a paragraph is drawn from: text (underlined or not), markers (amber or not), and the "!" of a claim.
 * Built by laying the claim checker's spans over parseCitations' segments; both use the same offsets.
 */
type Piece =
  | { kind: 'text'; text: string; under: boolean; note?: boolean }   // note: the claim's last underlined piece
  | { kind: 'cite'; n: number; warn: boolean }
  | { kind: 'flag'; cites: number[] }

type TextPiece = Extract<Piece, { kind: 'text' }>

/** Ery's answer. Text and citation buttons only (never HTML). */
export function AnswerMessage({ message, onSelectCitation, activeN }: Props) {
  if (message.refused) {
    return (
      <div className={styles.answer}>
        <p className={styles.refusal}>Not found in your documents.</p>
        <p className={styles.hint}>Try other words, or check the document is in your Library.</p>
        <FlaggedNotes sources={message.flagged_sources} />
        <CheckingNotes sources={message.checking_sources} />
      </div>
    )
  }
  const check = message.check ?? null   // ?? null: a backend from before the checker sends no check
  const byN = new Map(message.citations.map((c) => [c.n, c]))
  const paragraphs = parseCitations(message.content, [...byN.keys()])
  const unconfirmed = check?.state === 'checked' ? check.claims.filter((c) => !c.supported).length : 0
  const pieces = layOver(message.content, paragraphs, unconfirmedSpans(message.content, check))
  const seen = new Map<number, number>()          // how many [n] markers came before, per n
  const nextK = (n: number) => { const k = seen.get(n) ?? 0; seen.set(n, k + 1); return k }
  return (
    <div className={styles.answer}>
      {pieces.map((p, i) => <p key={i}>{renderParagraph(p)}</p>)}
      {unconfirmed > 0 && (
        <p className={styles.checkNote}><span className={styles.flagIcon} aria-hidden="true">!</span>{summaryText(unconfirmed)}</p>
      )}
      <FlaggedNotes sources={message.flagged_sources} />
      <CheckingNotes sources={message.checking_sources} />
      {check?.state === 'failed' && <p className={styles.hint}>{NOT_CHECKED}</p>}
    </div>
  )

  /**
   * The word right before a marker and the marker go into one no-wrap span, so a citation can never
   * wrap onto a line of its own ("…liable" | "[1]" on the next line). For an underlined claim the whole
   * underlined run is that "word": its markers and its "!" stay on the line where the underline ends.
   */
  function renderParagraph(paragraph: Piece[]): ReactNode[] {
    const nodes: ReactNode[] = []
    let texts: TextPiece[] = []   // text since the last marker, not drawn yet
    let glue: ReactNode[] | null = null
    // underlined words, then (screen readers only) what the underline means: sighted and SR users get the same news
    const text = (t: TextPiece, key: string) => (!t.under ? <Fragment key={key}>{t.text}</Fragment> : (
      <Fragment key={key}>
        <span className={styles.unconfirmed}>{t.text}</span>
        {t.note && <span className={styles.srOnly}> {UNCONFIRMED_NOTE}</span>}
      </Fragment>
    ))
    const flush = (key: string) => {
      if (glue) { nodes.push(<span key={key} className={styles.glue}>{glue}</span>); glue = null }
    }
    paragraph.forEach((p, i) => {
      if (p.kind === 'text') { flush(`g${i}`); texts.push(p); return }
      if (!glue) glue = startGlue(i)
      if (p.kind === 'flag') { glue.push(<ClaimWarning key={`f${i}`} cites={p.cites} />); return }
      const k = nextK(p.n)
      glue.push(<CitationMarker key={`c${i}`} citation={byN.get(p.n)!} active={activeN === p.n} warn={p.warn}
        onSelect={() => onSelectCitation(p.n, k)} />)
    })
    flush('g-end')
    texts.forEach((t, j) => nodes.push(text(t, `t-end${j}`)))
    return nodes

    /** Draw the waiting text, keeping its last word (or underlined run) back for the no-wrap span. */
    function startGlue(i: number): ReactNode[] {
      const waiting = texts
      texts = []
      let end = waiting.length          // the whitespace right before the marker is dropped (a no-break space goes back in)
      while (end > 0 && !waiting[end - 1].text.trim()) end--
      if (end === 0) {                  // only whitespace before this marker (e.g. "[1] [2]"): keep it as it is
        waiting.forEach((t, j) => nodes.push(text(t, `s${i}-${j}`)))
        return []
      }
      waiting.slice(0, end - 1).forEach((t, j) => nodes.push(text(t, `h${i}-${j}`)))
      const last = { ...waiting[end - 1], text: waiting[end - 1].text.replace(/\s+$/, '') }
      if (last.under) return [text(last, `w${i}`), <Fragment key={`sp${i}`}>{'\u00A0'}</Fragment>]
      const cut = last.text.search(/\S+$/)
      if (cut > 0) nodes.push(<Fragment key={`h${i}`}>{last.text.slice(0, cut)}</Fragment>)
      return [<Fragment key={`w${i}`}>{last.text.slice(cut)}{'\u00A0'}</Fragment>]
    }
  }
}

/**
 * One note per flagged source, best first, under an answer or a refusal ("why no answer?").
 * n null = left out of the answer (every answer since Task 11); a number = an older answer that cited it.
 */
function FlaggedNotes({ sources = [] }: { sources?: FlaggedSource[] }) {
  return sources.map((s, i) => (s.n === null && s.reason === 'unchecked' ? (
    // not amber: nothing was found in it, the check just could not run on it
    <p key={i} className={styles.infoNote}>
      <ShieldQuestionMark size={16} aria-hidden="true" className={styles.infoIcon} />{uncheckedNote(s)}
    </p>
  ) : (
    <p key={i} className={styles.checkNote}>
      <span className={styles.flagIcon} aria-hidden="true">!</span>
      {s.n === null ? leftOutNote(s) : sourceNote({ ...s, n: s.n }, DATAMARKED)}
    </p>
  )))
}

/** One note per file whose matching passages were still being checked (live: with the time left; saved: past tense). */
function CheckingNotes({ sources = [] }: { sources?: CheckingSource[] }) {
  return sources.map((s, i) => (
    <p key={i} className={styles.infoNote}><Clock size={16} aria-hidden="true" className={styles.infoIcon} />{checkingNote(s)}</p>
  ))
}

/**
 * Cut the text segments at the span edges (underlined or not), mark the markers of an unconfirmed claim amber,
 * and put its "!" after its last marker. A claim's markers are the ones inside its span plus the group right
 * after it (only whitespace between), which is where the backend's span stops: "B is said| [1][3]."
 */
function layOver(content: string, paragraphs: Segment[][], spans: UnconfirmedSpan[]): Piece[][] {
  const cites = paragraphs.flat().filter((s) => s.kind === 'cite')
  const warn = new Set<number>()                          // starts of the amber markers
  const flagAfterCite = new Map<number, UnconfirmedSpan>()
  const flagAtText = new Map<number, UnconfirmedSpan>()   // no marker right after the span: the "!" follows the words
  for (const span of spans) {
    for (const c of cites) if (c.start >= span.start && c.end <= span.end) warn.add(c.start)
    let pos = span.end
    let last: number | undefined
    for (const c of cites) {
      if (c.start < pos) continue
      if (content.slice(pos, c.start).trim()) break
      warn.add(c.start)
      last = c.start
      pos = c.end
    }
    if (last !== undefined) flagAfterCite.set(last, span)
    else flagAtText.set(span.end, span)
  }
  const under = (at: number) => spans.some((s) => s.start <= at && at < s.end)

  return paragraphs.map((segments) => segments.flatMap((s): Piece[] => {
    if (s.kind === 'cite') {
      const flag = flagAfterCite.get(s.start)
      return [{ kind: 'cite', n: s.n, warn: warn.has(s.start) }, ...(flag ? [{ kind: 'flag' as const, cites: flag.cites }] : [])]
    }
    const edges = new Set([s.start, s.end])
    for (const sp of spans) for (const e of [sp.start, sp.end]) if (e > s.start && e < s.end) edges.add(e)
    const cuts = [...edges].sort((a, b) => a - b)
    const out: Piece[] = []
    for (let i = 0; i < cuts.length - 1; i++) {
      const isUnder = under(cuts[i])
      out.push({ kind: 'text', text: s.text.slice(cuts[i] - s.start, cuts[i + 1] - s.start), under: isUnder,
        note: isUnder && spans.some((sp) => sp.end === cuts[i + 1]) })
      const flag = flagAtText.get(cuts[i + 1])
      if (flag) out.push({ kind: 'flag', cites: flag.cites })
    }
    return out
  }))
}
