# gateway/es_helpers.py
"""
Shared Elasticsearch query builders and helpers used by both the
reconcile and search endpoints.

Extracted from ``reconcile.py`` to avoid duplication.
"""

from __future__ import annotations

import asyncio
import json
import os
import logging
import re
import unicodedata
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from processing.type_schemes import (
    AAT_SCHEME,
    GEONAMES_SCHEME,
    PLEIADES_SCHEME,
    WIKIDATA_SCHEME,
)
from .fclass_aat import aat_ids_for
from .config import (
    ES_BACKEND,
    PLACES_INDEX,
    TOPONYMS_INDEX,
    get_elastic_password,
)
from .placeholders import PlaceholderRules, load_placeholder_rules

logger = logging.getLogger("gateway.es_helpers")


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

def es_auth():
    """Return (user, password) tuple for ES, or None."""
    password = get_elastic_password()
    if password:
        return ("elastic", password)
    return None


ES_HEADERS = {"Content-Type": "application/json"}


# ---------------------------------------------------------------------------
# Source attribution — which authorities does a result set draw on?
# ---------------------------------------------------------------------------

def collect_namespaces(records) -> list[str]:
    """Return the sorted set of distinct namespaces represented in ``records``.

    Every multi-record response echoes this at its root (place#157) so a
    consumer can resolve each source's licence terms in ONE registry lookup
    instead of re-deriving the set by string-splitting every result id. The
    gateway already knows the set per query, so the echo is both cheaper and
    robust against any future change to the ``{ns}:{id}`` id format.

    ``records`` may be response models (``SearchHit`` / ``CandidateHit`` /
    ``PlaceDetail``, all of which carry ``namespace`` + ``place_id``) or raw
    ES ``_source`` dicts. The stored ``namespace`` field is authoritative;
    the ``place_id`` prefix is only a fallback for a doc indexed before the
    ``extract_namespace`` pipeline populated it.
    """
    out: set[str] = set()
    for rec in records:
        if isinstance(rec, dict):
            ns = rec.get("namespace") or ""
            pid = rec.get("place_id") or ""
        else:
            ns = getattr(rec, "namespace", "") or ""
            pid = getattr(rec, "place_id", "") or ""
        if not ns and ":" in pid:
            ns = pid.split(":", 1)[0]
        if ns:
            out.add(ns)
    return sorted(out)


# ---------------------------------------------------------------------------
# Geometry extraction from a place ``_source`` (shared by extend + spatial)
# ---------------------------------------------------------------------------

def geom_class_of_place(src: dict) -> str | None:
    """The greatest extent among a place's geometries: area > line > point.

    None when the place has no geometry. A MultiPoint is "point" (place#405).
    """
    found = {g.get("geom_class") for g in src.get("geometries") or []
             if isinstance(g, dict)}
    return next((c for c in ("area", "line", "point") if c in found), None)


def extract_place_geoms(src: dict) -> list[dict]:
    """Extract GeoJSON geometry objects from a place ``_source``.

    Handles ES-wrapped (``{"geom": {...}}``), raw GeoJSON, and ``location``
    forms; falls back to a Point built from ``repr_point`` when no full
    geometry is present. Returns ALL geometries (not just the first), so
    multi-geometry places are tested in full.
    """
    geoms: list[dict] = []
    for g in src.get("geometries", []) or []:
        if not isinstance(g, dict):
            continue
        geom_obj = g.get("geom")
        if isinstance(geom_obj, dict) and geom_obj.get("type") and geom_obj.get("coordinates"):
            geoms.append({"type": geom_obj["type"], "coordinates": geom_obj["coordinates"]})
            continue
        if g.get("type") and g.get("coordinates"):
            geoms.append({"type": g["type"], "coordinates": g["coordinates"]})
            continue
        loc = g.get("location")
        if isinstance(loc, dict) and loc.get("type") and loc.get("coordinates"):
            geoms.append({"type": loc["type"], "coordinates": loc["coordinates"]})

    if not geoms:
        rp = extract_repr_point(src)
        if rp:
            geoms.append({"type": "Point", "coordinates": rp})
    return geoms


def extract_repr_point(src: dict) -> list[float] | None:
    """Extract ``[lon, lat]`` from a place's top-level or per-geometry repr_point."""
    rp = src.get("repr_point")
    if rp:
        if isinstance(rp, dict):
            return [rp.get("lon", 0), rp.get("lat", 0)]
        if isinstance(rp, list) and len(rp) == 2:
            return rp
    for g in src.get("geometries", []) or []:
        if not isinstance(g, dict):
            continue
        rp = g.get("repr_point")
        if rp:
            if isinstance(rp, dict):
                return [rp.get("lon", 0), rp.get("lat", 0)]
            if isinstance(rp, list) and len(rp) == 2:
                return rp
    return None


# ---------------------------------------------------------------------------
# Server-side name-form derivation (place#199)
# ---------------------------------------------------------------------------

#: What a variant match is worth relative to an equally good primary match: the
#: primary is the value the caller actually supplied.
#:
#: It is also a HARD FLOOR, not a free parameter. The tier ordering requires
#: ``LEXICAL_EXACT_BOOST × weight > LEXICAL_FUZZY_BOOST + 1.0`` — an exactly
#: spelled candidate must outrank the best possible inexact one — which with the
#: current tiers means ``weight > 0.875``. Anything lower and a primary's
#: near-miss-plus-phonetic could outrank another form's *exact* match. That is
#: why a DERIVED form (below) carries the same weight rather than a discounted
#: one: a gateway-derived form is the same kind of evidence as a client-derived
#: one, and there is no room beneath 0.9 to express the difference.
#:
#: Lives here rather than in reconcile.py so /api/search shares it verbatim.
VARIANT_SCORE_WEIGHT = 0.9

#: What a LOSSY derived form is worth — one that answers a narrower question
#: than the one asked, because it throws part of the query away.
#:
#: ``Melford, Long`` derives both ``Long Melford`` (a rearrangement: every token
#: survives) and ``Melford`` (a truncation: "Long" is gone). Scored equally, the
#: truncation won — real places called *Melford* took rank 1 from Long Melford,
#: which is the place#188 shape place#205 said must not regress. The fix is not
#: a tiebreak: ``name_resemblance`` prefers the truncation too (0.70 vs 0.56 —
#: it rewards the shared prefix and cannot see that tokens were reordered rather
#: than dropped). The fix is to price the readings differently, because they ARE
#: different evidence.
#:
#: Still comfortably above the ``LEXICAL_EXACT_BOOST`` floor of 0.7, so an exact
#: match on a lossy form still outranks every inexact candidate.
DERIVED_LOSSY_WEIGHT = 0.8

_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)


def derived_form_weight(query: str, form: str) -> float:
    """What a derived form's matches are worth, by how much of the query it keeps.

    A form carrying every token of the original is a rearrangement of the same
    question (``Melford, Long`` → ``Long Melford``) and scores as a full variant.
    A form missing tokens has answered a narrower one (``Melford``,
    ``Broxbourn``) and is discounted — useful, since the discarded token is often
    the very qualifier that blocked the match, but weaker.
    """
    q_tokens = {t.casefold() for t in _TOKEN_RE.findall(query or "")}
    f_tokens = {t.casefold() for t in _TOKEN_RE.findall(form or "")}
    if q_tokens <= f_tokens:
        return VARIANT_SCORE_WEIGHT
    # An accent fold discards no token, only their diacritics, so comparing the
    # raw casefolds would call it lossy and discount it as though a qualifier
    # had been dropped. Compare folded, and a pure fold scores as the full
    # variant it is.
    qf = {fold_accents(t).casefold() for t in _TOKEN_RE.findall(query or "")}
    ff = {fold_accents(t).casefold() for t in _TOKEN_RE.findall(form or "")}
    if qf <= ff:
        return VARIANT_SCORE_WEIGHT
    return DERIVED_LOSSY_WEIGHT


#: Ceiling on derived forms per query. Each one is another concurrent KNN pass,
#: and a string with both a bracket and a comma otherwise yields four. Three
#: covers every shape actually observed; the order below puts the highest-value
#: reading first, so a cap that bites drops the most speculative form.
MAX_DERIVED_FORMS = 3

#: Trailing phrases that mark an administrative qualifier rather than part of a
#: name — UK historic counties with all their variants (place#204), ISO country
#: names, and the UK's constituent countries. Built by
#: ``processing/build_place_qualifiers.py``; committed, so no startup lookup.
#:
#: WHY A VOCABULARY AND NOT A RULE. The morphological guard tried first — "don't
#: drop the last word if the word before it joins a name (*upon*, *on*, *le*,
#: *cum*, *St*)" — was measured against 1,178 real 3+-word toponyms from the prod
#: index and **fired on 82.7% of them**. It encodes English place-name
#: morphology and the index is global: ``Tamarack Creek Spring``, ``Huron Towers
#: Apartments``, ``Cerro los Pájaros``, ``Fonte do Sudre`` are ordinary names
#: whose last word is a generic or an adjective, and each would have cost a
#: wasted KNN pass. Asking instead "is the trailing phrase the name of an
#: administrative unit?" is the qualifier hypothesis stated directly, fires on
#: almost nothing, and is strictly MORE capable — it catches ``Kingston Surrey``,
#: which a structural guard has to refuse as ambiguous.
_QUALIFIERS_FILE = Path(__file__).with_name("data") / "place_qualifiers.json"

#: Longest trailing phrase tested against the vocabulary — enough for
#: "West Riding", "Greater London", "Northern Ireland".
MAX_QUALIFIER_WORDS = 3


@lru_cache(maxsize=1)
def _place_qualifiers() -> frozenset[str]:
    """The casefolded qualifier vocabulary; empty (feature off) if absent."""
    try:
        data = json.loads(_QUALIFIERS_FILE.read_text(encoding="utf-8"))
        return frozenset(data["qualifiers"])
    except Exception as e:  # never take discovery down over an optional aid
        logger.warning("place qualifiers unavailable (%s) — trailing-qualifier "
                       "forms disabled", e)
        return frozenset()


_BRACKET_PAIR_RE = re.compile(r"[(\[{][^()\[\]{}]*[)\]}]")
_BRACKET_CHAR_RE = re.compile(r"[()\[\]{}]")
_WHITESPACE_RE = re.compile(r"\s+")


#: Punctuation to ignore when testing a word against ``_NAME_CONNECTIVES``.
_TIDY_EDGE_RE = re.compile(r"^[^\w]+|[^\w]+$")


def _tidy_form(text: str) -> str:
    """Collapse whitespace and drop punctuation left dangling by an excision."""
    return _WHITESPACE_RE.sub(" ", text).strip().strip(" ,;:").strip()


def fold_accents(text: str) -> str:
    """Strip diacritics, keeping the letters. ``Valparaíso`` -> ``Valparaiso``.

    ACCENT FOLDING ONLY — deliberately NOT transliteration.

    Measured on 74,205 evaluation pairs: this earns +1.89% recall on the
    latin-query/non-latin-name stratum at NO measurable precision cost, and the
    reason it is safe is structural rather than lucky. Folding an accent cannot
    turn a Latin string into a match for a Cyrillic or CJK one, so it introduces
    no negative scoring above zero in either cross-script stratum — the safety
    margin there is the entire threshold (+0.6375), against +0.0281 for full
    romanisation.

    🛑 WHY `anyascii` IS NOT USED HERE, and please do not "complete" this.
    Full query romanisation measured better on recall (+11.36% corpus-wide
    against +1.89%) and is NOT authorised. Its worst-case negative sits 0.0281
    below the match threshold — 4.4% of it — and that figure comes from a
    negative set which is 98.22% trivially separable, so it is a LOWER BOUND on
    difficulty rather than an estimate of it. A production query stream carries
    adversarially similar names a matched-negative corpus does not
    (``Springfield``/``Springfield``, ``Newton``/``Newtown``), and the
    hard-negative set that would settle it does not exist yet. Folding accents
    is a narrow, bounded widening; romanising the query is a wide one, and the
    instrument to measure the wide one is missing.
    """
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFD", text)
    return unicodedata.normalize(
        "NFC", "".join(c for c in decomposed if not unicodedata.combining(c)))


def derive_name_forms(query: str) -> list[str]:
    """Extra name forms to try alongside a bracketed query.

    ``Broxbourn (St. Augustine)`` → ``["Broxbourn", "Broxbourn St. Augustine"]``.

    A parenthetical qualifier is the single most reliable reason a place name
    fails to match: the brackets are the reporter's editorial apparatus, not part
    of any indexed toponym, so the raw cell value is the one form guaranteed NOT
    to be in the index (place#199). Both readings are tried because both occur —
    the qualifier may be an aside to discard (``Broxbourn``) or part of the name
    with the brackets as punctuation (``Newcastle (upon Tyne)``).

    This mirrors what Map your Data derives client-side since place#188; forms it
    already sent dedupe away, so the work is not done twice. It exists for every
    OTHER caller — ``/api/search``, third-party reconciliation clients — which
    send the raw string and cannot match anything at all.

    A **comma** gets the same treatment (place#205): ``Bury St. Edmunds,
    Suffolk`` → ``["Bury St. Edmunds", "Suffolk Bury St. Edmunds"]``. The
    trailing-qualifier shape ``Place, County`` is how historical gazetteer
    columns are written, and none of the existing tiers reaches it — the full
    string is indexed nowhere, it is 9 edits from the head word so the near-miss
    tier cannot see it, it is longer than its target so ``starts``/``in`` do not
    apply, and the KNN embeds the whole string, so the qualifier dominates and
    the neighbourhood is unrelated. That last one is why the failure is not an
    empty result but a confident-looking wrong one: ``Bury St. Edmunds,
    Suffolk`` returned a Kazakh locality at score 100 (confidence 25.7) while
    the bare head word returns the right town at 99.4.

    Both readings again, because the string cannot tell you which it is: the
    tail may be a qualifier to drop (``Bury St. Edmunds, Suffolk``) or an
    index-style modifier to fold back in (``Melford, Long`` → ``Long Melford``).

    An **unpunctuated** trailing qualifier gets the head-word reading too:
    ``Bury St Edmunds Suffolk`` → ``Bury St Edmunds``, ``Kingston Surrey`` →
    ``Kingston``. Nothing in such a string says structurally where the name ends,
    so the drop fires only when the trailing phrase NAMES an administrative unit
    (``_place_qualifiers``); longest phrase first, so a two-word county is taken
    whole. That leaves ``Newcastle upon Tyne``, ``Weston super Mare``,
    ``Tamarack Creek Spring`` and ``Bury St Edmunds`` itself untouched. Measured
    on 1,178 real 3+-word toponyms it fires on 0.4%, against 82.7% for the
    morphological guard it replaced — see the note on ``_QUALIFIERS_FILE``.

    Deliberately still narrow: no de-hyphenation, and no general token subsets
    (combinatorial past three words).

    Unbalanced brackets degrade gracefully — the pair form finds nothing and
    drops out, the strip-the-characters form still works. Returns [] for a query
    with neither a bracket nor a comma, so nothing changes for the overwhelming
    majority.
    """
    raw = (query or "").strip()
    if not raw:
        return []
    seen = {raw.casefold()}
    forms: list[str] = []

    def _offer(candidate: str) -> None:
        candidate = _tidy_form(candidate)
        key = candidate.casefold()
        if candidate and key not in seen and len(forms) < MAX_DERIVED_FORMS:
            seen.add(key)
            forms.append(candidate)

    # Accent fold FIRST when it changes anything. It is the only LOSSLESS
    # derivation here — every token survives, merely unaccented — so if the
    # MAX_DERIVED_FORMS cap bites, this is the one worth keeping. It is also
    # the only one that helps a cross-script query, where nothing else reaches.
    folded = fold_accents(raw)
    if folded and folded.casefold() != raw.casefold():
        _offer(folded)

    if _BRACKET_CHAR_RE.search(raw):
        _offer(_BRACKET_PAIR_RE.sub(" ", raw))
        _offer(_BRACKET_CHAR_RE.sub(" ", raw))

    head, sep, tail = raw.partition(",")
    if sep and _tidy_form(head) and _tidy_form(tail):
        # Only a TWO-part form. "Kingston, Surrey, England" is a hierarchy, not
        # a qualified name, and splitting it here would guess at which level the
        # caller meant; the head word is still offered, which is the useful part.
        # Head word FIRST: it is the reading that rescues the common failure
        # (the trailing qualifier), so it is the one to keep if the cap bites.
        _offer(head)
        if "," not in tail:
            _offer(f"{tail} {head}")
    elif not sep:
        # No comma to lean on: drop the trailing phrase only when it NAMES an
        # administrative unit. Longest match first, so "West Riding" is taken
        # whole rather than leaving a stray "West".
        words = raw.split()
        vocabulary = _place_qualifiers()
        for size in range(min(MAX_QUALIFIER_WORDS, len(words) - 1), 0, -1):
            phrase = _TIDY_EDGE_RE.sub("", " ".join(words[-size:])).casefold()
            if phrase in vocabulary:
                _offer(" ".join(words[:-size]))
                break
    return forms


# ---------------------------------------------------------------------------
# Namespace scope — whole namespaces and contributed datasets
# ---------------------------------------------------------------------------

def split_namespace_scope(namespaces) -> tuple[list[str], list[str]]:
    """Split a ``namespaces`` scope into ``(namespace codes, dataset ids)``.

    A scope entry is either a namespace code (``"gn"``, ``"clio"``) or a
    contributed dataset's sub-namespace, ``"whg:<dataset_id>"`` — the id the
    gazetteer registry and the Atlas use for one contributed dataset, and the
    value every ``whg`` place doc carries in its ``dataset_id`` keyword
    (authorities/whg-places.py; ``write_staged_place_doc`` refuses a ``whg``
    doc without one). Such a doc's ``namespace`` is ``"whg"``, so a ``terms``
    clause on ``namespace`` never matched ``"whg:1203"``: browsing or searching
    one contributed dataset returned nothing (website place#332). An entry
    with a colon is a dataset id; anything else is a namespace code.
    """
    plain: list[str] = []
    datasets: list[str] = []
    for ns in namespaces or ():
        s = str(ns).strip()
        if s:
            (datasets if ":" in s else plain).append(s)
    return plain, datasets


def _any_of(clauses: list[dict]) -> dict:
    return clauses[0] if len(clauses) == 1 else {
        "bool": {"should": clauses, "minimum_should_match": 1}}


def toponym_scope_filter(namespaces) -> dict | None:
    """The toponyms-index filter for a ``namespaces`` scope, or None.

    With namespace codes only this is the ``terms`` clause on the toponym
    ``namespaces`` field, exactly as before. A dataset id matches toponyms
    attesting a place of that dataset: ``prefix`` on ``attestations`` (the
    place_ids, ``whg:<dataset_id>:<src_id>``) with the trailing colon, so
    ``whg:12`` does not also take ``whg:123``. Filtering on the toponym's
    ``whg`` code instead would draw the discovery window from every
    contributed dataset and let a small one lose all its names to big ones.
    """
    plain, datasets = split_namespace_scope(namespaces)
    if not datasets:
        return {"terms": {"namespaces": list(namespaces)}} if namespaces else None
    clauses: list[dict] = []
    if plain:
        clauses.append({"terms": {"namespaces": plain}})
    clauses += [{"prefix": {"attestations": f"{d}:"}} for d in datasets]
    return _any_of(clauses)


def places_scope_filter(namespaces) -> dict | None:
    """The places-index filter for a ``namespaces`` scope, or None: ``terms``
    on ``namespace`` for namespace codes (exactly as before), ``terms`` on
    ``dataset_id`` for contributed dataset ids, OR-ed when both are given."""
    plain, datasets = split_namespace_scope(namespaces)
    if not datasets:
        return {"terms": {"namespace": namespaces}} if namespaces else None
    clauses: list[dict] = []
    if plain:
        clauses.append({"terms": {"namespace": plain}})
    clauses.append({"terms": {"dataset_id": datasets}})
    return _any_of(clauses)


# ---------------------------------------------------------------------------
# Step 1 helpers — Toponym discovery
# ---------------------------------------------------------------------------

def build_toponym_text_clause(query: str, mode: str) -> dict:
    """Return the bare ES query clause for one toponym string in one mode.

    Split out of ``build_toponym_query`` so several name forms (a primary query
    plus its variants) can be OR-ed into a single discovery request.
    """
    if mode == "exact":
        # Case-insensitive (place#358): ``name.keyword`` has no normalizer, so
        # 'lidgate' never matched 'Lidgate'. ``name.raw`` is keyword +
        # lowercase_normalizer, so lowercase the value to match what is indexed.
        # Whitespace/diacritics are NOT folded (same strictness as before).
        text_query = {"term": {"name.raw": query.lower()}}
    elif mode == "starts":
        text_query = {
            "bool": {
                "should": [
                    {"prefix": {"name.raw": {"value": query.lower()}}},
                    {"match": {"name.prefix": {"query": query}}},
                ]
            }
        }
    elif mode == "in":
        # True infix ("contains") via the 2-3 char n-gram subfields, queried
        # with match_phrase so the query's n-grams must appear *consecutively*
        # — correct substring semantics for any query length, and fast (a normal
        # inverted-index lookup) instead of the old O(N) leading-wildcard on
        # name.raw. REQUIRES the `name.ngram` / `name_romanized.ngram` subfields
        # (toponyms schema); deploy this only against a toponyms index that has
        # them, else `in` returns nothing.
        text_query = {
            "bool": {
                "should": [
                    {"match_phrase": {"name.ngram": {"query": query}}},
                    {"match_phrase": {"name_romanized.ngram": {"query": query}}},
                ],
                "minimum_should_match": 1,
            }
        }
    elif mode == "exactci":
        # Case-insensitive exact name (``name.raw`` is a keyword under lowercase_normalizer).
        # What ``mode: familysearch`` means by ``name:X``. Lexical only: no KNN is ever involved.
        text_query = {"terms": {"name.raw": [query.strip().lower()]}}
    elif mode == "wildcard":
        # ``*`` / ``?`` with ``\\`` as the escape (the same syntax FamilySearch uses). The caller
        # forbids a leading wildcard, which would walk the whole term dictionary.
        text_query = {"wildcard": {"name.raw": {"value": query.strip().lower(), "case_insensitive": True}}}
    elif mode == "lexfuzzy":
        # Edit-distance fuzzy WITHOUT phonetics: the near-miss clause on its own.
        text_query = build_near_miss_clause(query, "fuzzy")
    else:
        # "fuzzy" (default) — best-fields multi-match with fuzziness
        text_query = {
            "bool": {
                "should": [
                    {
                        "multi_match": {
                            "query": query,
                            "fields": ["name^3", "name_romanized^2", "name.prefix"],
                            "type": "best_fields",
                            "fuzziness": "AUTO",
                            "prefix_length": 2,
                        }
                    },
                    # Exact keyword boost
                    {"term": {"name.raw": {"value": query.lower(), "boost": 5}}},
                ]
            }
        }

    return text_query


def build_toponym_query(
    query: str, mode: str, size: int = 200, namespaces: list[str] | None = None,
    variants: list[str] | None = None, variant_weight: float = 0.9,
    clause_builder=None,
) -> dict:
    """
    Build an ES query for the toponyms index based on mode.

    Returns an ES search body dict.  The ``_source`` always includes
    ``attestations`` so the caller can collect place_ids directly.

    ``namespaces`` (namespace *codes*, e.g. ``["iv"]``) pushes a
    ``terms`` filter on the toponym ``namespaces`` field INTO discovery, so the
    top-``size`` window is drawn only from the requested namespaces. Without it,
    a narrow namespace's matches for a common substring get squeezed out of the
    global top-``size`` and post-filtering yields nothing (the #127 symptom).

    ``variants`` are alternative name forms tried alongside ``query`` (issue
    place#144 / website #143 item 4). They are combined with ``dis_max`` +
    ``tie_breaker: 0`` so a toponym's score is its *best* single match rather
    than a sum over the forms it happens to resemble — matching the "keep the
    best score per place" accumulation in ``collect_place_ids``. Variant clauses
    carry ``variant_weight`` (< 1) so an equally good primary match still wins.
    """
    make_clause = clause_builder or build_toponym_text_clause
    text_query = make_clause(query, mode)

    if variants:
        clauses = [text_query]
        for variant in variants:
            clauses.append({"bool": {
                "must": [make_clause(variant, mode)],
                "boost": variant_weight,
            }})
        text_query = {"dis_max": {"queries": clauses, "tie_breaker": 0.0}}

    if namespaces:
        # Scope discovery to the requested namespaces so the top-`size` window
        # isn't dominated by large namespaces (fixes narrow-namespace `in`).
        text_query = {
            "bool": {
                "must": [text_query],
                "filter": [toponym_scope_filter(namespaces)],
            }
        }

    return {
        "size": size,
        "query": text_query,
        "_source": ["name", "lang", "attestations"],
    }


#: What an EXACT (case-insensitive) match on a name form is worth in
#: ``fuzzy``/``phonetic`` discovery, added on top of whatever the phonetic passes
#: scored that place.
#:
#: Deliberately above the phonetic ceiling. A KNN pass contributes at most 1.0
#: once normalised per pass, so any exactly-spelled candidate outranks any
#: purely-phonetic one, and a discounted variant's exact match still clears it.
#: Phonetic proximity is not discarded — it rides along as the ordering *within*
#: the exact-match tier.
#:
#: Raised 2.0 → 2.5 for place#205. The tier ordering requires
#: ``LEXICAL_EXACT_BOOST × weight > LEXICAL_FUZZY_BOOST + 1.0``; at 2.0 that put
#: the minimum usable form weight at 0.875, leaving no room beneath
#: ``VARIANT_SCORE_WEIGHT`` to say that one derived form is weaker evidence than
#: another. It has to be sayable: a form that DISCARDS part of the query is not
#: as good as one that merely rearranges it (see ``derived_form_weight``). At
#: 2.5 the floor is 0.7 and there is room to grade them.
#:
#: Shared by ``/api/search`` and ``/api/reconcile`` so the two cannot drift.
LEXICAL_EXACT_BOOST = 2.5


def build_lexical_exact_query(
    forms: list[str], namespaces: list[str] | None = None, size: int = 500,
) -> dict | None:
    """Exact, case-insensitive toponym lookup for a set of name forms.

    ``name.raw`` is a keyword field under ``lowercase_normalizer``, so a ``terms``
    clause over lowercased forms is a true exact match that still tolerates case
    ("NEWTON WITH SCALES" matches "Newton with Scales") without the asciifolding
    that would start conflating distinct names.

    This is the lexical half of ``fuzzy``/``phonetic`` discovery. KNN answers
    "what sounds like this" and is the only thing that ever answered; it does not
    reliably retrieve a toponym that is spelled *exactly* as asked. "Newton with
    Scales" is indexed with 3 attestations and never appeared anywhere in the
    200-candidate KNN pool, while cross-script neighbours filled it (place#197).

    Returns None when there is nothing to look up.
    """
    lowered = [f.strip().lower() for f in forms if f and f.strip()]
    if not lowered:
        return None
    query: dict = {"terms": {"name.raw": sorted(set(lowered))}}
    if namespaces:
        query = {"bool": {"must": [query],
                          "filter": [toponym_scope_filter(namespaces)]}}
    return {
        "size": size,
        "query": query,
        "_source": ["name", "lang", "attestations"],
    }


def apply_lexical_boost(
    hits: list[dict],
    place_scores: dict[str, float],
    form_boosts: dict[str, float],
    exclude_prefixes: tuple[str, ...] = (),
    include_prefixes: tuple[str, ...] = (),
    match_names: dict[str, str] | None = None,
    placeholder_rules: PlaceholderRules | None = None,
) -> int:
    """Add a flat boost to every place attested by an exactly-matching toponym.

    ``form_boosts`` maps a lowercased name form to the boost an exact match on it
    earns — the primary query more than a variant, mirroring
    ``variant_weight``/``score_scale`` elsewhere.

    The boost is **added** to whatever the phonetic passes found, not maxed with
    it, and it is larger than any score those passes can produce. Three
    consequences, all wanted:

    * a place spelled exactly as asked outranks every purely-phonetic neighbour,
      even one the KNN scored at its own ceiling;
    * within the exact-match tier, phonetic proximity survives as the tiebreak,
      so the 17 places called "Long Melford" still order sensibly;
    * a place found ONLY by exact spelling still enters the pool, which is how a
      record the KNN never retrieves becomes reachable at all.

    A place attested by several matching forms takes the single largest boost
    rather than their sum — matching a primary AND a variant is not evidence
    twice over.

    A placeholder name (place#216 — see ``gateway/placeholders.py``) earns
    nothing when excluded and ``demote_weight`` × the boost when demoted. The
    query "Unnamed" then no longer exact-matches 28 features called "Unnamed".

    Returns the number of places boosted.
    """
    rules = placeholder_rules if placeholder_rules is not None else load_placeholder_rules()
    best: dict[str, float] = {}
    best_name: dict[str, str] = {}
    for hit in hits:
        source = hit.get("_source", {})
        name = source.get("name") or ""
        boost = form_boosts.get(name.strip().lower())
        if not boost:
            continue
        boost *= rules.weight(name)
        if boost <= 0:
            continue
        for pid in source.get("attestations", []):
            if not pid:
                continue
            if include_prefixes and not pid.startswith(include_prefixes):
                continue
            if exclude_prefixes and pid.startswith(exclude_prefixes):
                continue
            if boost > best.get(pid, 0.0):
                best[pid] = boost
                best_name[pid] = name
    for pid, boost in best.items():
        place_scores[pid] = place_scores.get(pid, 0.0) + boost
        if match_names is not None:
            # The exact hit now dominates this place's score, so it is the match
            # to report — keep name and score agreeing as collect_place_ids does.
            match_names[pid] = best_name[pid]
    return len(best)


# ---------------------------------------------------------------------------
# The near-miss lexical tier (place#199)
# ---------------------------------------------------------------------------
#
# Discovery in ``fuzzy``/``phonetic`` mode had exactly two channels: phonetic
# KNN, and an EXACT ``terms`` lookup. Nothing in between — so a name form that
# is *nearly* how a toponym is spelled contributed only whatever the KNN
# happened to think of it, and a variant could help only by being spelled
# exactly as indexed. That is close to the opposite of what variants are for:
# since place#188 Map-your-Data deliberately sends DERIVED forms (de-bracketed,
# inverted, de-hyphenated) precisely because the raw cell value cannot match.
#
# `Broxbourn (St. Augustine)` + variant `Broxbourn` returned a result set
# byte-identical to the query with no variants at all, while `Broxbourn` ALONE
# finds Broxbourne perfectly (place#199). The record is trivially reachable
# lexically — `mode=starts` and `mode=in` both return it today — fuzzy discovery
# simply never looked.
#
# So: a third pass, between the two. It scores on how much the retrieved name
# ACTUALLY resembles a queried form, which keeps the tier absolute (an ES text
# score is not) and keeps junk out of a scale the client has to threshold on.

#: What a *perfect* near-miss is worth. Below the phonetic ceiling of 1.0 and
#: well below ``LEXICAL_EXACT_BOOST``, so the tiers stay strictly ordered:
#: exact (≥ 1.8) > near-miss + phonetic (≤ 1.75) > phonetic alone (≤ 1.0).
#: An exact match therefore still outranks every inexact candidate — the
#: invariant place#197 was fixed to establish — while an inexact form that
#: genuinely resembles an indexed name can now outrank pure phonetic noise.
#:
#: 2026-11-13: 0.75 -> 1.15 (override: ``GATEWAY_LEXICAL_FUZZY_BOOST``). At 0.75 a place found ONLY by
#: this tier (a near-exact spelling the phonetic pass did not retrieve) scored at most 0.75 x resemblance,
#: while the best phonetic neighbour of ANY query scores ~1.0 (the embedding space is saturated, see
#: ``knn_pass_quality``): a junk neighbour beat the right answer. On the near-miss evaluation set
#: (``evaluation/nearmiss``, dev n=611) raising it lifted unscoped hit@10 0.661 -> 0.746 and OCR/keyboard
#: errors from 0.28/0.22 to ~0.6, with correctly spelt queries unchanged; 1.1-1.35 is a plateau. The tier
#: order still holds: exact (2.5, >= 2.25 for a variant) > near-miss + phonetic (<= 1.15 + 1.0) > phonetic.
LEXICAL_FUZZY_BOOST = float(os.getenv("GATEWAY_LEXICAL_FUZZY_BOOST", "1.15"))

#: Minimum resemblance a retrieved name must have to a queried form before it
#: earns anything at all. The near-miss ES clause is OR-over-terms, so a long
#: query ("Minster-in-Sheppy (St. Mary and St. Sexburgh)") retrieves anything
#: sharing one common token; without a floor those would all take the full tier
#: boost on the strength of matching "St".
LEXICAL_FUZZY_FLOOR = 0.5


def name_resemblance(a: str, b: str) -> float:
    """Absolute lexical resemblance of two name strings, 0–1.

    ``difflib``'s ratio over the casefolded strings: 2·M/T, where M is the total
    matched characters and T the combined length. Symmetric, needs no index
    statistics, and — unlike a BM25 score — means the same thing for every query,
    which is what lets the near-miss tier be an ABSOLUTE contribution rather than
    one more relative band (see ``absolute_confidence``).

    ``autojunk`` is off: its heuristic (ignore characters appearing in >1% of a
    200+-character sequence) is aimed at source diffs and does nothing useful for
    toponyms, but would silently change scores for a long name.
    """
    left, right = (a or "").strip().casefold(), (b or "").strip().casefold()
    if not left or not right:
        return 0.0
    return SequenceMatcher(None, left, right, autojunk=False).ratio()


#: Restore the pre-2026-11-13 near-miss clause (fuzzy expansion over the edge-n-gram
#: ``name.prefix`` field too). Off by default; the switch exists for rollback only.
NEAR_MISS_FUZZY_NGRAM = os.getenv("GATEWAY_NEAR_MISS_FUZZY_NGRAM", "0").strip() == "1"

#: Letters at the START of a name that must match exactly before fuzziness applies. Was 2. A first-letter
#: slip ("Seddam" for Zeddam, "Jordo" for Gordo) cannot be found when the first two letters must match; 1
#: found far more of them (with the boost above, near-miss evaluation dev hit@10 0.661 -> 0.822 unscoped,
#: held-out test 0.657 -> 0.811) for ~5% more near-miss latency; 0 found ~3 points more but cost ~38%.
#: Override: ``GATEWAY_NEAR_MISS_PREFIX_LENGTH`` (set 2 to restore the old behaviour).
NEAR_MISS_PREFIX_LENGTH = int(os.getenv("GATEWAY_NEAR_MISS_PREFIX_LENGTH", "1"))


def build_near_miss_clause(query: str, mode: str = "fuzzy") -> dict:
    """The text clause for the near-miss tier ONLY (``/api/search`` keeps its own).

    The previous clause ran ``fuzziness: AUTO`` across ``name.prefix`` as well. That
    field is edge-n-grammed, so every prefix of every name is a term: fuzzy expansion
    over it walks an enormous dictionary in every segment of every shard, and it was
    the dominant cost of the whole near-miss search (median 75 ms of Elasticsearch
    time against 11 ms without it, on the live index, idle).

    What the n-gram field is FOR here — a truncated form such as ``Broxbourn``
    reaching ``Broxbourne`` — needs no fuzziness at all: the query term is itself an
    indexed prefix gram, so a plain ``match`` finds it. Typo tolerance stays on the
    whole-name fields, where it belongs.

    Measured on 242 real toponyms corrupted with 1-2 transcription errors, through the
    full reconcile pipeline: unscoped hit@10 0.405 -> 0.405 and MRR 0.342 -> 0.342;
    country-scoped hit@10 0.572 -> 0.568 (one query in 236); reconcile median 178 ->
    92 ms. Tighter variants (fixed ``AUTO:4,8``, size 100, fewer expansions) saved a
    few ms more and cost 0.4-1.3 points of recall, so they were not adopted.
    """
    if NEAR_MISS_FUZZY_NGRAM or mode != "fuzzy":
        return build_toponym_text_clause(query, mode)
    return {
        "bool": {
            "should": [
                {"multi_match": {
                    "query": query,
                    "fields": ["name^3", "name_romanized^2"],
                    "type": "best_fields",
                    "fuzziness": "AUTO",
                    "prefix_length": NEAR_MISS_PREFIX_LENGTH,
                }},
                # Exact (un-fuzzed) prefix retrieval on the edge-n-gram field.
                {"match": {"name.prefix": {"query": query}}},
                # Exact keyword boost, unchanged.
                {"term": {"name.raw": {"value": query.lower(), "boost": 5}}},
            ]
        }
    }


def build_lexical_fuzzy_query(
    forms: list[str], namespaces: list[str] | None = None, size: int = 200,
    variant_weight: float = 0.9,
) -> dict | None:
    """Near-miss (spelled *almost* like this) toponym lookup for a set of forms.

    Reuses the ``fuzzy`` text clause — ``multi_match`` over
    ``name^3, name_romanized^2, name.prefix`` with ``fuzziness: AUTO`` — which
    was until now unreachable for ``mode="fuzzy"``, because that mode routes to
    the KNN branch and only an unrecognised mode string ever fell through to it.
    No reindex is needed: every field it touches is live in the prod toponyms
    index.

    Retrieval only. What each hit is WORTH is decided in Python by
    ``apply_lexical_near_miss``, so the tier does not inherit ES's
    corpus-relative scoring.

    Returns None when there is nothing to look up.
    """
    cleaned = [f.strip() for f in forms if f and f.strip()]
    if not cleaned:
        return None
    return build_toponym_query(
        cleaned[0], "fuzzy", size=size, namespaces=namespaces,
        variants=cleaned[1:] or None, variant_weight=variant_weight,
        clause_builder=build_near_miss_clause,
    )


def apply_lexical_near_miss(
    hits: list[dict],
    place_scores: dict[str, float],
    form_weights: dict[str, float],
    exclude_prefixes: tuple[str, ...] = (),
    include_prefixes: tuple[str, ...] = (),
    match_names: dict[str, str] | None = None,
    placeholder_rules: PlaceholderRules | None = None,
) -> int:
    """Add a resemblance-scaled boost for places whose name nearly matches a form.

    ``form_weights`` maps each queried name form (as supplied — the resemblance
    is computed against the real string) to its weight: 1.0 for the primary
    query, ``VARIANT_SCORE_WEIGHT`` for a variant.

    A place's contribution is ``LEXICAL_FUZZY_BOOST × resemblance × weight`` for
    its best (name, form) pair, and is **added** to whatever the phonetic passes
    scored — the same additive-tier treatment as ``apply_lexical_boost``, so a
    place found both ways outranks one found only one way, and a place found ONLY
    by near-miss still enters the pool. Names below ``LEXICAL_FUZZY_FLOOR``
    contribute nothing rather than a little: a name that does not resemble the
    query is not weak evidence, it is no evidence.

    ``match_names`` is updated only when this tier is the place's dominant
    evidence, so an exact or strong phonetic match keeps reporting its own name.

    A placeholder name (place#216) contributes nothing when excluded and is
    scaled by ``demote_weight`` when demoted, before it competes.

    Returns the number of places boosted.
    """
    forms = [(f, w) for f, w in form_weights.items() if f and f.strip()]
    if not forms or not hits:
        return 0
    rules = placeholder_rules if placeholder_rules is not None else load_placeholder_rules()
    best: dict[str, float] = {}
    best_name: dict[str, str] = {}
    scored: dict[str, float] = {}   # name → contribution (names repeat across hits)
    for hit in hits:
        source = hit.get("_source", {}) or {}
        name = source.get("name") or ""
        if not name:
            continue
        contribution = scored.get(name)
        if contribution is None:
            contribution = 0.0
            for form, weight in forms:
                resemblance = name_resemblance(form, name)
                if resemblance < LEXICAL_FUZZY_FLOOR:
                    continue
                contribution = max(
                    contribution, LEXICAL_FUZZY_BOOST * resemblance * weight)
            contribution *= rules.weight(name)
            scored[name] = contribution
        if contribution <= 0:
            continue
        for pid in source.get("attestations", []) or []:
            if not pid:
                continue
            if include_prefixes and not pid.startswith(include_prefixes):
                continue
            if exclude_prefixes and pid.startswith(exclude_prefixes):
                continue
            if contribution > best.get(pid, 0.0):
                best[pid] = contribution
                best_name[pid] = name
    for pid, contribution in best.items():
        prev = place_scores.get(pid, 0.0)
        place_scores[pid] = prev + contribution
        if match_names is not None and contribution > prev:
            match_names[pid] = best_name[pid]
    return len(best)


# ---------------------------------------------------------------------------
# Absolute match quality (place#199 C)
# ---------------------------------------------------------------------------

#: Minimum cosine a KNN neighbour must clear to be returned at all. Shared by
#: /api/search and /api/reconcile so the score→quality mapping below always
#: matches the floor the queries actually ask for.
KNN_SIMILARITY_FLOOR = 0.7


def knn_pass_quality(hits: list[dict],
                     similarity: float = KNN_SIMILARITY_FLOOR) -> float:
    """How good a KNN pass's BEST hit is in ABSOLUTE terms, on 0–1.

    ``collect_place_ids(normalise=True)`` divides a pass by its own top score, so
    the pass's best hit becomes exactly 1.0 however bad it is — necessary,
    because raw cosines to *different* query vectors are not comparable
    (place#197), but it means a pass that found nothing scores the same as a pass
    that found the answer. That is why a variant could not rescue a primary that
    matched only noise (place#199).

    Multiplying the whole pass by this factor restores the absolute dimension
    without touching the within-pass ordering place#197 established. The toponyms
    ``embedding`` field is ``similarity: cosine``, for which ES scores
    ``(1 + cosine) / 2``; we invert that and rescale the usable band
    ``[floor, 1]`` onto ``[0, 1]``, so a neighbour scraping the similarity floor
    contributes ~nothing and a near-identical one contributes ~everything.

    MEASURED, 2026-08-20, prod toponyms (20 queries) — READ BEFORE "IMPROVING"
    THE FLOOR. The embedding space is saturated at the top: the 200 nearest
    neighbours of *anything* sit above cosine 0.93, so this mapping's usable
    range is ~[0.97, 1.0] and the ``similarity`` floor barely bites. The obvious
    fix — raise the floor to ~0.99, where same-script queries separate perfectly
    (genuine ≥ 0.998, junk ≤ 0.988) — is WRONG. Genuine cross-script phonetic
    matches, the thing Symphonym exists for, live in the junk band:
    ``Brocksborne → Броксборн`` 0.9964, ``Sant Petersburg → Saint-Petersburg``
    0.9940, ``Nyoo York → نيويورك`` 0.9930, ``Marsails → مارساليس`` 0.9878 —
    against a junk ceiling of 0.9881 (``Minster-in-Sheppy (…) → Shams I``).
    They overlap, so no cosine threshold separates them and a tighter floor would
    silently delete the cross-script matches.

    The consequence for callers: this factor is honest but nearly inert in
    practice, and absolute match quality comes from the LEXICAL tiers
    (``apply_lexical_boost`` / ``apply_lexical_near_miss``), not from the cosine.
    That is also why the client's own lexical resemblance check was the right
    instinct rather than a workaround (place#199 C).

    RE-MEASURED ON v8, 2026-09-15, same five pairs, prod ``/api/embed`` + the
    live index. **The conclusion above is unchanged. Its evidence is not, and
    the numbers had to be replaced before someone acted on the v7 ones.**

    ```
                                          v7        v8     delta
      Brocksborne -> Броксборн         0.9964    0.9910   -0.0054
      Sant Petersburg -> Saint-Pet…    0.9940    0.9881   -0.0059
      Nyoo York -> نيويورك              0.9930    0.9756   -0.0174
      Marsails -> مارساليس              0.9878    0.9769   -0.0109
      Minster-in-Sheppy -> Shams I     0.9881    0.5707   -0.4174  (JUNK)
    ```

    The junk pair fell off a cliff while the genuine ones barely moved, so on
    THESE pairs v8 separates what v7 could not. ⚠ **That is five pairs, and the
    aggregate still overlaps**: on the frozen 4,000-pair test set v8A's 5th
    percentile of retrievable positives is 0.8111 against a 99th percentile of
    negatives of 0.8685. Better than v7's 0.7404 / 0.9531, still inverted.

    🛑 **So raising the floor is still wrong, and v8 makes the case STRONGER,
    not weaker.** The genuine cross-script matches moved DOWN — `Nyoo York →
    نيويورك` 0.9930 → 0.9756, `Marsails → مارساليس` 0.9878 → 0.9769 — so a floor
    at ~0.99, already wrong under v7, would now delete more of exactly what
    Symphonym exists to find. The saturation the note describes also survives:
    the 200th neighbour of the nonsense query ``Xqzwvlm`` still sits at 0.9323.

    What DID change is that the existing 0.7 floor now does real work: the junk
    pair at 0.5707 falls below it and contributes nothing, where under v7 it
    scored 0.9881 and contributed almost everything.
    """
    if not hits:
        return 0.0
    top = max((hit.get("_score") or 0.0) for hit in hits)
    if not 0.0 <= top <= 1.0:
        # Not the cosine score-scale this mapping assumes (a mapping change, or
        # a different similarity metric). Refuse to guess — leave the pass
        # unscaled rather than silently mangling every score.
        logger.warning("knn_pass_quality: unexpected KNN score %.4f — "
                       "not the cosine scale; leaving the pass unscaled", top)
        return 1.0
    span = 1.0 - similarity
    if span <= 0:
        return 1.0
    cosine = 2.0 * top - 1.0
    return max(0.0, min(1.0, (cosine - similarity) / span))


#: The ceiling of the additive discovery scale: a place spelled exactly as asked,
#: which therefore also tops the near-miss tier and sits at cosine 1.0 in the
#: phonetic one. Anything a query can score divided by this is an absolute
#: measure of how well it matched.
MAX_DISCOVERY_SCORE = LEXICAL_EXACT_BOOST + LEXICAL_FUZZY_BOOST + 1.0


def absolute_confidence(raw_score: float) -> float:
    """Map a raw discovery score onto an absolute 0–100 confidence.

    The displayed ``score`` is normalised by the POOL's best score, so a query
    that matched nothing still returns 100/99/99 and the number carries no
    information about whether anything matched — which is how wrong candidates
    were auto-confirming at Map-your-Data's 90 default (place#198/#199), and why
    the client had to add its own lexical resemblance check.

    Every term of the raw score is now absolute — the exact tier is a flat
    constant, the near-miss tier is ``name_resemblance``, and the phonetic tier
    is scaled by ``knn_pass_quality`` — so dividing by the ceiling gives a number
    that is monotonic in real match quality and comparable BETWEEN queries.

    🛑 "Match quality" here means NAME-MATCH quality and nothing else, and that
    sentence has been misread (place#264). Every term above is a name term, so
    this number carries **no geographic component** and **cannot distinguish two
    places that share a name**: `Newcastle` in New South Wales scores exactly as
    well as `Newcastle` in Tyne and Wear. It answers "does this string match?",
    never "is this the right place?". A caller auto-confirming on it needs a
    second, non-name signal — scope, ``ccodes`` or type. An external consumer
    read it as place-identity confidence and spent an audit discovering that it
    is not.
    Meaningful only for ``fuzzy``/``phonetic`` discovery; text modes leave it
    null rather than publish a number on a different scale.
    """
    if raw_score <= 0 or MAX_DISCOVERY_SCORE <= 0:
        return 0.0
    return round(min(100.0, raw_score / MAX_DISCOVERY_SCORE * 100.0), 1)


def build_phonetic_knn(
    query: str,
    lang: str = "und",
    k: int = 200,
    similarity: float = 0.7,
    query_vector: list[int] | None = None,
    query_vector_model: str | None = None,
    namespaces: list[str] | None = None,
) -> dict | None:
    """
    Build a KNN query body using Symphonym.

    When ``query_vector`` is supplied (a client-computed int8 embedding) the
    server-side embed is skipped. Returns None if Symphonym is unavailable.

    ``namespaces`` PRE-filters the neighbour search (ES ``knn.filter``), the
    same ``terms`` clause the lexical passes use. Without it the ``k`` nearest
    toponyms came from every source and only then were cut to the caller's
    scope, so a query scoped to a small source could lose all its neighbours
    to bigger ones before the cut (PLATO tools Scope, 2026-10-12).
    """
    try:
        from . import symphonym
        body = symphonym.build_knn_query(
            name=query, lang=lang, k=k,
            num_candidates=max(k * 2, 400),
            query_vector=query_vector,
            query_vector_model=query_vector_model,
            extra_filter=(toponym_scope_filter(list(namespaces))
                          if namespaces else None),
        )
        body["knn"]["similarity"] = similarity
        body["_source"] = ["name", "lang", "attestations"]
        return body
    except Exception as e:
        logger.warning(f"Symphonym unavailable for phonetic KNN: {e}")
        return None


def collect_place_ids(
    hits: list[dict],
    place_scores: dict[str, float],
    exclude_prefixes: tuple[str, ...] = (),
    include_prefixes: tuple[str, ...] = (),
    match_names: dict[str, str] | None = None,
    score_scale: float = 1.0,
    normalise: bool = False,
    placeholder_rules: PlaceholderRules | None = None,
) -> None:
    """
    Walk toponym hits and accumulate ``{place_id: best_score}`` from the
    ``attestations`` field.

    Args:
        include_prefixes: When non-empty, **only** place_ids starting with
            one of these prefixes are kept (positive namespace filter).
        exclude_prefixes: Place_ids starting with any of these are dropped
            (negative namespace filter).  Applied after the inclusion check.
        match_names: When provided, records ``{place_id: toponym_name}`` for the
            hit that produced each place's *best* score — the ``query_match.name``
            shipped in the clustering fuel. Updated in lock-step with
            ``place_scores`` so name and score always agree.
        score_scale: Multiplier applied to each hit's score before it competes
            for the per-place best. Folds in *separate* discovery passes — e.g.
            the per-variant KNN searches — at a slight discount to the primary
            query, mirroring the ``variant_weight`` boost of the text path.
        normalise: Divide every hit's score by the top score **of this call's
            own hit list** before applying ``score_scale``. Required whenever a
            call folds in a pass run against a *different* query — the KNN
            searches per name variant. Their raw ``_score``s are cosines to
            different query vectors and are NOT commensurable: how close a
            toponym sits to ``"Newton-with-Scales"`` says nothing about how it
            ranks among the neighbours of ``"Newton with Scales"``, so a variant
            with a tight neighbourhood returned higher raw cosines than the
            primary's genuine hits and its junk won the ``max`` outright
            (place#197). Normalising makes each pass contribute a *relative*
            score in ``(0, 1]``, so the discounted variant tops out at
            ``score_scale`` and the primary's best match — the exact name the
            user supplied — can never be displaced by a variant's neighbour.
        placeholder_rules: The place#216 rule set (defaults to the configured
            file). An EXCLUDED name is dropped before anything else happens —
            including before ``normalise`` picks the pass's top score, so a
            placeholder that happened to be the KNN's nearest neighbour does not
            set the scale for the genuine hits beneath it. A DEMOTED name's
            score is multiplied by ``demote_weight``; it still enters the pool,
            so it can still be returned when nothing better exists.
    """
    rules = placeholder_rules if placeholder_rules is not None else load_placeholder_rules()
    if rules.active:
        weighted = []
        for hit in hits:
            w = rules.weight(hit.get("_source", {}).get("name", ""))
            if w > 0:
                weighted.append((hit, w))
    else:
        weighted = [(hit, 1.0) for hit in hits]
    if normalise:
        top = max((hit.get("_score") or 0.0) for hit, _ in weighted) if weighted else 0.0
        score_scale = (score_scale / top) if top > 0 else 0.0
    for hit, name_weight in weighted:
        score = (hit.get("_score") or 0.0) * score_scale * name_weight
        name = hit.get("_source", {}).get("name", "")
        for pid in hit.get("_source", {}).get("attestations", []):
            if not pid:
                continue
            if include_prefixes and not pid.startswith(include_prefixes):
                continue
            if exclude_prefixes and pid.startswith(exclude_prefixes):
                continue
            prev = place_scores.get(pid, 0.0)
            if score > prev:
                place_scores[pid] = score
                if match_names is not None:
                    match_names[pid] = name


def rank_candidate_ids(place_scores: dict[str, float], pool_k: int) -> list[str]:
    """Return the top-``pool_k`` discovered place_ids, best discovery score first.

    The Step-2 places query is a pure ``filter`` bool, so every hit scores the
    same and ES's ``size`` cut hands back an ARBITRARY doc-order page. Handing it
    the whole discovery set therefore drops candidates *before* they are ranked
    whenever discovery finds more ids than the fetch window. Pre-ordering the
    ``terms`` list by discovery score (tiebroken on place_id for stable
    pagination) makes the window the genuine top-K instead.

    Shared by ``/api/search`` and ``/api/reconcile`` — reconcile lacked it, which
    is how ``variants`` (up to 200 extra toponyms' worth of attestations per
    extra form) evicted the correct match entirely (place#197).
    """
    return sorted(
        place_scores.keys(),
        key=lambda p: (place_scores[p], p), reverse=True,
    )[:pool_k]


# ---------------------------------------------------------------------------
# Step 2 helpers — Place filtering
# ---------------------------------------------------------------------------


def _has_geometries(bounds: dict) -> bool:
    """Return True only if the GeoJSON geometry contains actual geometry data."""
    if not bounds:
        return False
    geom_type = bounds.get("type", "")
    if geom_type == "GeometryCollection":
        return bool(bounds.get("geometries"))
    return bool(geom_type)
# ---------------------------------------------------------------------------
# Temporal filtering — the four-bound encoding (place#164, place#169)
# ---------------------------------------------------------------------------

#: Where a place's dates can sit, each as the nested chain leading to them: on a
#: name, on a geometry, or on the place itself. All three count. Until 26 Dec
#: 2026 only names were read, so 287,820 places dated on their geometry alone
#: (many of them in contributed datasets) behaved as undated. Relation-level
#: timespans date a relationship, not the place, and are still not consulted.
DATED_PATHS = (("toponyms", "toponyms.timespans"),
               ("geometries", "geometries.timespans"),
               ("timespans",))

_BOUNDS = tuple(f"{side}.{qualifier}" for side in ("start", "end")
                for qualifier in ("in", "earliest", "latest"))


def nested_along(chain: tuple, query: dict) -> dict:
    """``query`` wrapped in one ``nested`` per step of ``chain``, outermost first."""
    for path in reversed(chain):
        # ignore_unmapped: an index built before root timespans were nested
        # must still answer on its other paths.
        query = {"nested": {"path": path, "query": query, "ignore_unmapped": True}}
    return query


def dated_clause() -> dict:
    """The place states at least one year, anywhere ``DATED_PATHS`` looks."""
    return {"bool": {"should": [
        nested_along(chain, {"bool": {
            "should": [{"exists": {"field": f"{chain[-1]}.{b}"}} for b in _BOUNDS],
            "minimum_should_match": 1,
        }})
        for chain in DATED_PATHS
    ], "minimum_should_match": 1}}


#: How a date window is matched against a place's temporal bounds.
#:
#:   possibly   (start.earliest ?? -inf) <= Q <= (end.latest ?? +inf)
#:   definitely  start.latest <= Q <= end.earliest
#:
#: A source recording places *as they were* at a moment (OSM's dump, Index
#: Villaris in 1680) constrains one side of each bound only; the absent outer
#: bounds are what carry "unbounded", which is why no sentinel year is needed.
TEMPORAL_MODES = ("possibly", "definitely")
DEFAULT_TEMPORAL_MODE = "possibly"


def _bound_clause(primary: str, fallback: str, op: str, value: int,
                  unbounded_passes: bool) -> dict:
    """One side of the overlap test, reading ``primary ?? fallback``.

    ``in`` is the fallback everywhere because the sources that legitimately
    still use it (``ohm``, ``clio``, ``hgis``) mean it as an exact year — which
    is simultaneously the earliest and the latest that endpoint could be, so it
    stands in for whichever outer bound is being asked for.

    ``unbounded_passes`` distinguishes the two modes: with neither sub-field
    present the endpoint is unknown, which means *unbounded* to a possibly-alive
    query (it passes) and *no definite core* to a definitely-alive one (it fails).
    """
    should = [
        {"range": {primary: {op: value}}},
        {"bool": {
            "must_not": [{"exists": {"field": primary}}],
            "must": [{"range": {fallback: {op: value}}}],
        }},
    ]
    if unbounded_passes:
        should.append({"bool": {"must_not": [
            {"exists": {"field": primary}},
            {"exists": {"field": fallback}},
        ]}})
    return {"bool": {"should": should, "minimum_should_match": 1}}


def _temporal_filter(start_year: int | None, end_year: int | None,
                     mode: str, undated: bool) -> dict:
    """Filter clause for a date window, in ``possibly`` or ``definitely`` mode.

    The window is an interval, so the test is interval overlap: the place's start
    must not fall after the window ends, and its end must not fall before the
    window begins. Which bound stands for "the place's start" is what the mode
    selects.
    """
    if mode not in TEMPORAL_MODES:
        mode = DEFAULT_TEMPORAL_MODE
    definite = mode == "definitely"

    def overlaps(ts: str) -> dict:
        """One timespan at ``ts`` overlaps the window."""
        conditions: list[dict] = []
        if end_year is not None:
            # Started at/before the window ends. Possibly: the earliest it could
            # have started. Definitely: the latest it could have started — an
            # open-start feature (ukhc, un, vob_*, kain_par) has no definite
            # start, so it can be *possibly* alive in a window but never
            # *definitely* so.
            conditions.append(_bound_clause(
                f"{ts}.start.earliest" if not definite else f"{ts}.start.latest",
                f"{ts}.start.in", "lte", end_year, unbounded_passes=not definite,
            ))
        if start_year is not None:
            # Still there at/after the window begins. Possibly: the latest it
            # could have ended, absent meaning ongoing. Definitely: the earliest
            # it could have ended.
            conditions.append(_bound_clause(
                f"{ts}.end.latest" if not definite else f"{ts}.end.earliest",
                f"{ts}.end.in", "gte", start_year, unbounded_passes=not definite,
            ))
        return {"bool": {"must": conditions}}

    # Any one timespan, wherever it sits, is enough.
    match = {"bool": {"should": [
        nested_along(chain, overlaps(chain[-1])) for chain in DATED_PATHS
    ], "minimum_should_match": 1}}
    if not undated:
        return match

    # `undated` admits places carrying no temporal information at all, so a date
    # filter doesn't silently drop every undated record. The probe names all
    # six sub-fields: testing `in` alone (as it did until place#169) reads every
    # re-encoded attestation — which carries only earliest/latest — as undated.
    no_timespans = {"bool": {"must_not": [dated_clause()]}}
    return {"bool": {"should": [match, no_timespans], "minimum_should_match": 1}}


def area_only_clause() -> dict:
    """ES filter: the place has at least one geometry that ``spatial.is_areal``
    would accept (place#323). Evaluated per nested geometry, exactly as
    ``is_areal`` is per geometry: ``geom_class == "area"``, or — for legacy
    geometries with no ``geom_class`` at all — ``has_geom`` true. A line or a
    point carries ``geom_class`` and so can never take the legacy branch."""
    return {
        "nested": {
            "path": "geometries",
            "query": {"bool": {
                "should": [
                    {"term": {"geometries.geom_class": "area"}},
                    {"bool": {
                        "filter": [{"term": {"geometries.has_geom": True}}],
                        "must_not": [{"exists": {"field": "geometries.geom_class"}}],
                    }},
                ],
                "minimum_should_match": 1,
            }},
        }
    }


# Per-hit bound on `links` when /api/search is asked for them (include_links).
# A guard, not a budget: wd docs carry at most 20 Wikipedia URLs by
# construction (WIKIPEDIA_SITELINK_LANGS in authorities/wikidata-places.py) and
# the other authorities a handful of co-reference links each, so nothing the
# ingest code writes comes near it. Contributed LPF (`whg`) is the one source
# with no bound of its own.
MAX_HIT_LINKS = 400


def is_wikipedia_link(link: dict) -> bool:
    """A Wikipedia article URL (the wd sitelinks, stored as ``seeAlso``)."""
    return "wikipedia.org/" in (link.get("identifier") or "")


def format_hit_links(raw, cap: int = MAX_HIT_LINKS) -> tuple[list[dict], int]:
    """``_source.links`` → ``([{type, identifier}, ...], total)`` for a search hit.

    Same entry shape as ``/api/places``' ``PlaceDetail.links``. Wikipedia
    entries come first (stored order kept within each group) so that a cap,
    should one ever bite, cuts authority links before article links. ``total``
    is the count before the cap: ``total > len(links)`` is how a consumer can
    tell a list was cut.
    """
    links = [
        {"type": lnk.get("type") or "", "identifier": lnk.get("identifier") or ""}
        for lnk in (raw or [])
        if isinstance(lnk, dict)
    ]
    ordered = ([lnk for lnk in links if is_wikipedia_link(lnk)]
               + [lnk for lnk in links if not is_wikipedia_link(lnk)])
    return ordered[:cap], len(ordered)


_OSM_TYPE_KEYS = ("place", "natural", "water", "waterway", "historic",
                  "landuse", "boundary")
_GEONAMES_FILE = Path(__file__).resolve().parents[1] / "typesystem" / "data" / "geonames.json"


@lru_cache(maxsize=1)
def _geonames_classes() -> dict[str, str]:
    """``{"PPL": "P"}``: the feature class of each GeoNames feature code."""
    try:
        data = json.loads(_GEONAMES_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.warning("no GeoNames vocabulary at %s: bare codes match old "
                       "identifiers only", _GEONAMES_FILE)
        return {}
    return {str(v["value"]): fclass
            for fclass, block in data.items() if isinstance(block, dict)
            for v in block.get("values") or () if v.get("value")}


def _code_uris(code: str) -> list[str]:
    """The URIs a bare source code may stand for."""
    classes = _geonames_classes()
    fclass, _, tail = code.partition(".")
    if tail and classes.get(tail) == fclass:
        return [f"{GEONAMES_SCHEME}#{code}"]
    if code in classes:
        return [f"{GEONAMES_SCHEME}#{classes[code]}.{code}"]
    value = quote(code.replace(" ", "_"), safe="_-.")
    return ([f"https://wiki.openstreetmap.org/wiki/Tag:{key}={value}"
             for key in _OSM_TYPE_KEYS]
            + [f"{PLEIADES_SCHEME}/{quote(code)}"])


def type_filter_terms(types: list[str]) -> tuple[list[str], list[str]]:
    """``(identifiers, uris)`` a ``types`` filter should match (place#305).

    ``types.identifier`` is a bare code or ``aat:N`` today and becomes a URI at
    the breaking switch, which ``types.uri`` already is. Either spelling from a
    caller therefore has to be tried against both fields, before and after.
    A bare GeoNames code is looked up in the GeoNames vocabulary (``PPL`` is
    ``P.PPL``); any other bare word is tried as an OSM tag value under each
    type key and as a Pleiades term, so callers that send codes keep working.
    """
    identifiers: dict[str, None] = {}
    uris: dict[str, None] = {}
    for value in types:
        v = value.strip()
        identifiers[v] = None
        aat = None
        if v.startswith(AAT_SCHEME):
            aat = v[len(AAT_SCHEME):]
        elif v.startswith("aat:"):
            aat = v[4:]
        elif v.isdigit() and len(v) == 9:
            aat = v
        if aat and aat.isdigit():
            identifiers[f"aat:{aat}"] = identifiers[aat] = None
            uris[AAT_SCHEME + aat] = None
        elif v.startswith(WIKIDATA_SCHEME):
            identifiers[v[len(WIKIDATA_SCHEME):]] = None
            uris[v] = None
        elif re.fullmatch(r"Q\d+", v):
            uris[WIKIDATA_SCHEME + v] = None
        elif v.startswith(("http://", "https://")):
            uris[v] = None
        elif v:
            uris.update(dict.fromkeys(_code_uris(v)))
    return list(identifiers), list(uris)


def _aat_type_clause(ids: list[int]) -> dict:
    """Places with a type on one of ``ids`` or on a descendant of one."""
    # Match an AAT concept however the source happens to store it. The three
    # forms are all live in the index today:
    #   * types.aat_ids  — numeric; Getty TGN's 3M records (and only those)
    #   * types.identifier — "aat:300008347" (WHG's own data) or the bare
    #     number (TGN's identifier field)
    #   * types.aat_paths — materialised ancestry, for concept-OR-descendant
    #     matching. Currently EMPTY on every namespace, so on its own it
    #     matched nothing: an AAT filter silently returned zero results even
    #     for TGN, which is 100% AAT-typed. Kept so the hierarchy works the
    #     moment the paths are populated. See WHG place#184.
    return {
        "nested": {
            "path": "types",
            "query": {"bool": {
                "should": (
                    [{"terms": {"types.aat_ids": ids}}]
                    + [{"terms": {"types.identifier":
                                  [f"aat:{i}" for i in ids] + [str(i) for i in ids]}}]
                    + [{"terms": {"types.uri": [f"{AAT_SCHEME}{i}" for i in ids]}}]
                    + [{"wildcard": {"types.aat_paths": f"*{i}*"}} for i in ids]
                ),
                "minimum_should_match": 1,
            }},
        }
    }


def build_places_filter(
    place_ids: list[str] | None,
    ccodes: list[str] | None,
    bounds: dict | None,
    start_year: int | None,
    end_year: int | None,
    size: int = 50,
    undated: bool = False,
    temporal_mode: str = DEFAULT_TEMPORAL_MODE,
    exclude_namespaces: list[str] | None = None,
    namespaces: list[str] | None = None,
    fclasses: list[str] | None = None,
    types: list[str] | None = None,
    aat_types: list[int] | None = None,
    extra_source: list[str] | None = None,
    geom: str = "full",
    region=None,
    clustering_fields: bool = False,
    area_only: bool = False,
    links: bool = True,
) -> dict:
    """
    Build an ES query that fetches places by ID with optional filters.

    Args:
        exclude_namespaces: Namespaces to exclude (``must_not`` filter).
        namespaces: When set, **only** these namespaces are returned
            (positive ``filter`` clause).  Takes precedence over
            ``exclude_namespaces`` for any overlap.  A ``whg:<dataset_id>``
            entry scopes to one contributed dataset (``places_scope_filter``).
        fclasses: GeoNames feature-class letters (e.g. ``["P", "A"]``).
            Translates to a nested ``types.label`` terms filter — GeoNames
            stores the feature class in the ``label`` field of its type entry.
            Case-insensitive: the values are lowercased to match the analysed
            ``text`` field (see the clause below; place#267).
        types: AAT type identifiers (e.g. ``["aat:300008347"]``) or
            source-vocabulary identifiers.  Translates to a nested
            ``types.identifier`` terms filter; URIs match ``types.uri``
            (``type_filter_terms``).
        extra_source: Additional ``_source`` fields beyond the default set.
        geom: ``"full"`` (default) returns ``geometries.geom`` and
            ``geometries.repr_point``; ``"repr_point"`` returns only the
            centroid, keeping responses lightweight for list/suggest views.
        temporal_mode: ``"possibly"`` (default) or ``"definitely"`` — which of
            the four temporal bounds ``start_year``/``end_year`` are tested
            against. See ``_temporal_filter``.
        region: An optional resolved containment region (duck-typed; expects
            ``.bbox_geojson`` and ``.h3_terms``). When set, adds a coarse
            spatial gate — ``repr_point`` intersecting the region bbox OR
            ``h3_cover`` matching the region's cells — to pre-trim candidates
            before the precise Python-side containment refine. ``place_ids``
            may be ``None``/empty for a pure-spatial query.
        area_only: When True, keep only places with at least one areal geometry
            (place#323) — ``area_only_clause``, the ES mirror of
            ``spatial.is_areal``. A filter, so it never changes a score.
        links: Select ``links`` in ``_source`` (default True, which
            /api/reconcile relies on: every candidate carries its links).
            /api/search passes its opt-in ``include_links`` here: it never
            reads ``links`` otherwise, and a wd place carries up to 20
            Wikipedia URLs that would be fetched from ES only to be dropped.
    """
    filter_clauses: list[dict] = []
    if area_only:
        filter_clauses.append(area_only_clause())
    if place_ids:
        filter_clauses.append({"terms": {"place_id": place_ids}})
    must_not_clauses: list[dict] = []

    if namespaces:
        filter_clauses.append(places_scope_filter(namespaces))
    elif exclude_namespaces:
        must_not_clauses.append({"terms": {"namespace": exclude_namespaces}})

    if ccodes:
        filter_clauses.append({"terms": {"ccodes": ccodes}})

    # Feature-class filter — nested on types.label (GeoNames stores fclass there)
    #
    # ``types.label`` is mapped ``text``, so it is ANALYSED at index time and the
    # standard analyser lowercases: the letter ``P`` is indexed as the term ``p``.
    # ``terms`` does not analyse its input, so the documented uppercase form
    # (``["P", "A"]``) matched nothing at all — 0 hits corpus-wide, with or
    # without a spatial constraint, for as long as the parameter has existed
    # (place#267). Lowercasing here is what makes the query agree with the index.
    #
    # ⚠ Correct for GeoNames feature classes because they are single ASCII
    # letters, which the standard analyser reduces to exactly one lowercase
    # token. It is NOT a general fix for filtering ``types.label``: a ``terms``
    # clause can never match a multi-token value such as ``deserted settlement``
    # whatever its case. Those exist only under ``whg`` (contributed LPF), and
    # the durable fix is a ``keyword`` sub-field — a mapping change plus a
    # backfill over 51.2M documents, deliberately NOT done here.
    # Deprecated in favour of ``aat_types`` (place#286): the letter matches
    # GeoNames records directly and, through FCLASS_AAT, every AAT-typed source.
    if fclasses:
        letters = {
            "nested": {
                "path": "types",
                "query": {"terms": {
                    "types.label": [f.lower() for f in fclasses]}},
            }
        }
        ids = aat_ids_for(fclasses)
        # types.label stops being the letter at the breaking switch (place#305);
        # the GeoNames URI carries it either side of that.
        by_uri = [{"nested": {"path": "types", "query": {"prefix": {
            "types.uri": f"{GEONAMES_SCHEME}#{f.upper()}."}}}} for f in fclasses]
        filter_clauses.append({"bool": {
            "should": [letters] + by_uri + ([_aat_type_clause(ids)] if ids else []),
            "minimum_should_match": 1,
        }})

    # Type filter — nested on types.identifier and types.uri
    if types:
        identifiers, uris = type_filter_terms(types)
        query = {"terms": {"types.identifier": identifiers}}
        if uris:
            query = {"bool": {"should": [query, {"terms": {"types.uri": uris}}],
                              "minimum_should_match": 1}}
        filter_clauses.append({"nested": {"path": "types", "query": query}})

    # Hierarchical AAT type filter — a place matches if any type's aat_paths
    # contains the requested concept id (i.e. the concept OR any descendant, since
    # a descendant's materialised path includes its ancestors). AAT ids are
    # distinct 9-digit numbers and path segments are dot-delimited, so a substring
    # wildcard `*<id>*` matches only the exact segment — no false partial matches.
    if aat_types:
        filter_clauses.append(_aat_type_clause([int(aid) for aid in aat_types]))

    if bounds and _has_geometries(bounds):
        # DEGENERATE FALLBACK ONLY. The PRIMARY `bounds` path resolves the raw
        # GeoJSON into a containment region (spatial.region_from_geojson) and is
        # handled by the `region` branch below — an extent-aware `h3_cover`
        # recall gate plus a precise refine in spatial.apply_containment. This
        # branch is reached only when that resolution returned None (Shapely
        # unavailable or malformed/empty `bounds`), in which case the caller
        # passes the raw `bounds` here. All we can do without Shapely/H3 is a
        # `repr_point ∈ bounds` centroid test: coarse (it misses polygons whose
        # representative point lies outside `bounds`), and NOT refined by
        # apply_containment (region is None), but nothing better is available.
        # (`geometries.geom` is no longer a queryable geo_shape post-barrier;
        # `repr_point` is universally populated.)
        filter_clauses.append({
            "nested": {
                "path": "geometries",
                "query": {
                    "geo_shape": {
                        "geometries.repr_point": {
                            "shape": bounds,
                            "relation": "intersects",
                        }
                    }
                },
            }
        })

    # Containment region — coarse spatial gate. repr_point ∈ bbox(R) is cheap
    # and (since repr_point is guaranteed within the geometry) a true-positive
    # signal; the h3_cover terms clause adds recall for large polygons that
    # overlap R far from their repr_point. The precise containment decision is
    # made Python-side in ``spatial.apply_containment``.
    if region is not None:
        should: list[dict] = [
            {
                "nested": {
                    "path": "geometries",
                    "query": {
                        "geo_shape": {
                            "geometries.repr_point": {
                                "shape": region.bbox_geojson,
                                "relation": "intersects",
                            }
                        }
                    },
                }
            }
        ]
        if getattr(region, "h3_terms", None):
            should.append({
                "nested": {
                    "path": "geometries",
                    "query": {"terms": {"geometries.h3_cover": region.h3_terms}},
                }
            })
        filter_clauses.append({"bool": {"should": should, "minimum_should_match": 1}})

    if start_year is not None or end_year is not None:
        filter_clauses.append(
            _temporal_filter(start_year, end_year, temporal_mode, undated)
        )

    bool_query = {"filter": filter_clauses}
    if must_not_clauses:
        bool_query["must_not"] = must_not_clauses

    # geom_class ships alongside has_geom so the endpoint can mark a candidate as
    # a valid containment parent (is_area) by shape rather than mere retrievability.
    geom_fields = (
        ["geometries.geom", "geometries.repr_point", "geometries.has_geom",
         "geometries.geom_class"]
        if geom == "full"
        else ["geometries.repr_point", "geometries.has_geom", "geometries.geom_class"]
    )
    # Fields the Python-side containment refine needs when a region is active:
    # h3_cover (fuzzy), repr_point (fast-path / fallback), bounds, and
    # geom_ref / geometry_index (the geom-store key for the exact-mode polygon
    # fetch — geom_ref where the index records one, else "{place_id}_{idx}").
    # The full polygon is NOT in _source — exact mode reads it from the /vast
    # geom-store instead.
    if region is not None:
        for f in ("geometries.h3_cover", "geometries.repr_point",
                  "geometries.geometry_index", "geometries.geom_ref"):
            if f not in geom_fields:
                geom_fields.append(f)
    source_fields = [
        "place_id", "namespace", "title", "ccodes",
        *(["links"] if links else []),
        *geom_fields,
    ]
    if extra_source:
        source_fields.extend(extra_source)

    # Per-hit clustering fuel (opt-in): AAT types + H3 cells + timespans, needed
    # by ``clustering_payload.assemble_clustering_fields``. Deduped against the
    # fields already selected above (``types`` may arrive via ``extra_source``;
    # ``geometries.h3_cover`` may arrive via the region gate).
    if clustering_fields:
        from .clustering_payload import CLUSTERING_SOURCE_FIELDS
        for f in CLUSTERING_SOURCE_FIELDS:
            if f not in source_fields:
                source_fields.append(f)

    return {
        "size": size,
        "query": {"bool": bool_query},
        "_source": source_fields,
    }


# ---------------------------------------------------------------------------
# Step 3 helpers — Toponym enrichment
# ---------------------------------------------------------------------------

def build_toponym_lookup(place_ids: list[str], size: int = 2000,
                         with_embeddings: bool = False) -> dict:
    """
    Build an ES query to fetch all toponyms attested by the given place_ids.

    Args:
        with_embeddings: also fetch each toponym's precomputed int8 128-d
            Symphonym ``embedding`` (for the Atlas ``include_embeddings`` path —
            the browser's ``s.n`` name-cosine signal). Off by default to keep the
            enrichment response lightweight.
    """
    source = ["name", "lang", "attestations"]
    if with_embeddings:
        source.append("embedding")
    return {
        "size": size,
        "query": {
            "terms": {"attestations": place_ids},
        },
        "_source": source,
    }


#: Elasticsearch's ``index.max_result_window``: a search asking for more rows is
#: refused outright with 400.
ES_MAX_RESULT_WINDOW = 10_000
#: Rows allowed per place when sizing a toponym lookup, and so the number of
#: places one request can name without passing the window.
TOPONYMS_PER_PLACE = 30
TOPONYM_BATCH = ES_MAX_RESULT_WINDOW // TOPONYMS_PER_PLACE


async def fetch_toponyms(client, place_ids: list[str], *, auth=None, headers=None,
                         size: Optional[int] = None, with_embeddings: bool = False) -> dict:
    """Every toponym attested by ``place_ids``, as an ES search response
    (``took`` and ``hits.hits``).

    One request when ``size`` (default 30 per place, at least 500) fits ES's
    result window. Beyond that the places are asked for in batches: the single
    request was refused with 400, which callers treat as non-fatal, so every
    result came back with no names and no name embeddings (place#374). A
    toponym shared by places in two batches is returned once.

    Raises on any failed request.
    """
    wanted = size if size is not None else max(len(place_ids) * TOPONYMS_PER_PLACE, 500)
    if wanted <= ES_MAX_RESULT_WINDOW:
        bodies = [build_toponym_lookup(place_ids, size=wanted, with_embeddings=with_embeddings)]
    else:
        bodies = [build_toponym_lookup(place_ids[i:i + TOPONYM_BATCH], size=ES_MAX_RESULT_WINDOW,
                                       with_embeddings=with_embeddings)
                  for i in range(0, len(place_ids), TOPONYM_BATCH)]

    async def one(body):
        resp = await client.post(f"{ES_BACKEND}/{TOPONYMS_INDEX}/_search",
                                 json=body, auth=auth, headers=headers)
        resp.raise_for_status()
        return resp.json()

    answers = await asyncio.gather(*(one(b) for b in bodies))
    if len(answers) == 1:
        return answers[0]
    hits, seen = [], set()
    for answer in answers:
        for hit in answer.get("hits", {}).get("hits", []):
            key = hit.get("_id")
            if key is None or key not in seen:
                seen.add(key)
                hits.append(hit)
    return {"took": max((a.get("took") or 0) for a in answers), "hits": {"hits": hits}}


# ---------------------------------------------------------------------------
# Suggest helper — lightweight toponym-only query
# ---------------------------------------------------------------------------

def build_suggest_query(prefix: str, size: int = 10) -> dict:
    """
    Build a lightweight ES query for typeahead suggestions.

    Queries the ``name.prefix`` (edge_ngram) field with a boost on
    ``name.raw`` for exact matches.  Returns only the ``name`` field
    to minimise payload.
    """
    return {
        "size": size,
        "query": {
            "bool": {
                "should": [
                    {"match": {"name.prefix": {"query": prefix}}},
                    {"term": {"name.raw": {"value": prefix.lower(), "boost": 5}}},
                ],
                # A name no place attests is one whose records were withdrawn
                # (retraction strips the attestation and leaves the document).
                # Offering it would publish what was withdrawn.
                "minimum_should_match": 1,
                "filter": [{"exists": {"field": "attestations"}}],
            }
        },
        "_source": ["name"],
    }

