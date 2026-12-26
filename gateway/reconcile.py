# gateway/reconcile.py
"""
Reconciliation search endpoint for the WHG API gateway.

Accepts a normalised reconciliation query and orchestrates a **three-step**
search across the ``places`` and ``toponyms`` ES indexes:

  1. **Discovery** — Search the ``toponyms`` index for candidate place_ids.

     - ``fuzzy`` / ``phonetic`` modes run **three tiers**, gathered in one
       round trip and combined on an ADDITIVE scale, so a place found
       several ways outranks one found a single way:

         * phonetic — one Symphonym KNN pass per name form, each
           normalised by its own top score (place#197) and scaled by that
           pass's absolute match quality (place#199); contributes ≤ 1.0;
         * near-miss lexical — one text pass over all forms, scored on how
           much the retrieved name really resembles a queried one
           (place#199); contributes ≤ 0.75;
         * exact lexical — one ``terms`` lookup on ``name.raw``; contributes
           2.0 (× the form's weight).

       The tiers are deliberately ordered so an exactly-spelled candidate
       outranks every inexact one, and an inexact form that genuinely
       resembles an indexed name outranks phonetic noise. Because every
       tier is absolute, the raw score also yields a per-hit
       ``confidence`` that means the same thing across queries.
     - ``exact`` / ``starts`` / ``in`` modes use **BM25 text search only**
       — these are structural queries where phonetic proximity doesn't
       apply.

     Each toponym document carries an ``attestations`` list of place_ids,
     so we accumulate a scored set of unique candidate place_ids (best
     toponym-match score per place).

  2. **Filtering** — Fetch candidate places from the ``places`` index via
     a ``terms`` filter on ``place_id`` (inverted-index lookup, very
     fast even for thousands of IDs), with optional spatial / temporal /
     country-code / namespace filters.

  3. **Enrichment** — Query the ``toponyms`` index again with a ``terms``
     filter on ``attestations`` for the surviving place_ids.  This
     retrieves the **full name inventory** (label + lang) for each place,
     regardless of which toponym triggered the original match.

Returns a flat list of candidate hits suitable for the WHG Django app
to merge with legacy results.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import itertools
import json
import logging
import os
import re
import time
from typing import Literal, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from processing.type_schemes import AAT_SCHEME
from . import spatial
from .result_cache import RESULT_CACHE_SIZE, RESULT_CACHE_TTL, TTLCache
from .titles import display_title
from .hard_link_expansion import HardLinkEdge, expand_hard_links
from .clustering_payload import (
    assemble_clustering_fields,
    load_clustering_params,
    load_toponym_stoplist,
)
from .config import (
    ES_BACKEND,
    PLACES_INDEX,
    TOPONYMS_INDEX,
)
from .es_helpers import (
    es_auth as _es_auth,
    ES_HEADERS,
    build_toponym_query as _build_toponym_query,
    build_phonetic_knn as _build_phonetic_knn,
    collect_place_ids as _collect_place_ids,
    build_lexical_exact_query as _build_lexical_exact_query,
    apply_lexical_boost as _apply_lexical_boost,
    build_lexical_fuzzy_query as _build_lexical_fuzzy_query,
    apply_lexical_near_miss as _apply_lexical_near_miss,
    derive_name_forms as _derive_name_forms,
    derived_form_weight as _derived_form_weight,
    VARIANT_SCORE_WEIGHT,
    knn_pass_quality as _knn_pass_quality,
    absolute_confidence as _absolute_confidence,
    KNN_SIMILARITY_FLOOR,
    LEXICAL_EXACT_BOOST,
    rank_candidate_ids as _rank_candidate_ids,
    build_places_filter as _build_places_filter,
    fetch_toponyms as _fetch_toponyms,
    collect_namespaces as _collect_namespaces,
)

logger = logging.getLogger("gateway.reconcile")

# ---------------------------------------------------------------------------
# Per-stage timing (opt-in, off by default)
# ---------------------------------------------------------------------------
# Set GATEWAY_STAGE_TIMING_SAMPLE=N to log one JSON line for every Nth
# /api/reconcile request (1 = every request, 0/unset = off). Each line says
# where that request's wall time went — in this process (embedding, scoring,
# formatting) versus waiting on Elasticsearch — and carries Elasticsearch's own
# server-side ``took`` for each search, so queueing and ES work can be told
# apart. GATEWAY_STAGE_TIMING_UNTIL=YYYY-MM-DD makes it switch itself off at that
# date (UTC). It changes no behaviour and no response. Lines go to stderr, which the
# gateway control script appends to gateway.log. Read them with:
#     grep reconcile_timing /vast/ishi/elastic/logs/gateway.log
# The log is only rotated on restart, so use a sample rate (e.g. 10) for long runs.
try:
    _STAGE_SAMPLE = int(os.getenv("GATEWAY_STAGE_TIMING_SAMPLE", "0") or 0)
except ValueError:
    _STAGE_SAMPLE = 0
_stage_counter = itertools.count(1)


def _parse_until(value: str | None) -> float | None:
    """GATEWAY_STAGE_TIMING_UNTIL as an epoch time (ISO date or datetime, UTC when no
    zone is given); sampling stops at that instant. None = no expiry. An unparseable
    value returns 0.0 (already expired): a typo must never mean "log forever"."""
    if not value or not value.strip():
        return None
    try:
        from datetime import datetime, timezone
        dt = datetime.fromisoformat(value.strip())
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return 0.0


# Lets a per-host setting say "diagnostics until <date>" and then switch itself off,
# so a temporary measure in .env.local cannot become permanent by being forgotten.
_STAGE_UNTIL = _parse_until(os.getenv("GATEWAY_STAGE_TIMING_UNTIL"))


def _stage_timing_active() -> bool:
    return _STAGE_SAMPLE > 0 and (_STAGE_UNTIL is None or time.time() < _STAGE_UNTIL)

timing_logger = logging.getLogger("gateway.reconcile.timing")
if not timing_logger.handlers:
    _h = logging.StreamHandler()
    _h.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    timing_logger.addHandler(_h)
    timing_logger.setLevel(logging.INFO)
    timing_logger.propagate = False


class _NullStages:
    """No-op stand-in used when timing is off, so call sites need no guard.

    One per REQUEST (not a shared singleton): it still carries the ``degraded``
    flag the result cache depends on, and that must never leak between requests.
    """
    __slots__ = ("is_degraded",)

    def __init__(self) -> None:
        self.is_degraded = False

    def degraded(self) -> None:
        self.is_degraded = True

    def mark(self, name: str) -> None: ...
    def n(self, key: str, value) -> None: ...
    def add(self, key: str, value) -> None: ...
    def took(self, stage: str, es_json) -> None: ...
    def emit(self, error: str | None = None) -> None: ...



class _Stages:
    """Wall-clock split of one reconcile request.

    ``mark(name)`` attributes the time since the previous mark to ``name``
    (repeat marks accumulate). Whatever is not marked shows up as
    ``unmarked_ms`` — notably the response serialisation FastAPI does after the
    handler returns is NOT included in ``total_ms``.
    """
    __slots__ = ("t0", "last", "ms", "counts", "took_ms", "req", "is_degraded")

    def __init__(self, req) -> None:
        self.t0 = self.last = time.perf_counter()
        self.ms: dict[str, float] = {}
        self.counts: dict[str, int] = {}
        self.took_ms: dict[str, int] = {}
        self.req = req
        self.is_degraded = False

    def degraded(self) -> None:
        """The answer was produced on a fallback path: do not cache it."""
        self.is_degraded = True

    def mark(self, name: str) -> None:
        now = time.perf_counter()
        self.ms[name] = self.ms.get(name, 0.0) + (now - self.last) * 1000.0
        self.last = now

    def n(self, key: str, value) -> None:
        self.counts[key] = int(value)

    def add(self, key: str, value) -> None:
        self.counts[key] = self.counts.get(key, 0) + int(value)

    def took(self, stage: str, es_json) -> None:
        """Record Elasticsearch's server-side ``took`` (ms). Parallel searches in
        one stage keep the MAX, since that is what the stage waited on."""
        try:
            t = int(es_json.get("took"))
        except (AttributeError, TypeError, ValueError):
            return
        self.took_ms[stage] = max(self.took_ms.get(stage, 0), t)

    def emit(self, error: str | None = None) -> None:
        try:
            total = (time.perf_counter() - self.t0) * 1000.0
            r = self.req
            rec = {
                "total_ms": round(total),
                "stages_ms": {k: round(v) for k, v in self.ms.items()},
                "unmarked_ms": round(total - sum(self.ms.values())),
                "es_took_ms": self.took_ms,
                "n": self.counts,
                "mode": getattr(r, "mode", None),
                "size": getattr(r, "size", None),
                "qlen": len((getattr(r, "query", None) or "")),
                "variants": len(getattr(r, "variants", None) or []),
                "client_vector": bool(getattr(r, "query_vector", None)),
                "scoped": bool(getattr(r, "ccodes", None) or getattr(r, "contained_in", None)
                               or getattr(r, "bounds", None) or getattr(r, "radius", None)),
            }
            if error:
                rec["error"] = error
            timing_logger.info("reconcile_timing %s", json.dumps(rec, separators=(",", ":")))
        except Exception:  # instrumentation must never break a request
            logger.debug("reconcile_timing emit failed", exc_info=True)

router = APIRouter(prefix="/api", tags=["Reconciliation"])

# Max name variants honoured per request — bounds discovery fan-out (one extra
# KNN round trip per variant in phonetic modes; one extra should-clause in text
# modes). Anything beyond this is dropped and reported in the response.
MAX_VARIANTS = 10


#: Discovered places the filters are tested against before the pool is cut.
FILTER_WINDOW = 5000

def _aat_types(types) -> list[int] | None:
    """The AAT concept ids in a `types` list, as integers.

    `types` accepts AAT identifiers OR a source's own vocabulary, but AAT ids were
    being matched literally against `types.identifier` — and almost nothing stores
    them in the form clients send. Getty TGN, which is 100% AAT-typed, stores the
    bare number (`300000774`) plus a numeric `types.aat_ids`, so a filter for
    `aat:300008347` matched none of its 3M records; WHG's own data happens to store
    the `aat:`-prefixed string and so was the only thing an AAT filter could find.

    Routing AAT ids to the `aat_types` filter instead matches `types.aat_paths`,
    which also gives concept-OR-descendant semantics for free — selecting
    "inhabited places" now finds cities and villages, as the Workbench's type
    picker has always implied it would. See WHG place#184.
    """
    if not types:
        return None
    out = []
    for t in types:
        raw = str(t).strip()
        if raw.lower().startswith("aat:"):
            raw = raw[4:]
        elif raw.startswith(AAT_SCHEME):
            raw = raw[len(AAT_SCHEME):]
        if raw.isdigit():
            out.append(int(raw))
    return out or None


def _native_types(types) -> list[str] | None:
    """The non-AAT entries of a `types` list — a source's own vocabulary
    (GeoNames feature codes, Wikidata QIDs), matched literally as before."""
    if not types:
        return None
    out = [str(t) for t in types
           if not str(t).strip().lower().startswith("aat:")
           and not str(t).strip().startswith(AAT_SCHEME)
           and not str(t).strip().isdigit()]
    return out or None
# ``VARIANT_SCORE_WEIGHT`` now lives in es_helpers (re-exported above) so
# /api/search applies the identical discount to its own derived forms. It is a
# hard floor, not a preference — see the constant's own note.



# ---------------------------------------------------------------------------
# Request / Response models
# ---------------------------------------------------------------------------

class ReconcileRequest(BaseModel):
    """Query shape sent by the WHG Django app."""

    query: Optional[str] = Field(None, description="Query toponym string")
    variants: Optional[list[str]] = Field(
        None,
        description="Alternative name forms to ALSO try during discovery (the "
                    "Map-your-Data `alt_names` column). Candidates matching the "
                    "primary query OR any variant are unioned, each place keeping "
                    "its best match; variant matches are scored slightly below an "
                    f"equally good primary match. At most {MAX_VARIANTS} are honoured.",
    )
    variant_vectors: Optional[list[list[int]]] = Field(
        None,
        description="Optional client-computed int8 (128-d) Symphonym embeddings "
                    "for `variants`, positionally aligned. Any variant without a "
                    "vector is embedded server-side (fuzzy/phonetic modes only).",
    )
    mode: str = Field("fuzzy", description="Search mode: exact | starts | in | fuzzy | phonetic")
    ccodes: Optional[list[str]] = Field(None, description="ISO-3166 country code filter")
    fclasses: Optional[list[str]] = Field(
        None,
        description="Deprecated: use aat_types. GeoNames feature-class "
                    "letters (e.g. ['P', 'A']); each also matches the "
                    "corresponding AAT branches in every source.",
    )
    types: Optional[list[str]] = Field(
        None,
        description="AAT or source-vocabulary type identifiers "
                    "(e.g. ['aat:300008347']). Filters on nested types.identifier.",
    )
    bounds: Optional[dict] = Field(None, description="GeoJSON geometry for spatial filter (intersects)")
    lat: Optional[float] = Field(None, description="Latitude for a radial filter; use with lng + radius")
    lng: Optional[float] = Field(None, description="Longitude for a radial filter; use with lat + radius")
    radius: Optional[float] = Field(
        None,
        description="Radius in km for a radial filter. Resolved as an H3 disc — no "
                    "polygon is built — at a resolution chosen from the radius. "
                    "With no `query`, results are ordered nearest first.",
    )
    contained_in: Optional[list[str]] = Field(
        None,
        description="Place_ids whose geometries define a containment region. "
                    "Candidates are filtered to places spatially contained-in / "
                    "intersecting the union of those geometries.",
    )
    containment: str = Field(
        "fuzzy",
        description="Containment test for contained_in/bounds: 'fuzzy' (H3 "
                    "cell-based, fast, tolerant) | 'exact' (Shapely geometry).",
    )
    relation: str = Field(
        "intersects",
        description="Spatial relation: 'intersects' (any overlap, default) | "
                    "'within' (candidate geometry fully inside the region).",
    )
    start_year: Optional[int] = Field(None, description="Temporal filter: start year")
    end_year: Optional[int] = Field(None, description="Temporal filter: end year")
    temporal_mode: Literal["possibly", "definitely"] = Field(
        "possibly",
        description="How start_year/end_year are matched: 'possibly' (default) "
                    "or 'definitely' — see /api/search.",
    )
    undated: bool = Field(
        False,
        description="With start_year/end_year: also keep places that carry no "
                    "temporal information at all, rather than dropping them. Same "
                    "meaning as on /api/search. Ignored without a year window.",
    )
    size: int = Field(50, ge=1, le=500, description="Max results to return")
    offset: int = Field(0, ge=0, le=2000, description="Skip this many ranked results (pagination; FamilySearch `start`). The candidate pool is bounded, so deep offsets run out.")
    exclude_namespaces: list[str] = Field(
        default=["gb"],
        description="Namespace prefixes to exclude from results (e.g. ['gb'] "
                    "to suppress noisy Ordnance Survey records). "
                    "Pass [] to include all namespaces.",
    )
    namespaces: Optional[list[str]] = Field(
        None,
        description="When set, only return results from these namespaces "
                    "(e.g. ['gn', 'tgn']). Overrides exclude_namespaces.",
    )
    query_vector: Optional[list[int]] = Field(
        None,
        description="Client-computed int8 (128-d) Symphonym embedding for the query. "
                    "When supplied with mode='phonetic'/'fuzzy', the gateway uses it "
                    "directly for KNN and skips the server-side embed (offloads that "
                    "cost; also lets the client language-condition the embedding). "
                    "⚠ IGNORED unless `query_vector_model` names the model the "
                    "server has loaded — see that field.",
    )
    query_vector_model: Optional[str] = Field(
        None,
        description="Which Symphonym generation produced `query_vector` (e.g. 'v8'). "
                    "REQUIRED for the vector to be used. A vector from a different "
                    "generation is not approximately right, it is meaningless — "
                    "cosine between a v7 query vector and v8 document vectors ranks "
                    "arbitrarily and raises nothing — so an unstated or mismatched "
                    "value makes the gateway embed server-side instead. Clients are "
                    "not upgraded in lockstep with the server, so the default is "
                    "distrust.",
    )
    lang: Optional[str] = Field(
        None,
        description="ISO 639-1 language of the query (case-insensitive), used to "
                    "language-condition the SERVER-SIDE Symphonym embedding (primary "
                    "query, variants and derived forms that have no client vector). "
                    "A valid current-model `query_vector` still wins for its own pass. "
                    "Anything not matching ^[a-z]{2,3}$ once lowercased falls back to "
                    "'und' — never an error (place#324).",
    )
    area_only: bool = Field(
        default=False,
        description="When True, return only candidates with at least one areal "
                    "(polygon) geometry — the same test as `is_area` and containment "
                    "(`spatial.is_areal`). Point-only and line-only places are "
                    "excluded. A filter, not a re-rank: scores and `match` of the "
                    "remaining candidates are unchanged. Lets a caller looking for a "
                    "container ask only for things that can be one (place#323).",
    )
    include_hard_links: bool = Field(
        default=False,
        description="When True, ship the co-reference hard-link edges "
                    "(sameAs/exactMatch/closeMatch/distinct) touching the result "
                    "set — the union of the batch overlay + live-delta, deduped. "
                    "Fuel for the browser-side scorer/clustering; additive "
                    "(empty when no overlay is present). Off by default.",
    )
    include_clustering_fields: bool = Field(
        default=False,
        description="When True, add per-hit clustering fuel — h3, h3_cover, "
                    "temporal_range, aat_ids, aat_paths, query_match{name,score} — "
                    "consumed by the browser-side scorer (s.sp/s.t/s.ty signals). "
                    "Additive; off by default (responses are byte-identical when "
                    "unset). Orthogonal to include_hard_links.",
    )
    include_embeddings: bool = Field(
        default=False,
        description="When True, attach each candidate name's precomputed int8 "
                    "128-d Symphonym embedding (phon_emb) — the Atlas path for the "
                    "browser's s.n name-cosine signal (no client model). The "
                    "Workbench leaves this False and self-embeds in a worker. "
                    "Heavier payload; off by default.",
    )


class CandidateName(BaseModel):
    label: str
    lang: Optional[str] = None
    phon_emb: Optional[list[int]] = None  # int8 128-d Symphonym embedding (include_embeddings)


class CandidateGeometry(BaseModel):
    repr_point: Optional[list[float]] = Field(
        None, description="Representative point [lon, lat] (always present for a located place).")
    is_area: bool = Field(
        False, description="True iff this candidate is AREAL (a polygon) — i.e. it can serve as a "
                           "`contained_in` containment region / a valid hierarchical parent. Keyed on "
                           "`geom_class == 'area'`. Point and LineString candidates return False.")
    has_geom: bool = Field(
        False, description="True iff the full geometry is retrievable from the store (RETRIEVABILITY, not "
                           "shape). A LineString is `has_geom=true` but `is_area=false`. Use `is_area` to "
                           "pick containment parents; `has_geom` only tells you a stored geometry exists.")


class CandidateHit(BaseModel):
    place_id: str = Field(description="Namespaced ID, e.g. gn:745044")
    title: str
    # place#290: when the STORED title is a bare Wikidata QID ("Q12345", ~2.72M
    # wd places), `title` carries the preferred toponym instead (en, else the
    # first name) and the QID moves here. Null whenever `title` is as stored.
    qid_title: Optional[str] = None
    names: list[CandidateName] = []
    ccodes: list[str] = []
    score: float = 0
    # ABSOLUTE match confidence, 0–100 — how well this candidate matched the
    # query, on a scale that means the same thing for every query (place#199 C).
    # `score` above is normalised by the POOL's best, so the top hit is always
    # ~100 even when nothing matched, and a client cannot threshold on it: that
    # is how wrong candidates auto-confirmed at Map-your-Data's 90 default
    # (place#198). Null outside fuzzy/phonetic discovery, whose additive tiers
    # (exact / near-miss resemblance / phonetic cosine) are what make it absolute.
    confidence: Optional[float] = None
    namespace: str = ""
    geometries: list[CandidateGeometry] = []
    links: list[dict] = []  # authority / Wikipedia links from the place _source (e.g. Wikidata sitelinks)
    # Per-hit clustering fuel — only populated when include_clustering_fields=True
    h3: Optional[str] = None
    h3_cover: list[str] = []
    # Either element may be null — see the twin in search.py (place#169).
    temporal_range: Optional[list[Optional[int]]] = None
    temporal_core: Optional[list[Optional[int]]] = None
    aat_ids: list[int] = []
    aat_paths: list[str] = []
    # Source-vocabulary types as stored: {identifier, label, sourceLabel}.
    # MUST be declared here or pydantic drops it silently on serialisation
    # however faithfully the query fetched it (place#273). `aat_ids`/`aat_paths`
    # above are the AAT projection and are 0% outside `tgn`, so they cannot
    # stand in for this: the discriminating value (`wd Q3947` house,
    # `gn S.CSTL`, `osm natural=water`) lives here and is on nearly every record.
    types: list[dict] = []
    query_match: Optional[dict] = None


#: How the requested geographic scope was applied. Defined in ``spatial`` and
#: shared verbatim with ``/api/search`` — the two endpoints answered the same
#: question differently until 2026-08-31 (HANDOVER-2026-08-31 §2b), so the model
#: and its builder now have one home. Re-exported here because it is part of
#: this module's published response shape.
ScopeInfo = spatial.ScopeInfo


class ReconcileResponse(BaseModel):
    hits: list[CandidateHit] = []  # flat ranked candidates (clustering is client-side)
    # Source-attribution echo (place#157). Reconciliation blends candidates from
    # many differently-licensed authorities into one response, so the consumer
    # needs the source set to state per-source terms. `namespaces` = distinct
    # authorities present in `hits` (each candidate also carries its own
    # `namespace`); `namespaces_searched` = the explicit positive scope asked
    # for, the only way to see a namespace that was queried but matched nothing.
    namespaces: list[str] = []
    namespaces_searched: list[str] = []
    # The namespace exclusion actually applied (place#294) — the default
    # `exclude_namespaces=["gb"]` hides OS Open Names unless asked for, and a
    # consumer cannot otherwise tell a user that a source was left out. Empty
    # when an explicit `namespaces` scope overrode it or none was requested.
    namespaces_excluded: list[str] = []
    scope: Optional[ScopeInfo] = None  # geographic-scope diagnostics (when scope requested)
    variants_used: list[str] = []  # name variants actually queried in discovery (post-cap)
    # Name forms the GATEWAY derived from `query` and queried alongside it —
    # bracketed qualifiers are stripped both ways (place#199). Reported
    # separately from `variants_used` so a caller can see what was tried on its
    # behalf without that being confused with what it asked for. Empty unless
    # the query contained brackets.
    derived_forms: list[str] = []
    edges: list[HardLinkEdge] = []  # hard-link co-reference edges (when include_hard_links=True)
    # Offline calibration fuel — populated when include_clustering_fields=True
    clustering_params: Optional[dict] = None
    toponym_stoplist: list[str] = []
    max_score: float = 0
    total: int = 0
    # Only for `mode: "familysearch"`: how the FamilySearch q string was parsed and mapped, what was
    # resolved, and every parameter that could not be honoured (nothing is dropped silently).
    familysearch: Optional[dict] = None


# ---------------------------------------------------------------------------
# Internal helpers (reconcile-specific)
# ---------------------------------------------------------------------------


_LANG_RE = re.compile(r"^[a-z]{2,3}$")


def _normalise_lang(lang) -> str:
    """Request ``lang`` → what ``symphonym.embed`` gets: a lowercased 2-3 letter
    code, else ``"und"``. Never raises (place#324)."""
    if isinstance(lang, str):
        lang = lang.strip().lower()
        if _LANG_RE.match(lang):
            return lang
    return "und"


def _normalise_variants(
    req: "ReconcileRequest",
) -> tuple[list[str], list[Optional[list[int]]]]:
    """Clean the requested name variants: strip blanks, drop forms that repeat
    the primary query or an earlier variant (case-insensitively), cap the count,
    and carry each surviving variant's client-supplied embedding (if any).

    Returns ``(variants, vectors)`` — positionally aligned, ``vectors[i]`` None
    when that form must be embedded server-side.
    """
    variants: list[str] = []
    vectors: list[Optional[list[int]]] = []
    if not req.variants:
        return variants, vectors
    seen = {(req.query or "").strip().lower()}
    for i, raw in enumerate(req.variants):
        if not isinstance(raw, str):
            continue
        form = raw.strip()
        if not form or form.lower() in seen:
            continue
        seen.add(form.lower())
        variants.append(form)
        vectors.append(
            req.variant_vectors[i]
            if req.variant_vectors and i < len(req.variant_vectors)
            else None
        )
        if len(variants) >= MAX_VARIANTS:
            break
    return variants, vectors


def _is_radial(req: "ReconcileRequest") -> bool:
    return req.lat is not None and req.lng is not None and bool(req.radius)


def _nearest_first(lat: float, lng: float) -> dict:
    """ES sort clause: distance from the centre to a place's nearest ``repr_point``."""
    return {"_geo_distance": {
        "geometries.repr_point": {"lat": lat, "lon": lng},
        "order": "asc",
        "mode": "min",
        "nested": {"path": "geometries"},
    }}


def _secondary_regions(req: "ReconcileRequest"):
    """Scopes requested alongside the primary one (place#400).

    The primary scope is, in order of precedence, ``contained_in``, then the
    radial disc, then ``bounds`` (unchanged). Every other requested scope is
    returned here to be intersected with it. Returns
    ``(regions, names, unbuilt_names)``; a scope that could not be built is
    named in ``unbuilt_names`` so the caller can fail closed.
    """
    wanted: list[str] = []
    if req.contained_in:
        if _is_radial(req):
            wanted.append("radius")
        if req.bounds:
            wanted.append("bounds")
    elif _is_radial(req) and req.bounds and (req.query or "").strip():
        # Only for a NAMED query. A name-less circle can arrive from WHG's
        # Django app with the circle repeated as `bounds` (whg3
        # api/crc_client.py, from when a bare circle was rejected), so intersecting it would clip the disc
        # with its own polygon and report a scope the caller never sent.
        wanted.append("bounds")

    regions, names, unbuilt = [], [], []
    for name in wanted:
        if name == "radius":
            r = spatial.region_from_circle(req.lat, req.lng, req.radius)
        else:
            r = spatial.region_from_geojson(req.bounds)
        if r is None:
            unbuilt.append(name)
        else:
            regions.append(r)
            names.append(name)
    return regions, names, unbuilt


def _build_scope_info(req: "ReconcileRequest", region) -> Optional["ScopeInfo"]:
    """Describe how the requested geographic scope was applied.

    A thin adapter over ``spatial.build_scope_info`` — the reconcile request is
    the only one of the two that can ask for a radial scope. Returns ``None``
    when no scope was requested; otherwise the caller MUST honour
    ``applied=False`` by refusing to answer with unscoped results.
    """
    radial = req.lat is not None and req.lng is not None and bool(req.radius)
    return spatial.build_scope_info(
        region=region,
        contained_in=req.contained_in,
        bounds=req.bounds,
        radial=radial,
    )


def _format_candidate(
    src: dict,
    score: float,
    toponyms: list[dict] | None = None,
    clustering: dict | None = None,
    query_match: dict | None = None,
    confidence: float | None = None,
) -> CandidateHit:
    """Convert an ES places hit _source into a CandidateHit.

    Args:
        src: ``_source`` dict from the places index hit.
        score: Normalised toponym-match score (0–100).
        toponyms: Optional list of ``{"label": ..., "lang": ...}`` dicts
            from Step 3 (toponym enrichment).  When provided these are
            used instead of the nested ``toponyms`` in the places index.
        clustering: Optional per-hit clustering fuel from
            ``assemble_clustering_fields`` (h3/h3_cover/temporal_range/
            aat_ids/aat_paths). Attached only when clustering fuel is requested.
        query_match: Optional ``{"name": ..., "score": ...}`` — the toponym that
            produced this hit in discovery.
        confidence: Optional absolute 0–100 match confidence (fuzzy/phonetic
            discovery only) — see ``CandidateHit.confidence``.
    """
    # Extract names — prefer step-3 enrichment, fall back to nested data
    names: list[CandidateName] = []
    seen_labels: set[str] = set()
    toponym_data = toponyms if toponyms is not None else (src.get("toponyms") or [])
    for t in toponym_data:
        label = t.get("label", "")
        if label and label not in seen_labels:
            names.append(CandidateName(label=label, lang=t.get("lang"),
                                       phon_emb=t.get("phon_emb")))
            seen_labels.add(label)

    # Extract representative points + the areal flag from nested geometries.
    # is_area (geom_class == "area") tells a client which candidates are valid
    # containment parents — a polygon, not a point/line — which repr_point alone
    # can't, and which has_geom (retrievability) gets wrong for LineStrings.
    geometries = []
    for g in (src.get("geometries") or []):
        rp = g.get("repr_point")
        has_geom = bool(g.get("has_geom"))
        is_area = spatial.is_areal(g)
        point = None
        if isinstance(rp, dict):
            point = [rp.get("lon", 0), rp.get("lat", 0)]
        elif isinstance(rp, list) and len(rp) == 2:
            point = rp
        if point or has_geom:
            geometries.append(CandidateGeometry(repr_point=point, is_area=is_area,
                                                has_geom=has_geom))

    title, qid_title = display_title(src.get("title", "") or "", names)
    return CandidateHit(
        place_id=src.get("place_id", ""),
        title=title,
        qid_title=qid_title,
        names=names,
        ccodes=src.get("ccodes") or [],
        score=score,
        confidence=confidence,
        namespace=src.get("namespace", ""),
        geometries=geometries,
        links=src.get("links") or [],
        types=[t for t in (src.get("types") or []) if isinstance(t, dict)],
        query_match=query_match,
        **(clustering or {}),
    )


# ---------------------------------------------------------------------------
# Endpoint
# ---------------------------------------------------------------------------

#: The lexical modes added for FamilySearch compatibility. Discovery ranks their matches identically
#: (an exact-name match has one score), so a name shared by thousands of places fills the usual
#: 200-candidate window with an ARBITRARY 200 and any filter applied afterwards then finds nothing
#: ("Paris" + feature class P returned zero hits). When a filter is present the window is widened.
_WIDE_MODES = ("exactci", "wildcard", "lexfuzzy")
_WIDE_WINDOW = 2000


def _is_wide(req: "ReconcileRequest") -> bool:
    filtered = bool(req.ccodes or req.fclasses or req.types or req.contained_in or req.bounds
                    or req.start_year is not None or req.end_year is not None
                    or (req.lat is not None and req.lng is not None and req.radius))
    return req.mode in _WIDE_MODES and filtered


def _top_hits_by_score(raw_hits: list[dict], place_scores: dict[str, float], size: int) -> list[dict]:
    """The ``size`` hits Step 4 will keep, in the order it will keep them.

    Step 4 builds a candidate per hit with ``score = raw / max * 100`` (0 when max
    is not positive), sorts descending (``list.sort`` is stable, ``reverse=True``
    preserves the order of equal elements) and slices to ``size``. This applies the
    SAME key, sort and slice to the raw hits, so the survivors — and their order —
    are exactly the ones that sort-and-slice would have kept. It exists so the
    expensive enrichment fetch can be limited to hits that can reach the response.
    """
    top = max(place_scores.values()) if place_scores else 1.0

    def key(hit: dict) -> float:
        raw = place_scores.get(hit.get("_source", {}).get("place_id", ""), 0.0)
        return (raw / top * 100) if top > 0 else 0

    return sorted(raw_hits, key=key, reverse=True)[:size]


async def _reconcile_search(req: ReconcileRequest, st):
    """
    Reconciliation-style search across the CRC places + toponyms indexes.

    Three-step strategy:

      **Step 1 — Discovery.**  For ``fuzzy``/``phonetic`` modes, three
      tiers over the ``toponyms`` index in one round trip — Symphonym KNN,
      a near-miss lexical pass and an exact ``name.raw`` lookup — summed
      onto one absolute scale.  For ``exact``/``starts``/``in`` modes, BM25
      text search instead.  Each hit carries ``attestations`` — the place_ids
      of every place that uses that name form.  We accumulate a scored
      set of candidate place_ids, keeping the best score per place.
      Any ``variants`` (alternative name forms, e.g. a Map-your-Data
      ``alt_names`` column) are tried **alongside** ``query`` and unioned
      into the same candidate set, at a slight score discount.

      **Step 2 — Filtering.**  Fetch the candidate places from the
      ``places`` index using a ``terms`` filter on ``place_id``.  Optional
      spatial / temporal / country-code / namespace filters are applied.

      **Step 3 — Enrichment.**  Query the ``toponyms`` index again with a
      ``terms`` filter on ``attestations`` for the surviving place_ids.
      This retrieves the **full name inventory** for each place.

    The candidates are ranked by the toponym-match score carried forward
    from step 1.

    **Response.**  A ``ReconcileResponse`` with a flat ``hits`` list of
    ``CandidateHit`` objects (clustering, if wanted, is done client-side from
    the shipped ``edges[]`` + fuel).  Each hit carries ``geometries[]``, where
    every entry has a ``repr_point``, an ``is_area`` flag and a ``has_geom``
    flag. **``is_area=True``** marks a candidate backed by an areal (**polygon**)
    geometry — one usable as a ``contained_in`` region / a valid hierarchical
    parent; point and LineString candidates report ``is_area=False``. ``has_geom``
    is a separate *retrievability* signal (a stored geometry exists) and is
    ``True`` for LineStrings too — use ``is_area``, not ``has_geom``, to pick
    containment parents.

    **Geographic scope is never silently dropped** (place#144).  When
    ``contained_in`` names a container with no polygon, the scope is taken from a
    ``sameAs`` co-referent's boundary where one exists; when no real boundary can
    be found the request is **failed closed** (no hits).  Either way ``scope`` in
    the response records exactly what was applied, so the client can warn the user.
    """
    import httpx
    from collections import defaultdict

    has_query = bool(req.query and req.query.strip())
    # Echoed on every return path, empty ones included (place#157).
    ns_searched = list(req.namespaces or [])
    # Echoed alongside it (place#294): the exclusion that really applies.
    ns_excluded = [] if req.namespaces else list(req.exclude_namespaces or [])
    if not has_query and not req.contained_in and not req.bounds and not _is_radial(req):
        return ReconcileResponse(namespaces_searched=ns_searched, namespaces_excluded=ns_excluded)
    pure_spatial = not has_query

    variants, variant_vectors = _normalise_variants(req) if has_query else ([], [])

    # Forms the gateway derives itself. A bracketed qualifier is editorial
    # apparatus, never part of an indexed toponym, so the raw cell value is the
    # one string guaranteed not to match (place#199) — and a caller that sends no
    # `variants` had no way to reach the record at all. Deduped against the
    # primary and the caller's own variants (so Map your Data, which already
    # derives these client-side, pays nothing), and held inside the same
    # MAX_VARIANTS budget so the discovery fan-out cannot grow past it.
    derived_forms: list[str] = []
    if has_query:
        headroom = MAX_VARIANTS - len(variants)
        if headroom > 0:
            known = {req.query.strip().casefold()} | {v.casefold() for v in variants}
            derived_forms = [f for f in _derive_name_forms(req.query)
                             if f.casefold() not in known][:headroom]

    auth = _es_auth()

    # Build inclusion prefixes when a positive namespace filter is given
    include_prefixes = tuple(f"{ns}:" for ns in req.namespaces) if req.namespaces else ()

    # An explicit `namespaces` OVERRIDES `exclude_namespaces` (per its field doc):
    # apply the exclusion only when no positive include set was given, else a
    # request for a default-excluded namespace (exclude_namespaces defaults to
    # ["gb"]) is silently dropped despite being explicitly requested.
    exclude_prefixes = (
        ()
        if req.namespaces
        else tuple(f"{ns}:" for ns in req.exclude_namespaces) if req.exclude_namespaces
        else ()
    )

    # place_id → best toponym-match score
    place_scores: dict[str, float] = {}
    # place_id → matching toponym name (only tracked when clustering fuel wanted)
    match_names: dict[str, str] = {} if req.include_clustering_fields else None

    async with httpx.AsyncClient(timeout=30) as client:
        st.mark("prep")
        # ------------------------------------------------------------------
        # Step 0: Resolve containment region (contained_in place_ids or bounds)
        # ------------------------------------------------------------------

        region = None
        if req.contained_in:
            try:
                # A container with no polygon no longer drops the scope:
                # resolve_region falls back to an APPROXIMATE buffered-point
                # region (flagged approximate=True). None now means "not even a
                # seed point" — a scope we genuinely cannot apply.
                region = await spatial.resolve_region(req.contained_in, client, auth)
            except spatial.RegionError as exc:
                raise HTTPException(status_code=422, detail=str(exc))
        elif _is_radial(req):
            # Radial filter as an H3 disc. Answering "near this point" needs no
            # geometry at all — every indexed geometry already carries an H3 cover —
            # so this path builds no polygon, unions nothing and prepares nothing.
            region = spatial.region_from_circle(req.lat, req.lng, req.radius)
        elif req.bounds:
            region = spatial.region_from_geojson(req.bounds)

        # place#400: the remaining requested scopes are INTERSECTED with the
        # primary one instead of being dropped (before, `contained_in` silently
        # replaced `lat/lng/radius` and `bounds`). They are refined in Python
        # after the primary prefilter, so they can only narrow — never widen —
        # and cost nothing when absent.
        extra_regions, extra_names, extra_unbuilt = _secondary_regions(req)

        scope = _build_scope_info(req, region)
        st.mark("region")
        if scope is not None and scope.applied and extra_names:
            note = "Also intersected with: " + ", ".join(extra_names) + "."
            scope.message = f"{scope.message} {note}".strip() if scope.message else note
        if scope is not None and scope.applied and extra_unbuilt:
            # A scope that was asked for but cannot be built must fail closed,
            # exactly as the primary one does (place#144).
            scope.applied = False
            scope.mode = "none"
            scope.message = ("Could not build the requested " + ", ".join(extra_unbuilt)
                             + " scope, so no results are returned rather than "
                               "results that ignore it.")

        if scope is not None and not scope.applied:
            # FAIL CLOSED. A scope was explicitly requested but no spatial
            # constraint of any kind could be built, so answering with the
            # unconstrained result set would silently ignore it (place#144).
            # Return nothing plus the reason, and let the client warn the user.
            logger.info("reconcile: scope requested but not applied — %s", scope.message)
            st.degraded()
            return ReconcileResponse(
                scope=scope, variants_used=variants,
                namespaces_searched=ns_searched, namespaces_excluded=ns_excluded,
            )

        if pure_spatial and region is None and not req.bounds:
            return ReconcileResponse(
                scope=scope, variants_used=variants,
                namespaces_searched=ns_searched, namespaces_excluded=ns_excluded,
            )

        # ------------------------------------------------------------------
        # Step 1: Discovery — search toponyms → collect unique place_ids
        # (skipped for a pure-spatial query)
        # ------------------------------------------------------------------

        if not pure_spatial:
            if req.mode in ("fuzzy", "phonetic"):
                # One KNN pass per name form. The embedding space differs per
                # form, so (unlike the text path) these cannot be OR-ed into a
                # single query — but they are independent, so run them together
                # and union the results, each place keeping its best score.
                #
                # Each pass is normalised by its OWN top score before it competes
                # (``normalise=True``): raw KNN ``_score``s are cosines to
                # *different* query vectors and are not comparable across passes.
                # Without that, a variant whose phonetic neighbourhood happens to
                # be tighter than the primary's returned higher raw scores, and
                # its junk neighbours outranked — and, after the candidate-pool
                # cut, evicted — the correct match (place#197).
                knn_lang = _normalise_lang(req.lang)
                passes: list[tuple[str, Optional[list[int]], float]] = [
                    (req.query, req.query_vector, 1.0)
                ]
                passes += [
                    (form, vec, VARIANT_SCORE_WEIGHT)
                    for form, vec in zip(variants, variant_vectors)
                ]
                # Gateway-derived forms ride the same channel, graded by how
                # much of the query each one keeps: a rearrangement is worth as
                # much as a client-supplied variant, a truncation less (see
                # ``derived_form_weight`` — this is what stops `Melford` taking
                # rank 1 from `Long Melford`). No client vector exists for them,
                # so they are embedded server-side.
                passes += [(form, None, _derived_form_weight(req.query, form))
                           for form in derived_forms]
                bodies = [
                    (_build_phonetic_knn(form, lang=knn_lang,
                                         k=200, similarity=KNN_SIMILARITY_FLOOR,
                                         query_vector=vec,
                                         query_vector_model=req.query_vector_model,
                                         namespaces=req.namespaces or None), weight)
                    for form, vec, weight in passes
                ]
                bodies = [(b, w) for b, w in bodies if b]
                if len(bodies) < len(passes):
                    st.degraded()   # a form could not be embedded: phonetic pass missing
                st.mark("embed_build")

                # ...plus ONE lexical pass over every form. KNN alone does not
                # reliably retrieve a toponym spelled exactly as asked, so an
                # exact match enters discovery on lexical evidence rather than
                # phonetic proximity, and outranks any neighbour (place#197/#188).
                # It rides in the same gather — no extra round-trip latency — and
                # runs even when Symphonym is down, which used to mean no
                # discovery at all.
                form_boosts: dict[str, float] = {}
                form_weights: dict[str, float] = {}
                for form, _vec, weight in passes:
                    key = (form or "").strip().lower()
                    if key:
                        boost = LEXICAL_EXACT_BOOST * weight
                        form_boosts[key] = max(form_boosts.get(key, 0.0), boost)
                        form_weights[form.strip()] = max(
                            form_weights.get(form.strip(), 0.0), weight)
                lex_body = _build_lexical_exact_query(
                    [form for form, _, _ in passes],
                    namespaces=req.namespaces or None,
                )

                # ...and a NEAR-MISS lexical pass over the same forms (place#199).
                # Exact-or-phonetic left no way for a form that is merely CLOSE to
                # an indexed spelling to be found: `Broxbourn` finds Broxbourne
                # perfectly as a query and contributed nothing at all as a variant,
                # because a variant could only ever help by being spelled exactly
                # as indexed. Since place#188 the client deliberately derives forms
                # it believes are better than the raw cell value, so that was
                # backwards. Same gather, so still one round trip.
                fz_body = _build_lexical_fuzzy_query(
                    [form for form, _, _ in passes],
                    namespaces=req.namespaces or None,
                    variant_weight=VARIANT_SCORE_WEIGHT,
                )

                # (kind, weight, body) — ORDER MATTERS on the way back in: the
                # phonetic passes establish each place's base score by max, then
                # the two lexical tiers ADD to it, so a place found several ways
                # outranks one found a single way.
                requests: list[tuple[str, float, dict]] = [
                    ("knn", weight, body) for body, weight in bodies
                ]
                if fz_body:
                    requests.append(("near", 1.0, fz_body))
                if lex_body:
                    requests.append(("exact", 1.0, lex_body))

                st.mark("build_queries")
                if requests:
                    responses = await asyncio.gather(*[
                        client.post(
                            f"{ES_BACKEND}/{TOPONYMS_INDEX}/_search",
                            json=body,
                            auth=auth,
                            headers=ES_HEADERS,
                        )
                        for _, _, body in requests
                    ])
                    st.mark("es_discovery")
                    for (kind, weight, _), resp in zip(requests, responses):
                        resp.raise_for_status()
                        _dj = resp.json()
                        st.took("discovery", _dj)
                        # Per-search server time and yield: which of the 3 parallel
                        # discovery searches (knn / near-miss / exact) costs what.
                        st.took("discovery_" + kind, _dj)
                        hits = _dj.get("hits", {}).get("hits", [])
                        st.add("hits_" + kind, len(hits))
                        if kind == "knn":
                            # Scale the whole pass by how good its best hit
                            # actually is, so a pass that found only noise no
                            # longer contributes as much as one that found the
                            # answer (place#199 B). Within-pass normalisation —
                            # and so place#197's invariant — is untouched.
                            quality = _knn_pass_quality(hits)
                            _collect_place_ids(hits, place_scores, exclude_prefixes,
                                               include_prefixes, match_names,
                                               score_scale=weight * quality,
                                               normalise=True)
                        elif kind == "near":
                            near = _apply_lexical_near_miss(
                                hits, place_scores, form_weights,
                                exclude_prefixes, include_prefixes, match_names)
                            logger.debug(
                                "reconcile: near-miss pass boosted %d place(s)", near)
                        else:
                            boosted = _apply_lexical_boost(
                                hits, place_scores, form_boosts,
                                exclude_prefixes, include_prefixes, match_names)
                            logger.debug(
                                "reconcile: lexical pass boosted %d place(s)", boosted)
            else:
                # Text modes OR the variants into ONE request (dis_max keeps the
                # best single-form score per toponym rather than summing).
                text_body = _build_toponym_query(
                    req.query, req.mode,
                    # Widen the discovery window so the extra forms don't squeeze
                    # each other out of a fixed top-200 (cf. the #127 symptom).
                    size=_WIDE_WINDOW if _is_wide(req) else min(200 * (1 + len(variants)), 800),
                    namespaces=req.namespaces or None,
                    variants=variants or None, variant_weight=VARIANT_SCORE_WEIGHT,
                )
                text_resp = await client.post(
                    f"{ES_BACKEND}/{TOPONYMS_INDEX}/_search",
                    json=text_body,
                    auth=auth,
                    headers=ES_HEADERS,
                )
                text_resp.raise_for_status()
                _dj = text_resp.json()
                st.took("discovery", _dj)
                st.mark("es_discovery")
                text_hits = _dj.get("hits", {}).get("hits", [])
                _collect_place_ids(text_hits, place_scores, exclude_prefixes,
                                   include_prefixes, match_names)

            st.mark("discovery_score")
            st.n("discovery_places", len(place_scores))
            if not place_scores:
                return ReconcileResponse(
                scope=scope, variants_used=variants,
                namespaces_searched=ns_searched, namespaces_excluded=ns_excluded,
            )

        # ------------------------------------------------------------------
        # Step 2: Filtering — fetch places by ID + spatial/temporal/ccode
        # ------------------------------------------------------------------

        # Candidate pool size — over-fetch so Step 4's re-ranking still has the
        # best candidates to choose from after the filters trim. The floor
        # matters now that the pool is score-ordered rather than a doc-order
        # page: a client asking for 10 results under a ccode/temporal filter
        # would otherwise be reconciling against 40 candidates, and the filters
        # could eat nearly all of them. 200 matches the discovery `k`.
        #
        # NOT on the pure-spatial path. There are no discovery scores to protect
        # there, and every extra candidate is another Python-side containment
        # test against the region — the most expensive thing this endpoint does.
        want = req.size + req.offset      # results needed from the top of the ranking (offset = pagination)
        pool_k = (min(want * 8, 10000) if pure_spatial
                  else min(max(want * 4, _WIDE_WINDOW if _is_wide(req) else 200), 10000))

        # Take the top-K place_ids BY DISCOVERY SCORE, as /api/search does —
        # reconcile sent the whole set and let ES's doc-order `size` cut choose,
        # which silently dropped the correct match once `variants` grew the pool
        # past the window (place#197).
        # Filters must see the discovered set BEFORE the pool cut (place#412), or
        # a match ranked below it is lost. Ids only, no geometry; if the pass
        # fails, the cut falls back to discovery score as before.
        if not pure_spatial and len(place_scores) > pool_k and (
                req.types or req.fclasses or req.ccodes or region is not None or req.bounds
                or req.start_year is not None or req.end_year is not None):
            try:
                window_ids = _rank_candidate_ids(place_scores, FILTER_WINDOW)
                light = _build_places_filter(
                    place_ids=window_ids, ccodes=req.ccodes,
                    bounds=(req.bounds if region is None else None), region=region,
                    start_year=req.start_year, end_year=req.end_year, undated=req.undated,
                    size=len(window_ids), exclude_namespaces=req.exclude_namespaces or None,
                    namespaces=req.namespaces, fclasses=req.fclasses,
                    types=_native_types(req.types), aat_types=_aat_types(req.types),
                    area_only=req.area_only, geom="none", links=False)
                lresp = await client.post(f"{ES_BACKEND}/{PLACES_INDEX}/_search",
                                          json=light, auth=auth, headers=ES_HEADERS)
                lresp.raise_for_status()
                passing = {(h.get("_source") or {}).get("place_id")
                           for h in lresp.json().get("hits", {}).get("hits", [])}
                place_scores = {pid: s for pid, s in place_scores.items() if pid in passing}
            except Exception as e:  # noqa: BLE001
                logger.warning("reconcile: filter pre-pass failed (non-fatal): %s", e)

        fetch_ids = None if pure_spatial else _rank_candidate_ids(place_scores, pool_k)

        places_body = _build_places_filter(
            place_ids=fetch_ids,
            ccodes=req.ccodes,
            bounds=(req.bounds if region is None else None),
            region=region,
            start_year=req.start_year,
            end_year=req.end_year,
            temporal_mode=req.temporal_mode,
            # Without this a year window dropped every place with no timespan,
            # whatever the caller asked: Map your Data's "undated places
            # included" tick reached only WHG's legacy index (2026-10-12).
            undated=req.undated,
            size=pool_k,
            exclude_namespaces=req.exclude_namespaces or None,
            namespaces=req.namespaces,
            fclasses=req.fclasses,
            types=_native_types(req.types),
            aat_types=_aat_types(req.types),
            clustering_fields=req.include_clustering_fields,
            area_only=req.area_only,
            # place#273 — WITHOUT this, candidates carry no type at all, and
            # 16.6% of *confident* accepted matches were lakes, airfields and
            # war memorials. It is a RANKING failure, not a coverage one: in 5
            # of 6 probed rows the correctly-typed settlement was already in
            # the pool and lost to an identically-named non-settlement, because
            # nothing downstream could tell them apart.
            #
            # `types` reached the response only when `include_clustering_fields`
            # was set — an opt-in defaulting to false — so the ordinary
            # reconcile caller never saw it.
            #
            # Deliberately `extra_source` rather than the shared base list:
            # `build_places_filter` also serves /api/search, and widening every
            # search hit's payload is a separate decision from fixing reconcile.
            extra_source=["types"],
        )
        # A name-less circle has no match score, so nearest-first is the only
        # meaningful order. It must be Elasticsearch's sort, not a later one:
        # the pool is capped, and an unsorted cap keeps an arbitrary slice of
        # the disc. Every later step preserves the order of equal scores.
        if pure_spatial and _is_radial(req):
            places_body["sort"] = [_nearest_first(req.lat, req.lng)]
        places_resp = await client.post(
            f"{ES_BACKEND}/{PLACES_INDEX}/_search",
            json=places_body,
            auth=auth,
            headers=ES_HEADERS,
        )
        places_resp.raise_for_status()
        places_result = places_resp.json()
        st.took("places", places_result)
        st.mark("es_places")

        raw_hits = places_result.get("hits", {}).get("hits", [])

        # --------------------------------------------------------------
        # Step 2.5: Precise containment refine (fuzzy H3 / exact Shapely)
        # --------------------------------------------------------------
        if region is not None:
            reader = None
            if req.containment == "exact":
                reader = spatial.get_geom_reader()
            # See search.py: exact runs off the event loop, fuzzy inline.
            raw_hits = await spatial.apply_containment_async(
                raw_hits, region, req.containment, req.relation, reader=reader,
            )
            for extra in extra_regions:
                raw_hits = await spatial.apply_containment_async(
                    raw_hits, extra, req.containment, req.relation, reader=reader,
                )
                if spatial.exact_degraded(extra, req.containment):
                    spatial.mark_scope_degraded(scope)
            # An `exact` request that found no polygon behind the region was
            # answered by the fuzzy test. Say so — `applied: true, mode:
            # "polygon"` is true of the region and silent about its precision,
            # and the hit count looks plausible either way.
            if spatial.exact_degraded(region, req.containment):
                spatial.mark_scope_degraded(scope)
            raw_hits = raw_hits[: want * 4]

        st.mark("containment")
        # Only the top `size` survivors can reach the response — Step 4 sorts by
        # discovery score and slices to req.size — yet enrichment used to fetch the
        # names of ALL of them: up to 200 places (~1,200 toponym documents at the
        # median) per unscoped query, ~36% of its request time. Rank first, enrich
        # only what will be returned. Output is identical (see _top_hits_by_score).
        n_before_trim = len(raw_hits)
        st.n("surviving", n_before_trim)
        raw_hits = _top_hits_by_score(raw_hits, place_scores, want)
        surviving_pids = [
            h.get("_source", {}).get("place_id", "") for h in raw_hits
        ]
        st.n("enriched", len(surviving_pids))
        surviving_set = set(surviving_pids)

        # ------------------------------------------------------------------
        # Step 3: Enrichment — fetch all toponyms for surviving places
        # ------------------------------------------------------------------

        # place_id → list of {"label": ..., "lang": ...}
        place_toponyms: dict[str, list[dict]] = defaultdict(list)

        if surviving_pids:
            try:
                _tj = await _fetch_toponyms(
                    client, surviving_pids, auth=auth, headers=ES_HEADERS,
                    # Sized from the UNTRIMMED count, as before: a smaller cap could
                    # only truncate a large place's names sooner, never help.
                    size=max(n_before_trim * 30, 500),
                    with_embeddings=req.include_embeddings,
                )
                st.took("enrich", _tj)
                st.mark("es_enrich")
                topo_hits = _tj.get("hits", {}).get("hits", [])
                st.n("enrich_hits", len(topo_hits))
                for th in topo_hits:
                    src = th.get("_source", {})
                    label = src.get("name", "")
                    lang = src.get("lang")
                    entry = {"label": label, "lang": lang}
                    if req.include_embeddings and src.get("embedding"):
                        entry["phon_emb"] = src["embedding"]
                    for pid in (src.get("attestations") or []):
                        if pid in surviving_set:
                            place_toponyms[pid].append(entry)
            except Exception as e:
                # Non-fatal: candidates will fall back to nested place data
                logger.warning(f"Toponym enrichment failed (non-fatal): {e}")
                st.degraded()

    st.mark("enrich_loop")

    # ------------------------------------------------------------------
    # Step 4: Format response, ranking by toponym-match score
    # ------------------------------------------------------------------

    # Re-attach toponym scores and normalise to 0–100
    max_toponym_score = max(place_scores.values()) if place_scores else 1.0

    # The absolute companion to that relative score (place#199 C). Only the
    # fuzzy/phonetic tiers are on an absolute scale, so only they publish one —
    # a text-mode BM25 score would be a different number wearing the same name.
    absolute_scale = (not pure_spatial) and req.mode in ("fuzzy", "phonetic")

    candidates = []
    for hit in raw_hits:
        src = hit.get("_source", {})
        pid = src.get("place_id", "")
        raw_score = place_scores.get(pid, 0.0)
        normalised = (raw_score / max_toponym_score * 100) if max_toponym_score > 0 else 0
        confidence = _absolute_confidence(raw_score) if absolute_scale else None
        # Use step-3 toponyms if available, else _format_candidate falls
        # back to nested toponyms in the places _source.
        toponyms = place_toponyms.get(pid) or None

        clustering = None
        query_match = None
        if req.include_clustering_fields:
            clustering = assemble_clustering_fields(src)
            matched = match_names.get(pid)
            query_match = {"name": matched, "score": normalised} if matched else None

        candidates.append(
            _format_candidate(src, normalised, toponyms, clustering, query_match,
                              confidence)
        )

    # Sort by score descending (ES returned them in filter order, not ranked)
    candidates.sort(key=lambda c: c.score, reverse=True)
    candidates = candidates[req.offset:req.offset + req.size]
    st.mark("format")
    st.n("hits", len(candidates))

    # ------------------------------------------------------------------
    # Step 5 (optional): Hard-link expansion — ship co-reference edges
    # ------------------------------------------------------------------
    # (Server-side cluster grouping was retired 2026-07-12 — reconciliation
    #  returns flat ranked candidates; the consumer clusters client-side.)

    edges: list[HardLinkEdge] = []
    if req.include_hard_links and candidates:
        try:
            edges = await asyncio.to_thread(
                expand_hard_links, [c.place_id for c in candidates])
        except Exception as e:  # best-effort enrichment — never fail the query
            logger.warning("Hard-link expansion failed (non-fatal): %s", e)
            st.degraded()

    st.mark("hardlinks")
    return ReconcileResponse(
        hits=candidates,
        namespaces=_collect_namespaces(candidates),
        namespaces_searched=ns_searched, namespaces_excluded=ns_excluded,
        scope=scope,
        variants_used=variants,
        derived_forms=derived_forms,
        edges=edges,
        clustering_params=load_clustering_params() if req.include_clustering_fields else None,
        toponym_stoplist=load_toponym_stoplist() if req.include_clustering_fields else [],
        max_score=candidates[0].score if candidates else 0,
        total=places_result.get("hits", {}).get("total", {}).get("value", len(candidates)),
    )


# Per-process reconcile result cache (see gateway/result_cache.py for the trade-offs).
_result_cache = TTLCache(RESULT_CACHE_SIZE, RESULT_CACHE_TTL)


def _cache_key(req: ReconcileRequest) -> str:
    """Every field of the request: the response is a pure function of it."""
    return hashlib.sha1(req.model_dump_json().encode("utf-8")).hexdigest()


def _cacheable(res: ReconcileResponse, st) -> bool:
    """Never store an answer produced on a fallback path, or a transient fault
    (ES hiccup, Symphonym down, a container that failed to resolve) would be
    served for the whole TTL."""
    if st.is_degraded:
        return False
    return not (res.scope is not None and not res.scope.applied)


@router.post("/reconcile", response_model=ReconcileResponse,
             description=inspect.cleandoc(_reconcile_search.__doc__ or ""))
async def reconcile_search(req: ReconcileRequest):
    """Thin wrapper: result cache + timing around ``_reconcile_search``."""
    if _stage_timing_active() and next(_stage_counter) % _STAGE_SAMPLE == 0:
        st = _Stages(req)
    else:
        st = _NullStages()
    fs_info = None
    if req.mode == "familysearch":
        # Translate FIRST: the cache key and everything downstream see ordinary gateway parameters,
        # and no phonetic pass can run (the translation yields lexical-only modes).
        from . import familysearch as _fs
        req, fs_info = await _fs.translate_request(req)
    cache = _result_cache
    key = None
    # Embeddings / clustering fuel make responses large and are rare: not cached.
    if cache.enabled and not req.include_embeddings and not req.include_clustering_fields:
        key = _cache_key(req)
        cached = cache.get(key)
        if cached is not None:
            st.n("cache_hit", 1)
            st.emit()
            return cached if fs_info is None else cached.model_copy(update={"familysearch": fs_info})
        st.n("cache_hit", 0)
    try:
        res = await _reconcile_search(req, st)
    except BaseException as exc:
        st.emit(error=type(exc).__name__)
        raise
    if key is not None and _cacheable(res, st):
        cache.put(key, res)
    st.emit()
    return res if fs_info is None else res.model_copy(update={"familysearch": fs_info})
