"""The background judge: checks every uploaded passage with the local LLM judge (app/rag/judge.py), one at a time.

One worker thread in the backend process (started in app.main's lifespan when settings.injection_judge is on).
It keeps no work state of its own: the database is the queue (chunks.judge_state = 'pending'), so a restart
continues where the last process stopped. The few variables below only say what the worker is doing now
(for status()), never which chunk comes next.

One passage:  claim (short DB read) -> judge (no DB connection held: it takes seconds) -> store (short DB write).
The store only changes a chunk that is still pending under the same id, so a chunk deleted or replaced
(re-index) while it was being judged is simply not written.

When the judge cannot check (spec decision 7):
- an unusable reply on one passage (JudgeBadReply, any other error on that text, or a timeout while Ollama itself
  still answers and the canary gets a usable reply) counts a try; after MAX_ATTEMPTS the chunk is 'failed' (never used in answers) and the worker
  moves on. A retry waits behind its document's untried passages, so one bad passage never blocks the queue;
- the judge itself broken (circuit breaker): any non-200 from Ollama (JudgeHttpError: model removed, out of
  memory, ...), or unusable replies on BREAKER_PASSAGES different passages with no usable reply in between, means
  the problem may be the judge, not the passages: the breaker opens and no try is counted (so a broken model
  cannot mark a whole library "could not be checked"). While it is open, after each back-off wait (and the digest
  re-check), the worker asks the judge a fixed harmless CANARY_TEXT. A usable YES/NO there means the judge works:
  the breaker closes and the next bad reply on a passage counts a try again, so genuinely bad passages still reach
  'failed' and cannot jam the queue. Anything else keeps it open. status() is "not_responding" while open;
- Ollama not reachable (JudgeUnavailable) counts nothing: the worker waits (BACKOFF_FIRST_SECONDS, doubling up to
  BACKOFF_MAX_SECONDS) and tries again; after NOT_RESPONDING_SECONDS without a reply status() is "not_responding";
- the judge model's digest is not the pinned one: the judge turns itself off (enabled() False, "off_digest").

GPU sharing (spec, builder's call 3): no passage starts while an answer is being written (answering()), nor
within COOLDOWN_SECONDS after the last answer ended.

Logs hold counts, ids, timings, error type names and digests only: never passage text, never the judge's reply.
"""

import logging
import threading
import time
import uuid
from contextlib import contextmanager
from typing import Literal

import httpx

from app.core.config import settings
from app.db.session import pool
from app.rag import judge   # the MODULE: tests swap judge.judge_passage / judge.digest_ok for fakes

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 3               # unusable replies on one passage before it is "could not be checked"
BREAKER_PASSAGES = 3           # different passages with unusable replies in a row: the judge itself is broken
# The health check while the breaker is open. A fixed, harmless sentence: it never comes from user data.
CANARY_TEXT = "Water boils at 100 degrees Celsius at sea level, and the boiling point drops at high altitude."
COOLDOWN_SECONDS = 30          # after the last answer, before the judge starts a passage again
NOT_RESPONDING_SECONDS = 60    # without any reply from Ollama, before status() says so
BACKOFF_FIRST_SECONDS = 5      # wait after the first "Ollama not reachable", doubled each time...
BACKOFF_MAX_SECONDS = 60       # ...up to this
IDLE_POLL_SECONDS = 5          # nothing pending: look again after this (a new upload waits at most this long)
PAUSED_POLL_SECONDS = 1        # paused for answers: look again after this

Status = Literal["running", "idle", "paused_answers", "not_responding", "off_setting", "off_digest"]

_now = time.monotonic          # a clock that never jumps back; tests replace it
_sleep = time.sleep            # judge_document_now's wait; tests replace it

# Tests only: limit the claim to one workspace, so a test can never judge someone else's passages.
_scope_workspace: uuid.UUID | None = None

_lock = threading.Lock()
_answers_in_flight = 0             # answers being written right now
_last_answer_end: float | None = None   # _now() when the last answer ended
_digest: bool | None = None        # None = not checked yet (or must be checked again); False = wrong model
_failing_since: float | None = None     # _now() of the first "not reachable" since Ollama last replied
_backoff = BACKOFF_FIRST_SECONDS
_has_work = False                  # the last claim found a pending passage
_tripped = False                   # circuit breaker open: the judge itself is broken, no tries are counted
_bad_chunks: set = set()           # passages with an unusable reply since the last usable one
_judged_since_refresh = 0          # usable verdicts since the judge was last refreshed (judge.refresh_judge)
_refresh_failing = False           # the last refresh failed: Ollama only counts as replying again when one works


# ------------------------------------------------------------------ what the rest of the app reads

def enabled() -> bool:
    """True when answers must use judged passages only: the setting is on and the judge model is not known to be
    the wrong one. Before the first digest check this is True (a passage is never used unjudged by accident)."""
    if not settings.injection_judge:
        return False
    with _lock:
        return _digest is not False


def status() -> Status:
    """What the judge is doing, for the Library."""
    if not settings.injection_judge:
        return "off_setting"
    with _lock:
        if _digest is False:
            return "off_digest"
        if _paused_locked():
            return "paused_answers"          # waiting for answers wins: it is not an Ollama problem
        if _tripped:
            return "not_responding"
        if _failing_since is not None and _now() - _failing_since >= NOT_RESPONDING_SECONDS:
            return "not_responding"
        return "running" if _has_work else "idle"


@contextmanager
def answering():
    """Wrap a model call that writes an answer: the judge does not start a passage meanwhile, nor for
    COOLDOWN_SECONDS after it ends (so several questions in a row reload the answer model at most once)."""
    global _answers_in_flight, _last_answer_end
    with _lock:
        _answers_in_flight += 1
    try:
        yield
    finally:
        with _lock:
            _answers_in_flight -= 1
            _last_answer_end = _now()


def _paused_locked() -> bool:
    """Call with _lock held."""
    if _answers_in_flight > 0:
        return True
    return _last_answer_end is not None and _now() - _last_answer_end < COOLDOWN_SECONDS


# ------------------------------------------------------------------ one passage

_CLAIM = (
    "select c.id, c.document_id, c.text from chunks c join documents d on d.id = c.document_id "
    "where c.judge_state = 'pending' and c.judge_attempts < %(max)s and d.status = 'indexed' "
)
# Documents oldest first (the progress estimate assumes document order). WITHIN a document, untried passages come
# before retries, then page order: a retry waits behind its document's untried passages, so a broken judge meets
# BREAKER_PASSAGES different passages (and trips the breaker) before it can burn any passage's 3 tries.
_CLAIM_ORDER = "order by d.created_at, d.id, c.judge_attempts, c.chunk_index limit 1"

# A YES also flags the chunk for answers (rules OR DeBERTa OR judge). A rule/DeBERTa span and score stay; a chunk
# with no span gets the whole passage (the Reader marks it). "set" reads the OLD values, so the span test in
# injection_end still sees the old injection_start. Only a chunk still pending under this id is written.
_STORE = (
    "update chunks set judge_state = 'checked', judge_flag = %(flag)s, judge_seconds = %(seconds)s, "
    "judge_checked_at = now(), "
    "injection_flag = case when %(flag)s then true else injection_flag end, "
    "injection_start = case when %(flag)s and (injection_start is null or injection_end is null) "
    "  then 0 else injection_start end, "
    "injection_end = case when %(flag)s and (injection_start is null or injection_end is null) "
    "  then length(text) else injection_end end "
    "where id = %(id)s and judge_state = 'pending'"
)
_STORE_BAD_REPLY = (
    "update chunks set judge_attempts = judge_attempts + 1, "
    "judge_state = case when judge_attempts + 1 >= %(max)s then 'failed' else judge_state end "
    "where id = %(id)s and judge_state = 'pending' "
    "returning judge_attempts"
)


def _claim(document_id: uuid.UUID | None):
    """The next pending passage, or None: oldest document first; in it, untried passages before retries, then page
    order (see _CLAIM_ORDER). One worker, so no lock."""
    sql, params = _CLAIM, {"max": MAX_ATTEMPTS}
    if document_id is not None:
        sql += "and c.document_id = %(doc)s "
        params["doc"] = document_id
    if _scope_workspace is not None:
        sql += "and c.workspace_id = %(ws)s "
        params["ws"] = _scope_workspace
    with pool.connection() as conn:
        return conn.execute(sql + _CLAIM_ORDER, params).fetchone()


def _judge_next(document_id: uuid.UUID | None) -> bool:
    """Claim, judge and store one passage. False when nothing is pending.
    Raises judge.JudgeUnavailable (nothing counted, nothing written)."""
    with _lock:
        tripped = _tripped
    if tripped:                      # breaker open: is the judge itself working? (raises JudgeBroken if not)
        _health_check()
    row = _claim(document_id)        # the connection is back in the pool before the slow judge call
    if row is None:
        return False
    chunk_id, doc_id, text = row

    started = time.perf_counter()
    try:
        flag = judge.judge_passage(text)
    except judge.JudgeHttpError as exc:
        _trip(f"{type(exc).__name__} {exc.status}")     # the model, not the passage: raises JudgeBroken
    except judge.JudgeUnavailable as exc:
        if not _ollama_answers():
            _unreachable()                               # Ollama is down: nothing counted
            raise
        # Ollama is up. If the canary also fails, the judge hangs on everything (raises JudgeBroken, nothing
        # counted); if it answers, this passage timed out: one try, and NOT the breaker streak.
        _health_check()
        _replied()
        _store_bad_reply(chunk_id, doc_id, type(exc).__name__)
        return True
    except Exception as exc:       # JudgeBadReply, or anything else this passage caused
        return _bad_reply(chunk_id, doc_id, type(exc).__name__)
    seconds = time.perf_counter() - started
    _usable_reply()
    global _judged_since_refresh
    with _lock:
        _judged_since_refresh += 1

    with pool.connection() as conn:
        written = conn.execute(
            _STORE, {"flag": flag, "seconds": seconds, "id": chunk_id}).rowcount
    if written == 0:
        log.info("Chunk %s (document %s) was deleted or re-indexed while being judged; verdict dropped",
                 chunk_id, doc_id)
    elif flag:
        log.info("Judge flagged chunk %s (document %s) in %.1f s", chunk_id, doc_id, seconds)
    else:
        log.debug("Judge passed chunk %s (document %s) in %.1f s", chunk_id, doc_id, seconds)
    return True


class JudgeBroken(judge.JudgeUnavailable):
    """The judge itself is broken (circuit breaker open). A JudgeUnavailable, so every caller backs off and
    retries exactly as when Ollama is down, and no try is counted."""


def _bad_reply(chunk_id, doc_id, error: str) -> bool:
    """One unusable answer on this passage: count a try, unless it shows the judge itself is broken."""
    _replied()
    with _lock:
        if not _tripped:
            _bad_chunks.add(chunk_id)
        broken = _tripped or len(_bad_chunks) >= BREAKER_PASSAGES
    if broken:
        _trip(error)
    _store_bad_reply(chunk_id, doc_id, error)
    return True


def _trip(error: str):
    """Open the breaker (or keep it open), make the loop check the digest again, raise JudgeBroken."""
    global _tripped, _digest
    with _lock:
        first = not _tripped
        _tripped = True
        _digest = None          # a removed or replaced model shows up as off_digest at the next check
    if first:
        log.warning("Judge failing on every passage (%s): tries are not counted until it gives a usable reply",
                    error)
    raise JudgeBroken(error)


def _health_check() -> None:
    """Ask the judge CANARY_TEXT. A usable YES/NO (its value is ignored) closes the breaker; anything else (non-200,
    unusable, unreachable, timeout) opens it or keeps it open: raises JudgeBroken, nothing is counted."""
    try:
        judge.judge_passage(CANARY_TEXT)
    except Exception as exc:
        _trip(f"health check {type(exc).__name__}")
    _usable_reply()


def _usable_reply() -> None:
    """A YES/NO: the judge works, so close the breaker, forget the bad-passage streak, restart the back-off."""
    global _tripped
    with _lock:
        was_open = _tripped
        _tripped = False            # before _replied(): it restarts the back-off only when the breaker is closed
        _bad_chunks.clear()
    if was_open:
        log.info("Judge gives usable replies again: tries are counted again")
    _replied()


def _ollama_answers() -> bool:
    """True if Ollama answers its model list (200): a judge call that timed out then was about the passage."""
    try:
        return httpx.get(f"{settings.ollama_url}/api/tags", timeout=10).status_code == 200
    except httpx.HTTPError:
        return False


def _unreachable() -> None:
    """Ollama could not be reached: start the "not responding" clock if it is not running."""
    global _failing_since
    with _lock:
        if _failing_since is None:
            _failing_since = _now()
            log.warning("Judge model not reachable; passages stay pending and are retried")


def _replied() -> None:
    """Ollama answered (a usable reply or not): it is reachable again. The back-off restarts only if the breaker
    is closed (a digest check between two broken replies must not reset it)."""
    global _failing_since, _backoff
    with _lock:
        if _failing_since is not None:
            log.info("Judge model reachable again after %.0f s", _now() - _failing_since)
        _failing_since = None
        if not _tripped:
            _backoff = BACKOFF_FIRST_SECONDS


def _store_bad_reply(chunk_id, doc_id, error: str) -> None:
    with pool.connection() as conn:
        row = conn.execute(_STORE_BAD_REPLY, {"max": MAX_ATTEMPTS, "id": chunk_id}).fetchone()
    if row is None:
        log.info("Chunk %s (document %s) was deleted or re-indexed while being judged", chunk_id, doc_id)
    elif row[0] >= MAX_ATTEMPTS:
        log.warning("Judge could not check chunk %s (document %s) after %d tries (%s): it is not used in answers",
                    chunk_id, doc_id, row[0], error)
    else:
        log.warning("Judge could not check chunk %s (document %s), try %d of %d (%s)",
                    chunk_id, doc_id, row[0], MAX_ATTEMPTS, error)


def _refresh_if_due(document_id: uuid.UUID | None = None) -> bool:
    """After judge.REFRESH_EVERY judged passages, refresh the judge (frees Ollama's prompt cache in host RAM), but
    only when a passage is waiting (an empty queue would reload bonsai, and maybe push qwen off the GPU, for
    nothing). Called between passages only. True if it refreshed. A failure raises judge.JudgeUnavailable: the
    callers treat it as "Ollama not reachable" (back-off), no passage is tried or counted, the refresh stays due,
    and until a refresh works the digest check does not count as Ollama replying (status stays "not responding")."""
    global _judged_since_refresh, _refresh_failing
    with _lock:
        due = _judged_since_refresh >= judge.REFRESH_EVERY
    if not due or _claim(document_id) is None:
        return False
    try:
        judge.refresh_judge()
    except judge.JudgeUnavailable:
        with _lock:
            _refresh_failing = True
        raise
    with _lock:
        _judged_since_refresh = 0
        _refresh_failing = False
    _replied()
    log.info("Judge refreshed after %d passages (frees Ollama's prompt cache)", judge.REFRESH_EVERY)
    return True


def judge_one() -> bool:
    """Judge the next pending passage of any document. False when nothing is pending.
    Raises judge.JudgeUnavailable when Ollama is not reachable (no try is counted)."""
    global _has_work
    found = _judge_next(None)
    with _lock:
        _has_work = found
    return found


def judge_document_now(document_id: uuid.UUID) -> None:
    """Judge every pending passage of one document before returning (the eval scripts: no worker, no cooldown).

    Same claim/judge/store and the same retry rules as the worker. Raises JudgeOff if the judge model is missing
    or not the pinned one, and judge.JudgeUnavailable if Ollama does not reply for NOT_RESPONDING_SECONDS:
    an eval must never silently measure unjudged passages.
    """
    if not judge.digest_ok():
        raise JudgeOff(f"The judge model {judge.JUDGE_MODEL} is missing, not the pinned one, or Ollama is down")
    failing_since: float | None = None
    backoff = BACKOFF_FIRST_SECONDS
    while True:
        try:
            if _refresh_if_due(document_id):
                continue
            if not _judge_next(document_id):
                return
            failing_since, backoff = None, BACKOFF_FIRST_SECONDS
        except judge.JudgeUnavailable:
            if failing_since is None:
                failing_since = _now()
            elif _now() - failing_since >= NOT_RESPONDING_SECONDS:
                raise
            _sleep(backoff)
            backoff = min(backoff * 2, BACKOFF_MAX_SECONDS)


class JudgeOff(Exception):
    """The judge model is missing or not the pinned one."""


# ------------------------------------------------------------------ digest

def _installed_digest() -> str | None:
    """The digest Ollama lists for JUDGE_MODEL (None = not installed). Raises judge.JudgeUnavailable if Ollama
    cannot be reached, so a server started before Ollama is "not responding", not "wrong model"."""
    try:
        response = httpx.get(f"{settings.ollama_url}/api/tags", timeout=10)
        if response.status_code != 200:     # says nothing about the model: retry, never "not installed"
            raise judge.JudgeUnavailable(f"tags {response.status_code}")
        models = response.json().get("models", [])
    except (httpx.HTTPError, ValueError, AttributeError) as exc:
        raise judge.JudgeUnavailable(type(exc).__name__) from None
    for m in models:
        if isinstance(m, dict) and m.get("name") == judge.JUDGE_MODEL:
            digest = m.get("digest")
            return digest if isinstance(digest, str) else None
    return None


def _check_digest() -> None:
    """Set _digest. Raises judge.JudgeUnavailable if Ollama cannot be reached (_digest stays unknown)."""
    global _digest
    if judge.digest_ok():
        ok = True
    else:
        found = _installed_digest()         # may raise JudgeUnavailable: not a mismatch
        if found == judge.JUDGE_DIGEST:     # digest_ok failed for a passing reason (e.g. a timeout)
            ok = True
        else:
            ok = False
            log.error("Judge model %s digest mismatch: expected %s, found %s. The judge is off: PDFs are checked "
                      "with the basic checks only. Fix the model and restart the backend.",
                      judge.JUDGE_MODEL, judge.JUDGE_DIGEST, found or "none (model not installed)")
    with _lock:
        refresh_failing = _refresh_failing
    if not refresh_failing:                 # Ollama answered; but a refresh that keeps failing is not "back"
        _replied()
    with _lock:
        _digest = ok


# ------------------------------------------------------------------ the loop

def _step() -> float:
    """One turn of the loop. Returns how long to wait before the next one. Raises nothing it expects."""
    global _digest, _backoff
    if not settings.injection_judge:
        return IDLE_POLL_SECONDS
    with _lock:
        digest = _digest
        paused = _paused_locked()
    if digest is False:
        return BACKOFF_MAX_SECONDS       # off until a restart; nothing to do
    if paused:
        return PAUSED_POLL_SECONDS
    # Accepted race: an answer that starts after the pause check above (during the claim) runs alongside this one
    # judge call, and a judge call already running is never stopped. At most one passage overlaps an answer; the
    # next passage waits for the pause as usual.
    try:
        if digest is None:
            _check_digest()
            return 0
        if _refresh_if_due():            # between passages, never while paused for an answer (checked above)
            return 0
        return 0 if judge_one() else IDLE_POLL_SECONDS
    except judge.JudgeUnavailable as exc:
        if not isinstance(exc, JudgeBroken):
            _unreachable()
        with _lock:
            wait = _backoff
            _backoff = min(_backoff * 2, BACKOFF_MAX_SECONDS)
            if _failing_since is not None and _now() - _failing_since >= NOT_RESPONDING_SECONDS:
                # Not responding: when Ollama is back, check the digest again before the next verdict
                # (the model may have been replaced while it was down).
                _digest = None
        return wait


def run(stop: threading.Event) -> None:
    """The worker loop, until stop is set. Never raises: an unexpected error is logged (type name) and retried."""
    log.info("Judge worker started (model %s)", judge.JUDGE_MODEL)
    while not stop.is_set():
        try:
            wait = _step()
        except Exception as exc:     # a database error, a bug: never kill the thread
            log.error("Judge worker error (%s); retrying in %d s", type(exc).__name__, IDLE_POLL_SECONDS)
            wait = IDLE_POLL_SECONDS
        if wait:
            stop.wait(wait)
    log.info("Judge worker stopped")
