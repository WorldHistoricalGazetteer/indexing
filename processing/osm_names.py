"""Which name an OSM/OHM feature goes by (place#389).

A feature need not carry a plain ``name``: many have only ``name:en``,
``name:ru`` or ``old_name``. Requiring ``name`` dropped about 10,000 OHM
features from the index. Shared by both authority scripts and the geometry
passes that mirror their predicate.

Tags are an osmium ``TagList`` (iterates ``Tag`` objects) throughout.
"""

from __future__ import annotations

import re

from processing.helpers import language_subtag_or_none
from processing.temporal import attested_at, lifespan

#: Name-bearing keys besides ``name`` and ``name:<language>``, best first.
# A language code is two or three letters, perhaps with a script or variant.
# Checked here as well because ``language_subtag_or_none`` lets everything
# through where pycountry is not installed, and a feature must not be titled
# by its ``name:etymology`` or ``name:signed``.
_LANGUAGE_SHAPE = re.compile(r"^[a-z]{2,3}(?:[-_].+)?$")
_AFTER_LANGUAGES = ("official_name", "alt_name", "old_name")


def _values(value: str) -> list[str]:
    return [v.strip() for v in (value or "").split(";") if v.strip()]


def _candidates(tags) -> list[tuple[str, str]]:
    """``(key, value)`` for every name a feature without ``name`` carries, in
    order of preference: English, the international name, a Latin-script
    romanisation, any other language, then official, alternative and old names."""
    ranked: list[tuple[int, int, str, str]] = []
    for position, tag in enumerate(tags):
        key = tag.k
        if key == "name:en":
            rank = 0
        elif key == "int_name":
            rank = 1
        elif key.startswith("name:"):
            subkey = key[5:]
            lang = language_subtag_or_none(subkey) if _LANGUAGE_SHAPE.match(subkey) else None
            if lang is None:
                continue  # name:etymology, name:signed and the like
            rank = 2 if "latn" in lang.lower() else 3
        elif key in _AFTER_LANGUAGES:
            rank = 4 + _AFTER_LANGUAGES.index(key)
        else:
            continue
        for value in _values(tag.v):
            ranked.append((rank, position, key, value))
    return [(key, value) for _, _, key, value in sorted(ranked, key=lambda r: r[:2])]


def display_name(tags) -> str | None:
    """``name`` if the feature has one, else its best other name, else None."""
    if "name" in tags:
        return tags["name"]
    found = _candidates(tags)
    return found[0][1] if found else None


def unlisted_names(tags) -> list[tuple[str, str]]:
    """``("und", value)`` for the names a ``name``-less feature carries outside
    ``name:<language>`` (those are collected separately). Empty when the
    feature has ``name``: what is indexed for it does not change."""
    if "name" in tags:
        return []
    seen = {display_name(tags)}
    out = []
    for key, value in _candidates(tags):
        if not key.startswith("name:") and value not in seen:
            seen.add(value)
            out.append(("und", value))
    return out


# ---------------- DATED NAMES ----------------
# `name:-2007`, `name:de:1945-1990`, `old_name:1938`: a former name with the
# years it was in use in the key. Three or four digits, so that a numbered key
# (`name:en1`) is never read as a year.
_DATED_KEY = re.compile(
    r"^(?:name|old_name):(?:(?P<lang>[^:]+):)?"
    r"(?:(?P<start>\d{3,4})?(?P<dash>-)(?P<end>\d{3,4})?|(?P<year>\d{3,4}))$")


def dated_names(key: str, value: str) -> list[tuple[str, str, list]]:
    """``(language, name, timespans)`` for a date-suffixed name tag, else ``[]``.

    The timespans are the NAME's, not the feature's: ``a-b`` was in use from a to
    b, ``-b`` until b, ``a-`` from a, and a bare year is attested in that year.
    A language part that is not a language leaves the tag unread.
    """
    m = _DATED_KEY.match(key)
    if not m:
        return []
    lang = "und"
    if m["lang"]:
        lang = language_subtag_or_none(m["lang"])
        if lang is None:
            return []
    if m["year"]:
        spans = attested_at(int(m["year"]))
    else:
        start, end = (int(v) if v else None for v in (m["start"], m["end"]))
        if start is None and end is None:
            return []
        if start is not None and end is not None and start > end:
            return []
        spans = lifespan(start, end)
    return [(lang, name, spans) for name in _values(value)]
