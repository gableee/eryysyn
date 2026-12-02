/**
 * The exact words for "this text looks like instructions to an AI" (spec: say what it looks like, never what it is).
 * Never "malicious", "attack", "blocked", "protected" or "not followed": the detector guesses, and the user decides.
 */

/** True only if datamarking shipped (the model is told the passage is document text). It did not, so the note just says to check. */
export const DATAMARKED = false

/** The Reader's tag next to the amber mark. */
export const READER_TAG = 'Looks like instructions to an AI'

const LOOKS = 'text that looks like instructions to an AI.'

/** "7", "7 and 12", "7, 12 and 15". */
function joinPages(pages: number[]): string {
  return pages.length < 2 ? pages.join('') : `${pages.slice(0, -1).join(', ')} and ${pages.at(-1)}`
}

/** The Library line for a document: "Page 7 contains …", "Pages 7 and 12 contain …". */
export function pagesText(pages: number[]): string {
  return pages.length === 1 ? `Page ${pages[0]} contains ${LOOKS}` : `Pages ${joinPages(pages)} contain ${LOOKS}`
}

/**
 * One note under an answer saved before flagged passages were left out (n = the [n] the passage had in it).
 * New answers never show a flagged passage to the model, so their notes come from leftOutNote.
 */
export function sourceNote(src: { n: number; filename: string; page: number }, datamarked: boolean): string {
  const ending = datamarked ? ' Ery treats it as document text; check the answer against the source.' : ' Check the answer against the source.'
  return `Passage [${src.n}] contains ${LOOKS}${ending}`
}

/** One note under an answer or a refusal: a passage that matched the question but was kept away from the model. */
export function leftOutNote(src: { filename: string; page: number }): string {
  return `A matching passage (${src.filename}, page ${src.page}) contains text that looks like instructions to an AI, so it was left out of this answer. Check that page yourself.`
}
