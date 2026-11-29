-- Phase 4, claim checker: each answer saves its claim checks with it, in the same transaction.
--
-- Before an answer is saved, a fact-check model reads every cited sentence ("claim") against the
-- passages it cites. The verdict is saved with the answer, so reopening the chat shows the same
-- warnings without running the model again, and the warnings stay the same after a document is
-- deleted: the check was made on the stored excerpt (message_citations.excerpt), not on the document.
--
-- messages.check_state: 'checked' = the claims below are the full result; 'failed' = the checker
-- broke, the answer was saved anyway, no claim rows ("This answer wasn't checked.").
-- Null = not checked: user messages, refusals, and answers saved before this migration.
--
-- message_claim_checks: one row per checked claim.
--   start_at/end_at = character offsets into messages.content (`start`/`end` are SQL keywords, hence `_at`).
--   claim_text = the sentence as the checker read it (markers removed), so it is not always
--     content[start_at:end_at]: a mid-sentence marker sits inside the span but not in the claim.
--   cites = the [n] the claim cites; at least one, since an uncited sentence is not checked.
--   scores = {"1": 0.93, "3": null} per cited n (null = could not be scored); joined = the score of the
--     joined passages, if tried. double precision, like the Python float the checker gives.
--   scores, joined, checker (model name) and revision (its pinned commit) are kept to audit a verdict
--     later; the API does not send them.
-- The primary key (message_id, k) starts with message_id, so it also serves "the checks of this
-- message" and the "on delete cascade" from messages; no extra index.
--
-- Undo: drop table message_claim_checks; alter table messages drop column check_state;

alter table messages
  add column check_state text
  check (check_state in ('checked', 'failed'));

create table message_claim_checks (
  message_id uuid             not null references messages(id) on delete cascade,
  k          int              not null check (k >= 0),
  start_at   int              not null check (start_at >= 0),
  end_at     int              not null check (end_at > start_at),
  claim_text text             not null,
  cites      int[]            not null check (cardinality(cites) > 0),
  supported  boolean          not null,
  scores     jsonb            not null,
  joined     double precision,
  checker    text             not null,
  revision   text             not null,
  primary key (message_id, k)
);

-- Same as the other chat tables: RLS on, no policies = the Supabase API (anon/authenticated) sees nothing.
-- The backend connects as the DB owner and bypasses RLS, so it must filter by owner itself.
alter table message_claim_checks enable row level security;
