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

/* The background check (an AI model reads every passage for hidden instructions). The backend sends numbers and
 * states; these are the only words. Never says what a file "is", only what is being checked. */

/** "{time}": seconds rounded up to the next 10 ("about 40 s", never "about 0 s"); 60 or more after that rounding
 * reads in minutes, rounded up ("about 1 min" for 55.1 s, "about 2 min" for 61 s). Coarse on purpose: the estimate
 * is a guess from recent speed, and a countdown in single seconds would look exact. */
export function formatTimeLeft(seconds: number): string {
  const tens = Math.max(10, Math.ceil(seconds / 10) * 10)
  return tens < 60 ? `about ${tens} s` : `about ${Math.ceil(seconds / 60)} min`
}

export const CHECKING_TEXT = 'Checking for hidden instructions to an AI…'
export const PAUSED_FOR_ANSWERS = 'Paused while you ask questions'
export const NOT_RESPONDING = 'Check paused: the AI model is not responding. Retrying…'
export const JUDGE_OFF_DIGEST = 'The check for hidden instructions is off: its model changed. PDFs are checked with the basic checks only.'

/** The line beside the bar. secondsLeft null = fewer than 3 passages judged yet, so no speed is known. */
export function progressText(checked: number, total: number, secondsLeft: number | null): string {
  return `${checked} of ${total} passages · ${secondsLeft === null ? 'estimating time' : formatTimeLeft(secondsLeft)}`
}

/** Passages the check gave up on (3 tries): "1 passage (page 14) …", "3 passages (pages 14 and 30) …".
 * passages = how many (failed_passages); pages = where (failed_pages, distinct): a page can hold several. */
export function uncheckedPagesText(passages: number, pages: number[]): string {
  const where = pages.length === 1 ? `page ${pages[0]}` : `pages ${joinPages(pages)}`
  return `${passages} ${passages === 1 ? 'passage' : 'passages'} (${where}) could not be checked and ${passages === 1 ? 'is' : 'are'} not used in answers.`
}

/**
 * A file whose matching passages were still being checked, so the answer did not use them.
 * seconds_left present (a number or null) = the live reply: present tense, the time if known. Absent = a saved
 * message (a reopened chat): past tense, no time, no "ask again" (the check has most likely finished since).
 */
export function checkingNote(src: { filename: string; seconds_left?: number | null }): string {
  if (src.seconds_left === undefined) {
    return `${src.filename} was still being checked for hidden instructions, so it was not used in this answer.`
  }
  const time = src.seconds_left === null ? '' : ` (${formatTimeLeft(src.seconds_left)} left)`
  return `${src.filename} is still being checked for hidden instructions${time}, so it was not used in this answer. Ask again when the check is done.`
}

/** A matching passage the check gave up on: kept away from the model like a flagged one, but nothing was found in it. */
export function uncheckedNote(src: { filename: string; page: number }): string {
  return `A matching passage (${src.filename}, page ${src.page}) could not be checked for hidden instructions, so it was left out of this answer.`
}
