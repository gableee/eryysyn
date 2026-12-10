/** What the backend's document endpoints return (backend/app/api/documents.py). */
export type DocumentStatus = 'uploaded' | 'indexed' | 'failed'

export interface LibraryDocument {
  id: string
  filename: string
  status: DocumentStatus
  created_at: string
  flagged_pages?: number[] | null   // null = not scanned, [] = scanned and nothing flagged: both show nothing
  readable?: boolean | null         // false = indexed but (almost) no text, a scanned PDF; null = not known
  check?: DocumentCheck             // the background check; absent = a backend from before it
}

/**
 * The background check: an AI model reads every passage for hidden instructions (backend/app/services/progress.py).
 * state "off" = the check is not running (worker says why). failed_passages = how many passages it gave up on;
 * failed_pages = the distinct pages they are on (a page can hold several).
 * seconds_left = the estimate while checking; null = not known yet (fewer than 3 passages judged).
 */
export interface DocumentCheck {
  state: 'checking' | 'done' | 'off'
  checked: number
  total: number
  failed_pages: number[]
  failed_passages: number
  seconds_left: number | null
  worker: 'running' | 'idle' | 'paused_answers' | 'not_responding' | 'off_setting' | 'off_digest'
}

/** A row that exists only in the browser while its upload request runs. */
export interface UploadingDocument {
  filename: string
  status: 'uploading'
}
