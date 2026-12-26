"""Plain forms of names that carry editorial notation, added as EXTRA names (place#249).

``k(a)stel(l)u(m) Vartanị(---?)`` cannot be found by typing the place's name, so
``kastellum Vartanị`` is added beside it. The original is never changed or
removed. See ``developer/toponym-audit-2026-12.md`` for the measurements.
"""

from __future__ import annotations

import re
import unicodedata

#: GB1900 is left alone: its brackets are map annotations ("church (remains of)")
#: and the namespace is hidden by default.
SKIP_NAMESPACES = frozenset({"gb"})
MAX_LENGTH = 200
MAX_FORMS = 4

_NOTATION = re.compile(r"[()（）\[\]［］【】{}<>⟨⟩?？,，،/;；]|\.\.\.|…|---")
_LACUNA = re.compile(r"\.\.\.|…|---|\[\s*-|-\s*\]")
_GROUP = re.compile(r"\([^()]*\)|\[[^\[\]]*\]|\{[^{}]*\}|（[^（）]*）|【[^【】]*】|［[^［］]*］|⟨[^⟨⟩]*⟩|<[^<>]*>")
# Parentheses touching a letter of the same word: letters the editor supplied.
_EXPANSION = re.compile(r"(?<=[^\W\d_])\(([^\W\d_]{1,8})\)|\(([^\W\d_]{1,8})\)(?=[^\W\d_])")
# A square bracket written against a letter marks damage inside the word
# (``.[...]ari``) or describes a glyph (``[艹汾]川县``): what is left is not the name.
_INSIDE_WORD = re.compile(r"(?<=[^\W\d_])[\[［]|[\]］](?=[^\W\d_])")
_ALTERNATES = re.compile(r"[/;；]")
_COMMA = re.compile(r"[,，،]")


def _script(text: str) -> str:
    for c in text:
        if c.isalpha():
            return unicodedata.name(c, "UNKNOWN").split()[0]
    return "NONE"


def _tidy(text: str) -> str | None:
    text = re.sub(r"[?？(){}<>（）]", "", text)
    text = " ".join(text.split()).strip(" -–.:'\"")
    letters = sum(c.isalpha() for c in text)
    if letters == 0 or (letters == 1 and _script(text) not in ("CJK", "HANGUL")):
        return None
    return text


def plain_forms(name: str) -> list[str]:
    """Searchable forms of ``name``; ``[]`` if it carries no notation or is a fragment."""
    if not name or len(name) > MAX_LENGTH or not _NOTATION.search(name):
        return []
    if _INSIDE_WORD.search(name):
        return []
    # A group holding no letters is the editor's doubt or a lost word: "(---?)".
    s = _GROUP.sub(lambda m: "" if not any(c.isalpha() for c in m.group(0)[1:-1]) else m.group(0), name)
    if _script(s) in ("LATIN", "GREEK"):
        s = _EXPANSION.sub(lambda m: m.group(1) or m.group(2), s)
    s = _GROUP.sub(" ", s)
    if _LACUNA.search(s) or re.search(r"[\[\]［］]", s):
        return []
    forms: list[str] = []
    # Every alternate is a name ("Abbasid Caliphate/Buyid Dynasty"); after a
    # comma comes a qualifier, so only what precedes it is.
    for part in _ALTERNATES.split(s):
        form = _tidy(_COMMA.split(part)[0])
        if form and form != name and form not in forms:
            forms.append(form)
    return forms[:MAX_FORMS]


def add_derived_names(doc: dict, namespace: str | None = None) -> dict:
    """``doc`` with a plain form added for each name that needs one; the same
    object if none does. Added entries carry ``derived: true``. Idempotent."""
    namespace = namespace or doc.get("namespace") or str(doc.get("place_id") or "").split(":", 1)[0]
    toponyms = doc.get("toponyms")
    if namespace in SKIP_NAMESPACES or not isinstance(toponyms, list):
        return doc
    seen = {t.get("toponym_id") for t in toponyms if isinstance(t, dict)}
    added = []
    for entry in toponyms:
        if not isinstance(entry, dict) or entry.get("derived"):
            continue
        name, at, lang = str(entry.get("toponym_id") or "").rpartition("@")
        if not at or not lang:
            continue
        for form in plain_forms(name.strip()):
            toponym_id = f"{form}@{lang}"
            if toponym_id not in seen:
                seen.add(toponym_id)
                extra = {k: v for k, v in entry.items() if k not in ("toponym_id", "label")}
                added.append({**extra, "toponym_id": toponym_id, "derived": True})
    return {**doc, "toponyms": [*toponyms, *added]} if added else doc
