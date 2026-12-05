/** What the backend's chat endpoints return (backend/app/api/conversations.py). */
export interface Citation {
  n: number                    // the [n] in the answer text
  chunk_id: string | null
  document_id: string | null   // null = the document was deleted ("Source removed")
  filename: string
  page: number
  excerpt: string              // the exact passage the model was shown
}

/**
 * One cited sentence of an answer, checked against the passages it cites (backend: services/claim_check.py). start/end are CODE-POINT
 * offsets into the message's content (Python counts that way); claimSpans.ts turns them into JS indices.
 * The span is the claim's words only: no markers, no trailing full stop.
 */
export interface ClaimCheck {
  k: number
  start: number
  end: number
  text: string
  cites: number[]
  supported: boolean
}

/** "failed" = the checker broke on this answer: it is shown, but unchecked. */
export interface AnswerCheck { state: 'checked' | 'failed'; claims: ClaimCheck[] }

export interface ChatMessage {
  id: string
  role: 'user' | 'assistant'
  content: string
  refused: boolean
  created_at: string
  search_question: string | null   // user messages: what was searched (null on answers and old messages)
  citations: Citation[]
  check: AnswerCheck | null        // null = not checked: questions, refusals, answers saved before the checker
  flagged_sources?: FlaggedSource[]   // matching passages that look like instructions to an AI (absent/[] = none)
  checking_sources?: CheckingSource[] // files still being checked when the answer was written (absent/[] = none)
  live_reply?: boolean                 // browser only: the reply as just received, until the first refetch (keepLiveNotes)
}

/** A passage that looks like instructions to an AI. n null = left out of this answer (all new answers); a number = an
 * older answer that showed it to the model and cited it as [n]. reason "unchecked" = left out because the background
 * check could not check it (nothing was found in it); absent (older backend) = "flagged". */
export interface FlaggedSource { n: number | null; filename: string; page: number; reason?: 'flagged' | 'unchecked' }

/** A file whose matching passages were still being checked, so the answer did not use them. seconds_left: only in
 * the live reply (null = no estimate yet); a saved message (reopened chat) has the file name only. */
export interface CheckingSource { filename: string; seconds_left?: number | null }

export interface ConversationSummary { id: string; title: string | null; created_at: string }
export interface ConversationDetail extends ConversationSummary { instructions: string; messages: ChatMessage[] }

export interface SendResult {
  message_id: string
  answer: string
  refused: boolean
  search_question: string
  citations: Citation[]
  check: AnswerCheck | null
  flagged_sources?: FlaggedSource[]
  checking_sources?: CheckingSource[]
}
