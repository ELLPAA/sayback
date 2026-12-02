from __future__ import annotations

import re

_ABBREV_RE = re.compile(
    r"\b(?:e\.g|i\.e|etc|vs|dr|mr|mrs|ms|prof|sr|jr|fig|no|st|al|inc|ltd|co|approx)\.",
    re.IGNORECASE,
)
_ACRONYM_CONT_RE = re.compile(r"\b(?:[A-Z]\.){2,}(?=\s+[a-z0-9])")
_INITIAL_RE = re.compile(r"(?:(?<=[\s(])|^)[A-Z]\.(?=\s+[A-Z])")
_LEADING_LIST_NUM_RE = re.compile(r"^\d{1,3}\.(?=\s)")
_DOT_SENTINEL = "\ue000"

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[!?؟।.])\s+|(?<=[。！？])\s*")
_CLAUSE_SPLIT_RE = re.compile(r"(?<=[،,;؛:—–])\s+|(?<=[，、；：])\s*")
_TERMINAL_PUNCT = tuple(".!?؟।。！？:：؛;")


def _is_cjk_char(ch: str) -> bool:
    if not ch:
        return False
    cp = ord(ch)
    return (
        0x3040 <= cp <= 0x30FF
        or 0x3400 <= cp <= 0x4DBF
        or 0x4E00 <= cp <= 0x9FFF
        or 0x3000 <= cp <= 0x303F
        or 0xFF00 <= cp <= 0xFFEF
    )


def _join_units(a: str, b: str) -> str:
    if not a:
        return b
    if not b:
        return a
    if _is_cjk_char(a[-1]) and _is_cjk_char(b[0]):
        return a + b
    return f"{a} {b}"


def _hard_wrap(text: str, max_chars: int) -> list[str]:
    if len(text) <= max_chars:
        return [text]
    return [text[i : i + max_chars].strip() for i in range(0, len(text), max_chars) if text[i : i + max_chars].strip()]


def _split_long_unit(unit: str, max_chars: int) -> list[str]:
    if len(unit) <= max_chars:
        return [unit]
    if " " not in unit:
        return _hard_wrap(unit, max_chars)

    words = unit.split(" ")
    parts: list[str] = []
    cur = ""
    for w in words:
        if not w:
            continue
        if len(w) > max_chars:
            if cur:
                parts.append(cur)
                cur = ""
            parts.extend(_hard_wrap(w, max_chars))
            continue
        cand = f"{cur} {w}" if cur else w
        if len(cand) <= max_chars:
            cur = cand
        else:
            if cur:
                parts.append(cur)
            cur = w
    if cur:
        parts.append(cur)
    return parts


def _split_long_sentence(sentence: str, max_chars: int) -> list[str]:
    if len(sentence) <= max_chars:
        return [sentence]
    clauses = [c.strip() for c in _CLAUSE_SPLIT_RE.split(sentence) if c.strip()]
    if len(clauses) <= 1:
        return _split_long_unit(sentence, max_chars)

    expanded: list[str] = []
    for cl in clauses:
        if len(cl) > max_chars:
            expanded.extend(_split_long_unit(cl, max_chars))
        else:
            expanded.append(cl)

    merged: list[str] = []
    cur = ""
    for cl in expanded:
        cand = _join_units(cur, cl)
        if len(cand) <= max_chars or not cur:
            cur = cand
        else:
            merged.append(cur)
            cur = cl
    if cur:
        merged.append(cur)
    return merged


def _protect_abbreviations(line: str) -> str:
    s = _ABBREV_RE.sub(lambda m: m.group(0).replace(".", _DOT_SENTINEL), line)
    s = _ACRONYM_CONT_RE.sub(lambda m: m.group(0).replace(".", _DOT_SENTINEL), s)
    s = _INITIAL_RE.sub(lambda m: m.group(0).replace(".", _DOT_SENTINEL), s)
    s = _LEADING_LIST_NUM_RE.sub(lambda m: m.group(0).replace(".", _DOT_SENTINEL), s)
    return s


def _restore_abbreviations(text: str) -> str:
    return text.replace(_DOT_SENTINEL, ".")


def chunk_text(
    cleaned_text: str,
    min_chars: int = 38,
    max_chars: int = 240,
) -> list[str]:
    """Split sanitized text into natural 1-2 sentence chunks for responsive pause/prev/next playback."""
    if not cleaned_text or not cleaned_text.strip():
        return []
    max_chars = max(16, int(max_chars))

    raw_units: list[str] = []
    for raw_line in cleaned_text.split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        if not line.endswith(_TERMINAL_PUNCT) and len(line.split()) >= 3:
            line = line + "."
        protected = _protect_abbreviations(line)
        for sent in _SENTENCE_SPLIT_RE.split(protected):
            s = _restore_abbreviations(sent).strip()
            if s:
                raw_units.extend(_split_long_sentence(s, max_chars=max_chars))

    if not raw_units:
        return []

    chunks: list[str] = []
    buf = ""
    for unit in raw_units:
        if not buf:
            buf = unit
            continue
        cand = _join_units(buf, unit)
        if len(buf) < min_chars and len(cand) <= max_chars:
            buf = cand
        else:
            chunks.append(buf)
            buf = unit
    if buf:
        if chunks and len(buf) < 20:
            cand_last = _join_units(chunks[-1], buf)
            if len(cand_last) <= max_chars:
                chunks[-1] = cand_last
            else:
                chunks.append(buf)
        else:
            chunks.append(buf)

    return chunks
