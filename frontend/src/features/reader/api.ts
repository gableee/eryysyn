import { http } from '../../shared/http'

/** Text on a page that looks like instructions to an AI (the flagged part of a chunk). */
export interface FlaggedText { page: number; text: string }

/** A 10-minute signed link to the stored PDF (owner only; 404 otherwise). Never stored anywhere. */
export const getFileUrl = (id: string) => http<{ url: string; expires_in: number; flagged?: FlaggedText[] }>(`/documents/${encodeURIComponent(id)}/file`)
