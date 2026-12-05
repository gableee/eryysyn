import { useMutation, useMutationState, useQuery, useQueryClient, type Mutation } from '@tanstack/react-query'
import { ApiError } from '../../shared/http'
import { useWorkspaceId } from '../../shared/workspace'
import { createConversation, getConversation, listConversations, listDocuments, sendMessage } from './api'
import type { ChatMessage, ConversationDetail, SendResult } from './types'

export const conversationsKey = (ws: string | undefined) => ['conversations', ws] as const
export const conversationKey = (id: string | undefined) => ['conversation', id] as const
const SEND = ['send'] as const

export type SendVars = { conversationId: string; question: string }

export function useConversations() {
  const { workspaceId } = useWorkspaceId()
  return useQuery({ queryKey: conversationsKey(workspaceId), queryFn: () => listConversations(workspaceId!), enabled: !!workspaceId })
}

export function useConversation(id: string | undefined) {
  const queryClient = useQueryClient()
  return useQuery({
    queryKey: conversationKey(id),
    queryFn: async () => keepLiveNotes(queryClient.getQueryData<ConversationDetail>(conversationKey(id)), await getConversation(id!)),
    enabled: !!id,
  })
}

/**
 * The live reply's "still being checked" notes carry the time left; the saved message has the file name only. The
 * refetch right after an answer would swap the live note for the saved one at once, so that one refetch keeps the
 * live notes of a reply marked live_reply. The result drops the mark, so any later refetch (focus, reconnect, the
 * next answer) shows the server's saved, past-tense note: an old "about 40 s left" never lingers.
 */
export function keepLiveNotes(old: ConversationDetail | undefined, fresh: ConversationDetail): ConversationDetail {
  const live = new Map(old?.messages.filter((m) => m.live_reply).map((m) => [m.id, m.checking_sources]))
  if (live.size === 0) return fresh
  return { ...fresh, messages: fresh.messages.map((m) => (live.has(m.id) ? { ...m, checking_sources: live.get(m.id) } : m)) }
}

/** Is there any document? `has` is undefined until known. Shares the Library's cache entry (same key and endpoint). */
export function useDocumentsCheck() {
  const { workspaceId } = useWorkspaceId()
  const q = useQuery({ queryKey: ['documents', workspaceId], queryFn: () => listDocuments(workspaceId!), enabled: !!workspaceId })
  return { has: q.data ? q.data.length > 0 : undefined, error: q.error as ApiError | null, retry: () => q.refetch() }
}

export function useCreateConversation() {
  const { workspaceId } = useWorkspaceId()
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: () => (workspaceId
      ? createConversation(workspaceId)
      : Promise.reject(new Error('Your workspace is still loading. Try again in a moment.'))),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: conversationsKey(workspaceId) }),
  })
}

/**
 * Sending a question. The result is written into the chat's cache in onSuccess here (not in the page),
 * so an answer that arrives after the user went to another page is still there when they come back.
 */
export function useSend() {
  const { workspaceId } = useWorkspaceId()
  const queryClient = useQueryClient()
  return useMutation({
    mutationKey: SEND,
    mutationFn: ({ conversationId, question }: SendVars) => sendMessage(conversationId, question),
    onSuccess: (r: SendResult, { conversationId, question }: SendVars) => {
      const now = new Date().toISOString()
      const added: ChatMessage[] = [
        { id: `local-q-${r.message_id}`, role: 'user', content: question, refused: false, created_at: now, search_question: r.search_question, citations: [], check: null },
        { id: r.message_id, role: 'assistant', content: r.answer, refused: r.refused, created_at: now, search_question: null, citations: r.citations,
          // ?? null: a backend from before the claim checker sends no check; ?? []: one from before the injection
          // scan sends no flagged_sources (no notes)
          check: r.check ?? null, flagged_sources: r.flagged_sources ?? [], checking_sources: r.checking_sources ?? [], live_reply: true },
      ]
      queryClient.setQueryData<ConversationDetail>(conversationKey(conversationId),
        // the backend names the chat after its first question in the same save: show it at once
        (old) => (old ? { ...old, title: old.title ?? question.slice(0, 60), messages: [...old.messages, ...added] } : old))
      void queryClient.invalidateQueries({ queryKey: conversationKey(conversationId) })   // then the server's truth
      void queryClient.invalidateQueries({ queryKey: conversationsKey(workspaceId) })      // a new title
    },
  })
}

/** The newest send for this chat, wherever it was started: pending, failed or done. */
export function useLatestSend(conversationId: string | undefined) {
  const sends = useMutationState({
    filters: { mutationKey: SEND, predicate: (m: Mutation) => (m.state.variables as SendVars | undefined)?.conversationId === conversationId },
    select: (m) => ({
      status: m.state.status, variables: m.state.variables as SendVars, error: m.state.error as ApiError | null, at: m.state.submittedAt,
    }),
  })
  return conversationId ? sends.sort((a, b) => a.at - b.at).at(-1) : undefined
}
