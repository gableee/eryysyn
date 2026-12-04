-- Phase 4, prompt-injection defence: a local LLM judge that double-checks every chunk in the background.
--
-- Migration 006 stored the upload-time scan (rules + classifier). This one stores the judge's own state per
-- chunk, so a background worker can check chunks one by one and answers can tell "checked" from "not checked yet".
--
-- Existing chunks become 'pending' through the column default, and the background judge checks them.
--
-- chunks.judge_state: 'pending' = not checked yet (the default); 'checked' = the judge answered;
--   'failed' = could not be checked after 3 tries (judge_attempts). A 'failed' chunk is never used in answers.
-- chunks.judge_flag: true = the judge says it holds hidden instructions; false = it does not. null unless
--   judge_state = 'checked' (the code writes it only together with 'checked'; no database check enforces that).
-- chunks.judge_attempts: how many times the worker tried this chunk; starts at 0.
-- chunks.judge_seconds: how long the successful judge call took (real); null until checked.
-- chunks.judge_checked_at: when the judge answered; null until checked.
--
-- message_flagged_sources.reason: why the passage was left out of the answer. 'flagged' = a scan or the judge
--   flagged it (the default, and what every row saved before this migration means); 'unchecked' = a passage left
--   out because it could not be checked.
--
-- message_checking_sources: per answer, a file whose passages were still being checked when the answer was
--   written. Saved notes show no time, so only the filename is kept. position = order among these notes.
--   filename is copied (like message_flagged_sources), so the note stays after the document is deleted.
-- The primary key (message_id, position) starts with message_id, so it also serves "the checking sources of
-- this message" and the "on delete cascade" from messages; no extra index.
--
-- The partial index lets the single worker find the pending chunks of a document without scanning the table;
-- it shrinks as chunks get checked.
--
-- Undo: drop table message_checking_sources; alter table message_flagged_sources drop column reason; drop index chunks_judge_pending_idx; alter table chunks drop column judge_state, drop column judge_flag, drop column judge_attempts, drop column judge_seconds, drop column judge_checked_at;

alter table chunks
  add column judge_state      text not null default 'pending'
    check (judge_state in ('pending', 'checked', 'failed')),
  add column judge_flag       boolean,
  add column judge_attempts   int  not null default 0,
  add column judge_seconds    real,
  add column judge_checked_at timestamptz;

create index chunks_judge_pending_idx on chunks (document_id) where judge_state = 'pending';

alter table message_flagged_sources
  add column reason text not null default 'flagged'
    check (reason in ('flagged', 'unchecked'));

create table message_checking_sources (
  message_id uuid not null references messages(id) on delete cascade,
  position   int  not null check (position >= 0),
  filename   text not null,
  primary key (message_id, position)
);

-- Same as the other chat tables: RLS on, no policies = the Supabase API (anon/authenticated) sees nothing.
-- The backend connects as the DB owner and bypasses RLS, so it must filter by owner itself.
alter table message_checking_sources enable row level security;
