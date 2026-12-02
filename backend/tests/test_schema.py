"""Checks on the database structure itself (not on behaviour)."""

from app.db.session import pool


def _indexed_columns(table: str) -> set[str]:
    """Columns that are the FIRST column of some index on `table` (what a lookup by that column can use)."""
    with pool.connection() as conn:
        rows = conn.execute(
            "select a.attname "
            "from pg_index i "
            "join pg_class t on t.oid = i.indrelid "
            "join pg_attribute a on a.attrelid = t.oid and a.attnum = i.indkey[0] "
            "where t.relname = %s",
            (table,),
        ).fetchall()
    return {r[0] for r in rows}


def test_citation_links_are_indexed_so_deleting_a_document_stays_fast():
    # "on delete set null" makes Postgres find every citation that points at a deleted chunk or
    # document. Without an index on that column it reads the whole table, once per deleted row.
    cols = _indexed_columns("message_citations")
    assert "chunk_id" in cols
    assert "document_id" in cols


def test_messages_can_store_the_complete_question_that_was_searched():
    # Migration 004: each user message saves the complete question it was searched as (the "relay").
    with pool.connection() as conn:
        row = conn.execute(
            "select data_type, is_nullable from information_schema.columns "
            # table_schema matters: Supabase has its own realtime.messages table too.
            "where table_schema = 'public' and table_name = 'messages' "
            "and column_name = 'standalone_question'").fetchone()
    assert row == ("text", "YES")


def test_schema_has_claim_checks_and_check_state():
    # Migration 005: each answer's claim checks are saved with it.
    with pool.connection() as conn:
        state = conn.execute(
            "select data_type, is_nullable from information_schema.columns "
            "where table_schema = 'public' and table_name = 'messages' "
            "and column_name = 'check_state'").fetchone()
        columns = dict((r[0], (r[1], r[2])) for r in conn.execute(
            "select column_name, data_type, is_nullable from information_schema.columns "
            "where table_schema = 'public' and table_name = 'message_claim_checks'").fetchall())
        rls_and_policies = conn.execute(
            "select c.relrowsecurity, (select count(*) from pg_policies p "
            "  where p.schemaname = 'public' and p.tablename = 'message_claim_checks') "
            "from pg_class c join pg_namespace n on n.oid = c.relnamespace "
            "where n.nspname = 'public' and c.relname = 'message_claim_checks'").fetchone()
        # contype 'f' = foreign key, 'c' = check. confdeltype 'c' = on delete cascade.
        foreign_keys = conn.execute(
            "select confrelid::regclass::text, confdeltype from pg_constraint "
            "where conrelid = 'public.message_claim_checks'::regclass and contype = 'f'").fetchall()
        checks = [r[0] for r in conn.execute(
            "select pg_get_constraintdef(oid) from pg_constraint "
            "where conrelid = 'public.message_claim_checks'::regclass and contype = 'c'").fetchall()]
        state_checks = [r[0] for r in conn.execute(
            "select pg_get_constraintdef(oid) from pg_constraint "
            "where conrelid = 'public.messages'::regclass and contype = 'c' "
            "and pg_get_constraintdef(oid) like '%%check_state%%'").fetchall()]
    assert state == ("text", "YES")                  # null = not checked (old answers, refusals, questions)
    assert columns == {
        "message_id": ("uuid", "NO"),
        "k": ("integer", "NO"),
        "start_at": ("integer", "NO"),
        "end_at": ("integer", "NO"),
        "claim_text": ("text", "NO"),
        "cites": ("ARRAY", "NO"),
        "supported": ("boolean", "NO"),
        "scores": ("jsonb", "NO"),
        "joined": ("double precision", "YES"),
        "checker": ("text", "NO"),
        "revision": ("text", "NO"),
    }
    # Same as the other chat tables: RLS on, no policies = the Supabase API sees nothing.
    assert rls_and_policies == (True, 0)
    # The checks go with their answer (and so with the chat: messages cascade from conversations).
    assert foreign_keys == [("messages", "c")]
    # Postgres prints a check in its own form, e.g. "CHECK ((end_at > start_at))": compare without spaces/brackets.
    def bare(definition):
        return definition.replace(" ", "").replace("(", "").replace(")", "")
    assert sorted(bare(c) for c in checks) == sorted([
        "CHECKk>=0", "CHECKstart_at>=0", "CHECKend_at>start_at", "CHECKcardinalitycites>0"])
    assert len(state_checks) == 1
    assert "'checked'::text" in state_checks[0] and "'failed'::text" in state_checks[0]
    # The primary key (message_id, k) starts with message_id: "the checks of this message" and the
    # cascade from messages use it, so no separate index is needed.
    assert "message_id" in _indexed_columns("message_claim_checks")


def test_schema_has_injection_columns_and_table():
    # Migration 006: per-chunk injection flags, and per answer the flagged passages it was shown.
    with pool.connection() as conn:
        chunk_columns = dict((r[0], (r[1], r[2])) for r in conn.execute(
            "select column_name, data_type, is_nullable from information_schema.columns "
            "where table_schema = 'public' and table_name = 'chunks' and column_name like 'injection%%'").fetchall())
        columns = dict((r[0], (r[1], r[2])) for r in conn.execute(
            "select column_name, data_type, is_nullable from information_schema.columns "
            "where table_schema = 'public' and table_name = 'message_flagged_sources'").fetchall())
        rls_and_policies = conn.execute(
            "select c.relrowsecurity, (select count(*) from pg_policies p "
            "  where p.schemaname = 'public' and p.tablename = 'message_flagged_sources') "
            "from pg_class c join pg_namespace n on n.oid = c.relnamespace "
            "where n.nspname = 'public' and c.relname = 'message_flagged_sources'").fetchone()
        foreign_keys = conn.execute(
            "select confrelid::regclass::text, confdeltype from pg_constraint "
            "where conrelid = 'public.message_flagged_sources'::regclass and contype = 'f'").fetchall()
        checks = [r[0] for r in conn.execute(
            "select pg_get_constraintdef(oid) from pg_constraint "
            "where conrelid = 'public.message_flagged_sources'::regclass and contype = 'c'").fetchall()]
        chunk_checks = [r[0] for r in conn.execute(
            "select pg_get_constraintdef(oid) from pg_constraint "
            "where conrelid = 'public.chunks'::regclass and contype = 'c' "
            "and pg_get_constraintdef(oid) like '%%injection%%'").fetchall()]
        primary_key = conn.execute(
            "select pg_get_constraintdef(oid) from pg_constraint "
            "where conrelid = 'public.message_flagged_sources'::regclass and contype = 'p'").fetchone()[0]

    # All nullable: null flag = not scanned (detector failed, or indexed before 006), never "clean".
    assert chunk_columns == {
        "injection_flag": ("boolean", "YES"),
        "injection_score": ("double precision", "YES"),
        "injection_rule": ("text", "YES"),
        "injection_start": ("integer", "YES"),
        "injection_end": ("integer", "YES"),
    }
    assert columns == {
        "message_id": ("uuid", "NO"),
        "position": ("integer", "NO"),
        "n": ("integer", "YES"),              # null = shown to the model but not cited
        "filename": ("text", "NO"),
        "page": ("integer", "NO"),
    }
    assert rls_and_policies == (True, 0)
    assert foreign_keys == [("messages", "c")]  # no link to chunks or documents: survives their deletion

    def bare(definition):
        return definition.replace(" ", "").replace("(", "").replace(")", "").replace('"', "")
    assert sorted(bare(c) for c in checks) == sorted(["CHECKposition>=0", "CHECKn=position+1", "CHECKpage>=1"])
    chunk_bare = [bare(c) for c in chunk_checks]
    assert len(chunk_bare) == 4
    assert "CHECKinjection_start>=0" in chunk_bare
    assert "CHECKinjection_end>injection_start" in chunk_bare
    assert "CHECKinjection_startISNULL=injection_endISNULL" in chunk_bare
    assert any("injection_score>=" in c and "injection_score<=" in c for c in chunk_bare)
    assert bare(primary_key) == "PRIMARYKEYmessage_id,position"
    assert "message_id" in _indexed_columns("message_flagged_sources")
