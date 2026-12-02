import { memo, useEffect, useRef, type CSSProperties } from 'react'
import { TextLayer, type PdfDocument } from './pdf'
import { canvasDensity } from './canvasDensity'
import { barFor, placeTag, type Box } from './marginBars'
import { findTextRanges, type TextRange } from './textMatch'
import { READER_TAG } from '../chat/injectionCopy'
import styles from './Reader.module.css'

type Props = {
  doc: PdfDocument; n: number; scale: number; draw: boolean; width: number; height: number
  /** sentences to mark on this page (`index` = position in the citation's list); `onMarked` reports which were
   *  found (and the first mark, to scroll to) */
  highlights: { index: number; text: string }[]
  /** text on this page that looks like instructions to an AI: marked amber, with a tag */
  flagged?: string[]
  /** the citation number shown in each margin bar's circle */
  label?: number
  onMarked?(n: number, found: { index: number; found: boolean }[], first: HTMLElement | null): void
}

/**
 * One page's place in the column. Always there (so scrolling and page positions stay right); drawn only when
 * `draw` is true: a canvas (the picture), the PDF.js text layer (invisible, selectable, read by screen readers),
 * and the marks layer: the margin bars of the marked sentences (later also pen and notes), positioned relative to the page.
 */
const NO_FLAGS: string[] = []   // one stable empty list, so idle pages never redraw

export const PageSlot = memo(function PageSlot({ doc, n, scale, draw, width, height, highlights, flagged = NO_FLAGS, label, onMarked }: Props) {
  const canvas = useRef<HTMLCanvasElement>(null)
  const text = useRef<HTMLDivElement>(null)
  const marks = useRef<HTMLDivElement>(null)
  const page = useRef<{ cleanup(): unknown } | null>(null)

  // leaving the drawn window (not a zoom, which redraws the same page): free what PDF.js keeps for the page and
  // empty the canvas. iOS Safari counts a removed canvas against its fixed canvas memory until it is emptied.
  useEffect(() => {
    if (!draw) return
    const c = canvas.current
    return () => {
      page.current?.cleanup()
      page.current = null
      if (c) { c.width = 0; c.height = 0 }
    }
  }, [draw, doc, n])

  useEffect(() => {
    if (!draw) return
    let cancelled = false
    let renderTask: { cancel(): void } | undefined
    let textLayer: { cancel(): void } | undefined
    const textDiv = text.current
    const marksDiv = marks.current
    const slot = textDiv?.parentElement
    void (async () => {
      // cancelling (the page scrolled away) and closing the document make these steps reject: nothing to draw then
      try {
        const p = await doc.getPage(n)
        page.current = p
        const c = canvas.current
        const context = c?.getContext('2d')
        if (cancelled || !c || !context) return
        const viewport = p.getViewport({ scale })
        // sharp on high-density screens, but never a canvas too big for the phone (zoomed far in): see canvasDensity
        const ratio = canvasDensity(window.devicePixelRatio || 1, viewport.width, viewport.height)
        c.width = Math.floor(viewport.width * ratio)
        c.height = Math.floor(viewport.height * ratio)
        const task = p.render({ canvasContext: context, canvas: c, viewport, transform: ratio === 1 ? undefined : [ratio, 0, 0, ratio, 0, 0] })
        renderTask = task
        await task.promise.catch(() => {})                     // a cancelled picture still gets its text layer below
        if (cancelled || !textDiv) return
        textDiv.replaceChildren()
        const layer = new TextLayer({ textContentSource: await p.getTextContent(), container: textDiv, viewport })
        textLayer = layer
        await layer.render()
        if (cancelled || (highlights.length === 0 && flagged.length === 0)) return
        // the same matcher finds both kinds; flagged text gets negative indexes (-1, -2, ...) so it never mixes with evidence
        const found = highlights.map((h) => ({ index: h.index, ranges: findTextRanges(layer.textContentItemsStr, h.text) }))
        const flags = flagged.map((text, i) => ({ index: -1 - i, ranges: findTextRanges(layer.textContentItemsStr, text) }))
        const marked = markRanges(layer.textDivs, [...found, ...flags])
        const evidence = new Map([...marked].filter(([i]) => i >= 0))
        if (marksDiv && slot) {
          drawBars(marksDiv, slot, evidence, label)
          drawTags(marksDiv, slot, [...marked].filter(([i]) => i < 0).map(([, list]) => list), layer.textDivs)
        }
        if (highlights.length === 0) return
        const first = [...evidence.values()].flat().sort(documentOrder)[0] ?? null
        onMarked?.(n, found.map((f) => ({ index: f.index, found: f.ranges.length > 0 })), first)
      } catch {
        // cancelled or closed: the next draw starts afresh
      }
    })()
    return () => {
      cancelled = true
      renderTask?.cancel()
      textLayer?.cancel()
      textDiv?.replaceChildren()
      marksDiv?.replaceChildren()
    }
  }, [doc, n, scale, draw, highlights, flagged, label, onMarked])

  const style = { width, height, '--total-scale-factor': scale, '--scale-round-x': '1px', '--scale-round-y': '1px' } as CSSProperties
  return (
    <div data-page={n} className={styles.slot} style={style} role="group" aria-label={`Page ${n}`}>
      {draw && <canvas ref={canvas} className={styles.canvas} aria-hidden="true" />}
      <div ref={text} className="textLayer" />
      <div ref={marks} className={styles.marksLayer} />
    </div>
  )
})

/**
 * Wraps the matched text of each text-layer piece in <mark data-sentence> elements, built with DOM text nodes
 * (never HTML), and returns the marks of each sentence. Several ranges in one piece are applied left to right.
 */
function markRanges(divs: HTMLElement[], perSentence: { index: number; ranges: TextRange[] }[]): Map<number, HTMLElement[]> {
  const marks = new Map<number, HTMLElement[]>()
  const byItem = new Map<number, { index: number; range: TextRange }[]>()
  for (const s of perSentence) for (const range of s.ranges) byItem.set(range.item, [...(byItem.get(range.item) ?? []), { index: s.index, range }])
  // flagged text (negative index) wins where it overlaps evidence: the evidence keeps only the parts outside the flags.
  // Evidence left with nothing is "covered": the flag mark that covers it also answers to its index (data-sentence),
  // so its margin bar, the scroll to it and the jump to it still work.
  const covers = new Map<TextRange, number[]>()   // flag range -> evidence indexes it fully covers
  for (const [item, list] of byItem) {
    const flags = list.filter((e) => e.index < 0).map((e) => e.range)
    if (flags.length === 0) continue
    const kept = list.flatMap((e) => {
      if (e.index < 0) return [e]
      let pieces = [e.range]
      for (const f of flags) pieces = pieces.flatMap((r) => (f.end <= r.start || f.start >= r.end ? [r]
        : [...(r.start < f.start ? [{ ...r, end: f.start }] : []), ...(f.end < r.end ? [{ ...r, start: f.end }] : [])]))
      if (pieces.length === 0) for (const f of flags) if (f.end > e.range.start && f.start < e.range.end) covers.set(f, [...(covers.get(f) ?? []), e.index])
      return pieces.map((range) => ({ index: e.index, range }))
    })
    byItem.set(item, kept)
  }
  for (const [item, list] of [...byItem].sort((a, b) => a[0] - b[0])) {
    const div = divs[item]
    if (!div) continue
    const text = div.textContent ?? ''
    const parts: Node[] = []
    let at = 0
    for (const { index, range: r } of list.sort((a, b) => a.range.start - b.range.start)) {
      if (r.start < at) continue                                  // overlapping matches: keep the first
      if (r.start > at) parts.push(document.createTextNode(text.slice(at, r.start)))
      const mark = document.createElement('mark')
      if (index < 0) {
        mark.className = styles.flagMark
        mark.dataset.flag = ''
        const covered = covers.get(r)
        if (covered) mark.dataset.sentence = covered.join(' ')   // a space-separated list: PdfView matches with ~=
      } else {
        mark.className = styles.pageMark
        mark.dataset.sentence = String(index)
      }
      mark.textContent = text.slice(r.start, r.end)
      parts.push(mark)
      for (const key of index < 0 ? [index, ...(covers.get(r) ?? [])] : [index]) marks.set(key, [...(marks.get(key) ?? []), mark])
      at = r.end
    }
    if (at < text.length) parts.push(document.createTextNode(text.slice(at)))
    div.replaceChildren(...parts)
  }
  return marks
}

const documentOrder = (a: HTMLElement, b: HTMLElement) => (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1)

/** One margin bar per marked sentence, with the citation number on top. Rebuilt on every draw, so zoom keeps them aligned. */
function drawBars(layer: HTMLElement, slot: HTMLElement, marks: Map<number, HTMLElement[]>, label: number | undefined) {
  const origin = slot.getBoundingClientRect()
  for (const [index, list] of marks) {
    const bar = barFor(list.map((m) => {
      const r = m.getBoundingClientRect()
      return { top: r.top - origin.top, bottom: r.bottom - origin.top, left: r.left - origin.left }
    }))
    if (!bar) continue
    const div = document.createElement('div')
    div.className = styles.marginBar
    div.dataset.bar = String(index)
    div.setAttribute('aria-hidden', 'true')
    div.style.cssText = `top:${bar.top}px;height:${bar.height}px;left:${bar.left}px`
    if (label !== undefined) {
      const num = document.createElement('span')
      num.className = styles.marginNum
      num.textContent = String(label)
      div.append(num)
    }
    layer.append(div)
  }
}

let tagIds = 0   // tag ids unique in the whole document: several pages (and several flags per page) have tags

/**
 * One tag of real text per flagged passage, placed by placeTag where it covers no page text: above the passage,
 * below it, or in one banner at the top of the page shared by every passage that fits nowhere else. Each amber
 * mark points at its tag with aria-describedby, so a screen reader gives the tag with the marked text, not only
 * after the whole page. Rebuilt on every draw, so zoom keeps them aligned.
 */
function drawTags(layer: HTMLElement, slot: HTMLElement, passages: HTMLElement[][], textDivs: HTMLElement[]) {
  const origin = slot.getBoundingClientRect()
  const page = { width: origin.width, height: origin.height }
  const relative = (r: DOMRect): Box => ({ left: r.left - origin.left, top: r.top - origin.top, width: r.width, height: r.height })
  // the page's text (pieces of only spaces cover nothing), then each placed tag: tags never cover tags
  const taken = textDivs.filter((d) => d.textContent?.trim()).map((d) => relative(d.getBoundingClientRect()))
  let banner: HTMLElement | null = null
  for (const list of passages) {
    const rects = list.map((m) => relative(m.getBoundingClientRect()))
    const left = Math.min(...rects.map((r) => r.left))
    const top = Math.min(...rects.map((r) => r.top))
    const mark = { left, top, width: Math.max(...rects.map((r) => r.left + r.width)) - left, height: Math.max(...rects.map((r) => r.top + r.height)) - top }
    let tag = document.createElement('span')
    tag.className = styles.flagTag
    tag.dataset.flagTag = ''
    tag.id = `flag-tag-${++tagIds}`
    tag.textContent = READER_TAG
    layer.append(tag)   // in the page first, so its size can be measured
    const at = placeTag(mark, { width: tag.offsetWidth, height: tag.offsetHeight }, page, taken)
    // the banner is not in `taken` (placeTag would count it as text it covers); a tag that would overlap it joins it
    if (banner && (at === 'banner' || at.top < banner.offsetHeight)) {
      tag.remove()
      tag = banner
    } else if (at === 'banner') {
      tag.dataset.banner = ''
      tag.classList.add(styles.flagBanner)
      banner = tag
    } else {
      tag.style.left = `${at.left}px`
      tag.style.top = `${at.top}px`
      taken.push({ ...at, width: tag.offsetWidth, height: tag.offsetHeight })
    }
    for (const m of list) m.setAttribute('aria-describedby', tag.id)
  }
}
