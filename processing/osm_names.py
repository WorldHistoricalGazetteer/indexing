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
