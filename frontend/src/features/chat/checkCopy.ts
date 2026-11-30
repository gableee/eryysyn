/**
 * The exact words of the claim checker in the UI (spec: honest, never "wrong", "verified" or "conflicts").
 * "Couldn't confirm" says what the checker knows: the cited passage didn't back the sentence up.
 */
const CHECK_SOURCE = 'Check the source before relying on it.'

export const NOT_CHECKED = "This answer wasn't checked."
/** The Reader's tag on a claim its passage couldn't confirm (ReaderSource.tsx). */
export const NOT_IN_PASSAGE = 'Not in this passage'

/** Screen readers only, right after underlined words: what the wavy underline means. */
export const UNCONFIRMED_NOTE = "(couldn't be confirmed)"

/** "[1]", "[1] and [3]", "[1], [2] and [3]". */
function list(cites: number[]): string {
  const marks = cites.map((n) => `[${n}]`)
  return marks.length < 2 ? marks.join('') : `${marks.slice(0, -1).join(', ')} and ${marks.at(-1)}`
}

/** The tip of the "!" after an underlined sentence. */
export function tipText(cites: number[]): string {
  const where = cites.length === 0 ? 'its cited passage' : `${cites.length === 1 ? 'passage' : 'passages'} ${list(cites)}`
  return `Couldn't confirm this in ${where}. ${CHECK_SOURCE}`
}

/** The one line under an answer with underlined sentences. */
export function summaryText(count: number): string {
  return count === 1
    ? `1 sentence couldn't be confirmed in its cited passage (underlined). ${CHECK_SOURCE}`
    : `${count} sentences couldn't be confirmed in their cited passages (underlined). ${CHECK_SOURCE}`
}
