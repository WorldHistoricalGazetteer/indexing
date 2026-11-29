"""Python mirrors of what the ``places`` ingest pipeline does to nested toponyms.

``schemas/places_pipeline.json`` (``extract_namespace``) runs inside
Elasticsearch on every full write to ``places``. Its toponym processor is
mirrored here so offline code can say what the index holds without asking it.

Two generations exist, and an index built under one is NOT what the other
produces — know which one you are comparing against:

* :func:`places_pipeline_ids` — the CURRENT pipeline (branch
  ``fix/places-pipeline-toponym-id``, 2026-11-29). ``toponym_id`` is stored
  exactly as the writer sent it (``name@lang``, the same raw form the
  ``toponyms`` index is built from); ``label`` is its name part. Entries are
  dropped only when they are not ``name@lang`` at all (no ``@``, blank name,
  empty lang), when the id is too long to index as a keyword term, or when the
  same raw id already appeared in the doc.
* :func:`legacy_places_pipeline_ids` — the pipeline every generation built
  before that change ran. It cut the name at the first ``(``, ``[``, ``{``,
  ``,``, `` - ``, `` / `` past position 0, trimmed it, dropped it if under 2
  UTF-16 units, truncated it to 200, and de-duplicated on the CUT id — so
  ``Westerly, RI@en`` and ``Westerly@en`` collapsed into one entry and
  ``長@ja`` vanished. Live ``places`` docs written before the new pipeline was
  PUT still hold these ids; :func:`legacy_cut_name` reproduces the cut for
  consumers that relied on it (``build_place_qualifiers``, ukhc
  ``build_variants``), which now apply it at READ time instead.

Painless strings are Java strings: ``length()`` counts UTF-16 code units (an
astral-plane character such as ``𠀀`` is 2) and ``trim()`` strips only
characters <= U+0020. The mirrors follow Java, not Python, on both.
"""

from __future__ import annotations

#: Ids longer than this many UTF-16 code units are dropped. Each unit is at
#: most 3 UTF-8 bytes (a surrogate pair, 2 units, is 4), so 8191 units is at
#: most 24,573 bytes — under Lucene's hard 32,766-byte keyword term limit,
#: past which ES rejects the WHOLE place document. Must equal the constant in
#: ``schemas/places_pipeline.json``.
MAX_TOPONYM_ID_UNITS = 8191

_JAVA_TRIM = "".join(chr(c) for c in range(0x21))


def utf16_len(s: str) -> int:
    """Java ``String.length()``: UTF-16 code units."""
    return len(s.encode("utf-16-le", "surrogatepass")) // 2


def java_trim(s: str) -> str:
    """Java ``String.trim()``: strips characters <= U+0020 only."""
    return s.strip(_JAVA_TRIM)


def _utf16_prefix(s: str, n: int) -> str:
    """Java ``s.substring(0, n)`` (may split a surrogate pair, as Java does)."""
    return s.encode("utf-16-le", "surrogatepass")[: 2 * n].decode(
        "utf-16-le", "surrogatepass")


def places_pipeline_ids(raw_ids: list[str]) -> list[str]:
    """The ``toponym_id`` list the CURRENT places pipeline stores for ``raw_ids``."""
    out, seen = [], set()
    for tid in raw_ids:
        if not isinstance(tid, str) or "@" not in tid:
            continue
        at = tid.rfind("@")
        if at <= 0:
            continue
        name, lang = tid[:at], tid[at + 1:]
        if not java_trim(name) or not lang:
            continue
        if utf16_len(tid) > MAX_TOPONYM_ID_UNITS:
            continue
        if tid in seen:
            continue
        seen.add(tid)
        out.append(tid)
    return out


def legacy_cut_name(name: str) -> str:
    """The cleaned name the LEGACY pipeline put in ``toponym_id``.

    Cut at the first ``(``, ``[``, ``{``, ``,``, then `` - ``, `` / `` (each only
    if past position 0), Java-trim, truncate to 200 UTF-16 units and trim again.
    May return a string under 2 units — the legacy pipeline then DROPPED the
    entry; callers wanting that behaviour must check :func:`utf16_len`.
    """
    name = _legacy_cut_untruncated(name)
    if utf16_len(name) > 200:
        name = java_trim(_utf16_prefix(name, 200))
    return name


def _legacy_cut_untruncated(name: str) -> str:
    for sep in ("(", "[", "{", ",", " - ", " / "):
        i = name.find(sep)
        if i > 0:
            name = name[:i]
    return java_trim(name)


def legacy_places_pipeline_ids(raw_ids: list[str]) -> list[str]:
    """The ``toponym_id`` list the LEGACY places pipeline stored for ``raw_ids``."""
    out, seen = [], set()
    for tid in raw_ids:
        if not isinstance(tid, str) or "@" not in tid:
            continue
        at = tid.rfind("@")
        if at <= 0:
            continue
        name, lang = tid[:at], tid[at + 1:]
        if not name or not lang:
            continue
        # The legacy order: cut + trim, THEN the < 2 check, THEN truncate.
        if utf16_len(_legacy_cut_untruncated(name)) < 2:
            continue
        cut = legacy_cut_name(name)
        nid = f"{cut}@{lang}"
        if nid not in seen:
            seen.add(nid)
            out.append(nid)
    return out
