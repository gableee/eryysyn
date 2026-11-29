"""Split an answer into claims (cited sentences), with character spans into the original answer.

This is a port of frontend/src/shared/evidence.ts (splitSentences, claimsFor, ABBREVIATIONS, the glued-marker
rule). The two MUST change together, or the underlines in the chat would not match what the checker checked.

Answers arriving here were already cleaned by parse_answer, so every non-glued [n] is a real citation.
"""

import re
from dataclasses import dataclass

# Abbreviations whose full stop does not end a sentence (lower case, without the final dot).
ABBREVIATIONS = frozenset(
    ["e.g", "i.e", "dr", "mr", "mrs", "ms", "prof", "vs", "etc", "fig", "no", "approx", "p", "pp", "cf", "st"]
)

_MARKER = re.compile(r"\[([0-9]{1,3})\]")
_END = re.compile(r"[.!?]+(?=\s|\Z)")
# "...below 120. [1] Next" -> "...below 120 [1]. Next": a marker after the full stop belongs to its sentence.
_MOVE = re.compile(r"([.!?])(\s+)((?:\[[0-9]{1,3}\]\s*)+)")
_TAIL = re.compile(r"(?:\s*\[[0-9]{1,3}\])+\s*[.!?]*\Z")


@dataclass(frozen=True)
class Claim:
    k: int
    start: int
    end: int
    text: str
    cites: tuple[int, ...]


def _is_glued(text: str, at: int) -> bool:
    return at > 0 and (text[at - 1].isalnum() or text[at - 1] == "_")


def _sentence_spans(text: str) -> list[tuple[int, int]]:
    """(start, end) of each trimmed sentence of text. Abbreviations and decimals do not end a sentence."""
    spans: list[tuple[int, int]] = []

    def add(a: int, b: int) -> None:
        raw = text[a:b]
        lead = len(raw) - len(raw.lstrip())
        body = raw.strip()
        if body:
            spans.append((a + lead, a + lead + len(body)))

    start = 0
    for m in _END.finditer(text):
        end = m.end()
        last_word = re.split(r"\s+", text[start : m.start()])[-1].lower()
        if m.group() == "." and last_word in ABBREVIATIONS:
            continue
        add(start, end)
        start = end
    add(start, len(text))
    return spans


def split_sentences(text: str) -> list[str]:
    return [text[a:b] for a, b in _sentence_spans(text)]


def _strip_markers(sentence: str) -> str:
    def drop(m: re.Match[str]) -> str:
        whole = m.group()
        return whole if _is_glued(sentence, m.start() + whole.index("[")) else ""

    out = re.sub(r"\s*\[[0-9]{1,3}\]", drop, sentence)
    return re.sub(r"\s+([.!?])", r"\1", out).strip()


def _move_markers(answer: str) -> tuple[str, list[int], set[int]]:
    """The TS rewrite, plus for every char of the result its index in the original (and which chars are synthetic)."""
    out: list[str] = []
    origin: list[int] = []
    synthetic: set[int] = set()
    pos = 0
    for m in _MOVE.finditer(answer):
        for i in range(pos, m.start()):
            out.append(answer[i])
            origin.append(i)
        synthetic.add(len(out))
        out.append(" ")
        origin.append(m.start(1))
        for i in range(m.start(3), m.end(3)):
            out.append(answer[i])
            origin.append(i)
        for i in range(m.start(1), m.end(2)):
            out.append(answer[i])
            origin.append(i)
        pos = m.end()
    for i in range(pos, len(answer)):
        out.append(answer[i])
        origin.append(i)
    return "".join(out), origin, synthetic


def _cites(sentence: str) -> list[int]:
    return [int(m.group(1)) for m in _MARKER.finditer(sentence) if not _is_glued(sentence, m.start())]


def claims_for(answer: str, n: int) -> list[str]:
    """Each answer sentence that carries [n], markers removed, in order (same as the TS claimsFor)."""
    moved, _, _ = _move_markers(answer)
    return [_strip_markers(s) for s in split_sentences(moved) for c in _cites(s) if c == n]


def answer_claims(answer: str) -> list[Claim]:
    """One Claim per sentence that carries at least one marker, spans pointing into the original answer."""
    moved, origin, synthetic = _move_markers(answer)
    claims: list[Claim] = []
    for a, b in _sentence_spans(moved):
        sentence = moved[a:b]
        found = _cites(sentence)
        if not found:
            continue
        e = b
        tail = _TAIL.search(sentence)
        if tail and not _is_glued(sentence, tail.start() + tail.group().index("[")):
            e = a + tail.start()
        if e in synthetic:
            end = origin[e] + 1  # the marker was after the full stop: the span keeps the full stop
        else:
            end = origin[e - 1] + 1
        claims.append(Claim(len(claims), origin[a], end, _strip_markers(sentence), tuple(dict.fromkeys(found))))
    return claims


def previous_sentence(answer: str, start: int) -> str:
    """The last sentence of answer before position start, markers removed ("" if none)."""
    sentences = [_strip_markers(s) for s in split_sentences(answer[:start])]
    return next((s for s in reversed(sentences) if s), "")
