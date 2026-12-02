-- Phase 4, prompt-injection defence: flag text that looks like instructions to an AI.
--
-- At upload every chunk is scanned once (rules + a pinned classifier at 0.5, app/rag/injection.py) and the
-- result is stored with the chunk, so the Library, the Reader and every answer reuse it without running the
-- detector again (spec decision 2). Old documents are not re-scanned (decision 6).
--
-- chunks.injection_flag: true = flagged; false = scanned, not flagged; null = NOT scanned (the detector
--   failed at upload, or the chunk was indexed before this migration). Null is never shown as "clean".
-- chunks.injection_score: the classifier's P(injection) of a flagged chunk (a rule-flagged chunk keeps its
--   score too, even below 0.5); null when not flagged, when the classifier was off, or when the chunk was too
--   long to score. double precision, like migration 005's scores.
-- chunks.injection_rule: the name of the rule that matched (RULES in app/rag/injection.py), or null.
-- chunks.injection_start/injection_end: the span of chunks.text the Reader marks (character offsets): the
--   rule match, else the highest-scoring sentence. Both set or both null.
--
-- message_flagged_sources: per answer, EVERY retrieved passage shown to the model whose chunk was flagged,
--   cited or not (decision 8: telling the model "don't cite this" must not hide the warning).
--   position = rank in the retrieved list (0 = the first = passage [1]); n = the [n] if the answer cites it,
--   else null, so n is always position + 1 when set. filename and page are copied (like message_citations)
--   and nothing links to the chunk or document, so the note stays after the document is deleted.
--   Refusals store none.
-- The primary key (message_id, position) starts with message_id, so it also serves "the flagged sources of
-- this message" and the "on delete cascade" from messages; no extra index.
--
-- Undo: drop table message_flagged_sources; alter table chunks drop column injection_flag, drop column injection_score, drop column injection_rule, drop column injection_start, drop column injection_end;

alter table chunks
  add column injection_flag  boolean,
  add column injection_score double precision,
  add column injection_rule  text,
  add column injection_start int,
  add column injection_end   int;

-- A null passes a check, so none of these touches a not-scanned or not-flagged chunk.
alter table chunks
  add constraint chunks_injection_score_check check (injection_score >= 0 and injection_score <= 1),
  add constraint chunks_injection_start_check check (injection_start >= 0),
  add constraint chunks_injection_end_check   check (injection_end > injection_start),
  add constraint chunks_injection_span_check  check ((injection_start is null) = (injection_end is null));

create table message_flagged_sources (
  message_id uuid not null references messages(id) on delete cascade,
  position   int  not null check (position >= 0),
  n          int  check (n = position + 1),
  filename   text not null,
  page       int  not null check (page >= 1),
  primary key (message_id, position)
);

-- Same as the other chat tables: RLS on, no policies = the Supabase API (anon/authenticated) sees nothing.
-- The backend connects as the DB owner and bypasses RLS, so it must filter by owner itself.
alter table message_flagged_sources enable row level security;
