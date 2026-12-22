# processing/temporal.py

"""
Temporal encoding helpers — attestations, lifespans, and uncertainty bounds.

The defect this exists to prevent (place#164)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
``schemas/places.json`` gives every temporal endpoint three sub-fields — ``in``,
``earliest``, ``latest`` — under both ``start`` and ``end``. Ingestion used
``in`` almost exclusively, and that one choice inverted the meaning of most of
the corpus's dates:

===================================  ==========================================
encoding                             claim
===================================  ==========================================
``start.in = Y``, ``end.in = Y``     the place existed **only** in year Y
``start.latest = Y``,                started **no later than** Y, ended **no
``end.earliest = Y``                 earlier than** Y — i.e. **attested alive at Y**
===================================  ==========================================

Same two numbers, opposite meanings. A source that records places *as they
were* at some moment — OSM's planet dump, Index Villaris in 1680 — makes the
second claim, and we stored the first. Read literally, ``osm`` said "this place
existed only in 2025", so **every historical date filter excluded it**.

Encoded correctly the problem dissolves, because the **absent** outer bounds
carry the meaning:

.. code-block::

    definitely alive at Q :  start.latest <= Q <= end.earliest
    possibly  alive at Q :  (start.earliest ?? -inf) <= Q <= (end.latest ?? +inf)

An OSM boundary is then not *definitely* alive in 1500, but **is** *possibly*
alive, because ``start.earliest`` is absent and therefore unbounded. No
``end = 9999`` sentinel, no "+Contemporary" toggle, no year heuristic.

Choosing a helper
~~~~~~~~~~~~~~~~~
This is a **per-source interpretation**, not a global rule — not everything is
an attestation:

* :func:`attested_at` — the source is a snapshot: it records the place as it
  was at one moment (``osm``, ``ohm``-the-dump-date, ``tgn``, ``nl``, ``iv``,
  Wikidata P585 "point in time").
* :func:`attested_window` — the source's evidence is a *range* and we cannot
  say where in it the place was seen (``gb`` 1888–1914 survey window, ``ofs``
  1830–1849 register compilation, ``alc`` 1786–1789 publication). The
  *definite* core is legitimately empty; that is honest, not a defect.
* :func:`lifespan` — the source states a genuine start and/or end of existence
  (``ohm``'s ``start_date``/``end_date`` tags, ``clio`` polities, ``hgis``
  admin units, Wikidata P571 inception / P576 dissolved). ``in`` is *correct*
  here. Applies the closure rule below.
* :func:`bounded` — the source is natively fuzzy and gives real outer bounds
  (``po``/PeriodO, ``vob_*`` census snapshot sequences, coarse-precision
  Wikidata dates). This is the four-field model earning its keep.

Closure rule
~~~~~~~~~~~~
**Anything that ended must have started no later than it ended**, so a known
end always licenses a ``start.latest``. This is not cosmetic: the *definitely
alive* test needs an upper bound on ``start``, so without it a record carrying
only an end can **never be definitely alive at any year** — plainly wrong for a
historic county that existed in 1973. :func:`lifespan` applies it
automatically. Prefer a real start where one is known.
"""

from __future__ import annotations

import re as _re

from typing import Any

__all__ = [
    "attested_at",
    "attested_window",
    "to_astronomical",
    "DEEP_TIME",
    "pbf_attestation_year",
    "lifespan",
    "bounded",
    "apply_closure",
    "representable_year",
    "YEAR_MIN",
    "YEAR_MAX",
    "coerce_year",
    "normalise_timespans",
    "precision_bounds",
    "astronomical_year",
    "wikibase_bounds",
    "ENDPOINTS",
    "SUBFIELDS",
]

#: The two endpoints and three sub-fields every timespan may carry.
ENDPOINTS = ("start", "end")
SUBFIELDS = ("in", "earliest", "latest")


#: Years must survive the round trip into Elasticsearch. ``schemas/places.json``
#: maps every timespan sub-field ``long`` (widened from ``integer`` on
#: 2026-08-02), so the bound is signed 64-bit.
#:
#: It was ``integer``, and that cost real data: Wikidata models the age of the
#: universe as an ordinary time claim, and a value ~6x outside int32 makes ES
#: reject the **whole document** — 3,639 ``wd`` places lost their entire record
#: over a date that was never about the place. The obvious fix was to drop such
#: years, but ``po`` showed why that was wrong: 14 of its docs are geological
#: eons (Hadean, Archean, Eoarchean) whose dates ARE the content, and
#: ``gazetteer_temporal_extent`` already carries a clamp override admitting
#: years to -5e9 for exactly them. So the storage widened rather than the data
#: shrinking.
#:
#: The bound remains because Python integers are unbounded and ES is not; a
#: value beyond int64 would fail the same way. Nothing real reaches it — the
#: universe is ~1.4e10 years old and int64 spans ~9.2e18.
YEAR_MIN = -(2 ** 63)
YEAR_MAX = 2 ** 63 - 1


def representable_year(year: int | None) -> int | None:
    """``year`` if Elasticsearch can store it, else ``None``."""
    if year is None:
        return None
    return year if YEAR_MIN <= year <= YEAR_MAX else None


#: From this far back a year is a round geological figure and is never shifted
#: (the same rule as whg3 ``utils/years.py``).
DEEP_TIME = -100_000


def to_astronomical(year: "int | None") -> "int | None":
    """A historical year in astronomical numbering (-500 -> -499), place#369.

    Astronomical numbering (ISO 8601: year 0 is 1 BCE) is what the index is
    moving to. Sources that number historically (``-500`` = 500 BCE: Pleiades,
    Trismegistos, TGN, Wikidata's JSON dump) convert at extract, here.
    Historical numbering has no year 0; a 0 is returned unchanged.
    """
    if year is not None and DEEP_TIME < year < 0:
        return year + 1
    return year


def pbf_attestation_year(pbf_path, label: str = "osm") -> int:
    """Year an OSM planet dump attests, from its replication timestamp.

    The PBF header is the dump's own claim about itself; without it, fall back
    to :func:`source_release_year`.
    """
    try:
        import osmium

        header = osmium.io.Reader(str(pbf_path)).header()
        stamp = header.get("osmosis_replication_timestamp")
        if stamp:
            return int(str(stamp)[:4])
    except Exception as exc:
        print(f"WARN: could not read replication timestamp from {pbf_path}: {exc}")
    return source_release_year(pbf_path, label=label)


def _clean(ts: dict[str, Any]) -> list[dict[str, Any]]:
    """Drop empty endpoints; return ``[]`` rather than a meaningless ``[{}]``."""
    out = {k: v for k, v in ts.items() if v}
    return [out] if out else []


_OSM_YEAR_RE = _re.compile(
    r'^~?'                                            # optional leading tilde
    r'(?:(?:before|after|about|circa|ca)\s*:?\s*)?'   # optional qualifier
    r'(-?\d{1,5})'                                    # year, may be negative (BCE)
    r'(?:[-/]\d{1,2})?'                               # optional month
    r'(?:[-/]\d{1,2})?'                               # optional day
    r'(?:T.*)?$',                                     # optional time
    _re.IGNORECASE,
)
_OSM_CENTURY_RE = _re.compile(r'^C(\d{1,2})$', _re.IGNORECASE)   # C19 -> 1800


def parse_osm_year(date_str: "str | None") -> "int | None":
    """Integer year from an OSM/OHM ``start_date``/``end_date`` tag, or None.

    Promoted from `authorities/ohm-places.py`, unchanged, because
    `osm-places.py` now needs the identical parser and the two files share a
    tag schema. Duplicating it would have made a seventh instance of the
    problem item 2 of #246 exists to remove.
    """
    if not date_str:
        return None
    date_str = date_str.strip()
    m = _OSM_YEAR_RE.match(date_str)
    if m:
        try:
            return int(m.group(1))
        except (ValueError, OverflowError):
            return None
    m = _OSM_CENTURY_RE.match(date_str)
    if m:
        try:
            return (int(m.group(1)) - 1) * 100
        except ValueError:
            return None
    return None


def dated_or_attested(start: "int | None", end: "int | None",
                      attested_year: "int | None") -> list:
    """Source-stated bounds where they exist, attestation where they do not.

    The four-branch rule for a source that is a DATED SNAPSHOT carrying optional
    per-feature dates — which is `tgn` and, since #246 item 1, `osm`:

        start and end   a genuine lifespan — the one correct use of ``in``
        start only      began then, and the snapshot still lists it, so it is
                        *attested* alive at the snapshot year — NOT ended there
        end only        ended then; the closure rule bounds the start
        neither         attested at the snapshot year, no claim either way

    ⚠ The `start only` branch is the one that distinguishes this from OHM's
    `lifespan(start, end)`. OpenHistoricalMap is a map OF THE PAST, so an
    undated end is genuinely unknown. OSM is a map of the PRESENT: a feature
    tagged `start_date=1650` and present in the 2026 dump demonstrably still
    exists, and recording its end as unknown throws that away.
    """
    if start is None and end is None:
        return attested_at(attested_year)
    if start is None:
        return lifespan(end=end)
    if end is None:
        return bounded(start_earliest=start, start_latest=start,
                       end_earliest=attested_year)
    if start > end:
        start, end = end, start
    return lifespan(start, end)


def source_release_year(release: "str | Path | None" = None, *,
                        glob: str = "*", label: str = "",
                        quiet: bool = False) -> int:
    """The year a source release was produced — the year `attested_at` should use.

    ONE implementation, because there were SIX. `osm-places.py`, `tgn_temporal.py`,
    `nativeland-places.py`, `dplace-places.py`, `indexvillaris-places.py` and
    `wikidata-geoshapes.py` each grew their own mtime-then-`datetime.now().year`
    fallback, differing only in how they locate the release — a single file, or
    the newest member of a directory. Six copies of a convention is six places for
    it to drift, and the drift is silent: the wrong year here does not fail, it
    attests every record of a namespace to a year the source never claimed.

    ⚠ Three of the six were found by the test that guards this, not by the audit
    that prompted it — which had reported three. A grep for the pattern is worth
    more than an inspection of the namespaces you already suspect.

    ⚠ THE FALLBACK IS THE DANGEROUS PATH, so it announces itself. Falling back to
    *today* means the corpus asserts "attested now" for a release that may be
    years old — which is wrong in the direction nobody checks, because it makes
    the data look fresher than it is. A caller that reaches the fallback should
    see it in its log rather than discover it from a date filter later.

    Callers with a better signal than an mtime — `osm` reads the PBF's
    `osmosis_replication_timestamp`, which is the dump's own claim about itself —
    should use it first and fall back to this.
    """
    from datetime import datetime
    from pathlib import Path as _Path

    if release is not None:
        try:
            path = _Path(release)
            if path.is_dir():
                # A release delivered as several files dates from its NEWEST
                # member: an authority that ships a directory has no single
                # artefact to stat, and the oldest file in it would date the
                # release to whenever its least-updated part was written.
                stamps = [q.stat().st_mtime for q in path.glob(glob) if q.is_file()]
                if stamps:
                    return datetime.fromtimestamp(max(stamps)).year
                reason = f"{path} matched no files for glob {glob!r}"
            elif path.exists():
                return datetime.fromtimestamp(path.stat().st_mtime).year
            else:
                reason = f"{path} does not exist"
        except Exception as exc:                      # unreadable, bad type, …
            reason = f"{release!r} unreadable ({exc})"
    else:
        reason = "no release path given"
    year = datetime.now().year
    if not quiet:
        print(f"WARN: {label or 'source'} release year falling back to the current "
              f"year ({year}) — {reason}. Every undated record will be attested to "
              f"{year}, which is a claim about the SOURCE, not about today.")
    return year


def attested_at(year: int | None) -> list[dict[str, Any]]:
    """The source records the place *as it was* at ``year``.

    → ``start.latest = year``, ``end.earliest = year``: started no later than
    ``year``, ended no earlier than it. Definitely alive at ``year``; possibly
    alive at any time, since neither outer bound is asserted.

    This is the correct encoding for a dated snapshot — **not**
    ``start.in``/``end.in``, which claims the place existed *only* in that year.
    """
    year = representable_year(year)
    if year is None:
        return []
    return _clean({"start": {"latest": year}, "end": {"earliest": year}})


def attested_window(first: int | None, last: int | None) -> list[dict[str, Any]]:
    """The source attests the place *somewhere within* ``[first, last]``.

    For compilation/survey/publication windows where the evidence cannot be
    pinned to a year. Started no later than ``last``, ended no earlier than
    ``first`` — so the *definite* interval (``start.latest <= Q <=
    end.earliest``) is empty whenever ``first < last``. That is the honest
    reading: the place is *possibly* alive throughout, and definitely alive at
    no single year we can name.

    Degrades to :func:`attested_at` when the window is a single year, and
    tolerates a reversed pair rather than emitting nonsense.
    """
    first, last = representable_year(first), representable_year(last)
    if first is None and last is None:
        return []
    if first is None:
        return _clean({"start": {"latest": last}})
    if last is None:
        return _clean({"end": {"earliest": first}})
    if first > last:
        first, last = last, first
    return _clean({"start": {"latest": last}, "end": {"earliest": first}})


def lifespan(
    start: int | None = None,
    end: int | None = None,
    *,
    apply_closure: bool = True,
) -> list[dict[str, Any]]:
    """A genuine lifespan: the source states when the place began and/or ended.

    ``in`` is correct here — this is the one case where it is. Where ``end`` is
    known but ``start`` is not, the **closure rule** adds
    ``start.latest = end`` (see the module docstring), without which the record
    can never test as definitely alive at any year.

    Pass ``apply_closure=False`` only when the caller supplies its own
    ``start`` bound.
    """
    start, end = representable_year(start), representable_year(end)
    ts: dict[str, Any] = {}
    if start is not None:
        ts["start"] = {"in": start}
    if end is not None:
        ts["end"] = {"in": end}
        if start is None and apply_closure:
            ts["start"] = {"latest": end}
    return _clean(ts)


def bounded(
    start_earliest: int | None = None,
    start_latest: int | None = None,
    end_earliest: int | None = None,
    end_latest: int | None = None,
) -> list[dict[str, Any]]:
    """All four bounds, for natively-fuzzy sources.

    ``start_earliest <= start <= start_latest`` and
    ``end_earliest <= end <= end_latest``, any of which may be ``None`` for
    "unbounded". Used by PeriodO (whose model *is* this shape), by the
    ``vob_*`` census-snapshot sequences, and by coarse-precision Wikidata
    dates via :func:`precision_bounds`.

    The closure rule is applied when nothing bounds ``start`` from above but an
    end is known.

    An endpoint whose two bounds coincide is **collapsed to** ``in``: bounds
    that meet pin the year exactly, which is what ``in`` means, and emitting the
    canonical form spares every consumer the choice of two encodings for one
    fact. That costs nothing — ``in`` is exact and so already has to serve as
    both bounds when read back (see
    :func:`processing.gazetteer_temporal_extent.doc_temporal_bounds`), because
    genuine lifespans use it.
    """
    start_earliest = representable_year(start_earliest)
    start_latest = representable_year(start_latest)
    end_earliest = representable_year(end_earliest)
    end_latest = representable_year(end_latest)
    start: dict[str, Any] = {}
    end: dict[str, Any] = {}
    if start_earliest is not None:
        start["earliest"] = start_earliest
    if start_latest is not None:
        start["latest"] = start_latest
    if end_earliest is not None:
        end["earliest"] = end_earliest
    if end_latest is not None:
        end["latest"] = end_latest
    if not start and end:
        closure = end_earliest if end_earliest is not None else end_latest
        if closure is not None:
            start["latest"] = closure
    for node in (start, end):
        exact = node.get("earliest")
        if exact is not None and exact == node.get("latest"):
            node.clear()
            node["in"] = exact
    return _clean({"start": start, "end": end})


def apply_closure(timespans: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Add ``start.latest`` to any timespan that bounds an end but not a start.

    The closure rule for structures built or passed through elsewhere —
    :func:`lifespan` and :func:`bounded` apply it themselves, but a source whose
    LPF ``when`` we forward verbatim (``hgis``) or a script that assembles the
    dict by hand (``ohm``, ``clio``) needs it applied afterwards.

    Without it a record carrying only an end tests as definitely alive at **no**
    year, which is wrong for anything that demonstrably existed before it ended
    — an OHM feature with ``end_date=1932`` and no ``start_date``, say. The
    bound used is the tightest the end offers: ``in``, else ``earliest``, else
    ``latest``.

    Modifies nothing in place; returns a new list.
    """
    out: list[dict[str, Any]] = []
    for ts in timespans or []:
        if not isinstance(ts, dict):
            continue
        ts = {k: dict(v) for k, v in ts.items() if isinstance(v, dict)}
        end = ts.get("end") or {}
        if end and not ts.get("start"):
            closure = end.get("in", end.get("earliest", end.get("latest")))
            if closure is not None:
                ts["start"] = {"latest": closure}
        out.append(ts)
    return out


def coerce_year(value: Any) -> int | None:
    """Best-effort year from an int, a bare numeric string, or an ISO date.

    LPF ``earliest``/``latest`` are "sometimes a string ISO date, sometimes a
    bare number" (``processing/staged_parquet.py``), and 208,937 ``whg`` docs
    carry ``{"start": {"earliest": "2022"}}`` as **strings** — which the reader
    silently treated as undated. Handles ``2022``, ``"2022"``, ``"2022-01-01"``,
    ``"-0049"``, ``"-0049-03-15"`` (negative years / BCE) and ``"+1200"``.

    ``bool`` is rejected explicitly: it is an ``int`` subclass, and ``True``
    would otherwise read as year 1.

    **No range bound here.** This is shared with the *reader*
    (``gazetteer_temporal_extent``), which applies its own per-namespace clamp —
    and ``po`` deliberately admits geological years down to -5e9, because
    PeriodO covers geological periods. The storage bound
    (:func:`representable_year`) belongs on the write path: the builders and
    :func:`normalise_timespans`.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value == int(value) else None
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    negative = text.startswith("-")
    if text[0] in "+-":
        text = text[1:]
    # An ISO-ish date: take the year component only. We store years, so the
    # month/day are discarded rather than rounded.
    head = text.split("-", 1)[0]
    if not head.isdigit():
        return None
    try:
        year = int(head)
    except ValueError:
        return None
    return -year if negative else year


def normalise_timespans(timespans: Any) -> list[dict[str, Any]]:
    """Coerce every year in a timespan list to ``int``, dropping unparseable ones.

    Apply at the **write** path for any source that passes upstream temporal
    structures through verbatim — LPF ``whens`` above all. Three things go
    wrong without it (place#164):

    * **String years reach Elasticsearch.** The live index mapped
      ``geometries.timespans.start.earliest`` and ``end.latest`` as **``text``**
      where ``schemas/places.json`` declares ``integer``, because those
      sub-fields were created by *dynamic mapping* from the first values to
      arrive — and those were strings. A ``text`` field cannot be
      range-queried at all, so the dates were unusable even once read.
    * **Parquet schema inference fails.** LPF ``earliest`` is "sometimes a
      string ISO date, sometimes a bare number" across datasets
      (``processing/staged_parquet.py``), and mixed types across rows make
      pyarrow give up on the sidecar.
    * **The reader treated them as undated** — 208,937 ``whg`` docs.

    Endpoints left with no parseable year are dropped; a timespan left with
    neither endpoint is dropped entirely.
    """
    if not isinstance(timespans, list):
        return []
    out: list[dict[str, Any]] = []
    for ts in timespans:
        if not isinstance(ts, dict):
            continue
        clean: dict[str, Any] = {}
        for endpoint in ENDPOINTS:
            node = ts.get(endpoint)
            if not isinstance(node, dict):
                continue
            fields = {}
            for sub in SUBFIELDS:
                if sub not in node:
                    continue
                year = representable_year(coerce_year(node.get(sub)))
                if year is not None:
                    fields[sub] = year
            if fields:
                clean[endpoint] = fields
        if clean:
            out.append(clean)
    return out


# ── Wikidata precision ─────────────────────────────────────────────────────
# Wikibase time values carry a `precision` code alongside the timestamp.
# Ingestion read the timestamp and never the precision, so a century-precision
# inception (+1200-..., precision 7) became `start.in = 1200` — "began exactly
# in 1200" — where Wikidata said "some time in the 12th century".
PRECISION_YEAR = 9
PRECISION_DECADE = 8
PRECISION_CENTURY = 7
PRECISION_MILLENNIUM = 6

# Span in years covered by each coarse precision code.
_PRECISION_SPAN = {
    PRECISION_DECADE: 10,
    PRECISION_CENTURY: 100,
    PRECISION_MILLENNIUM: 1000,
}


def precision_bounds(year: int | None, precision: int | None) -> tuple[int | None, int | None]:
    """``(earliest, latest)`` for a Wikidata year at a given ``precision``.

    Year precision (9) or finer (10 month, 11 day) pins the year exactly and
    returns ``(year, year)`` — the caller should then use ``in``. Coarser codes
    return the containing decade / century / millennium.

    Wikidata writes the *start* of the coarse period (a 12th-century date is
    ``+1200-00-00`` at precision 7), so the bounds run forward from the
    truncated value. Returns ``(None, None)`` for an unknown/absent precision
    so the caller can fall back rather than invent a span.
    """
    if year is None:
        return None, None
    if precision is None:
        return None, None
    if precision >= PRECISION_YEAR:
        return year, year
    span = _PRECISION_SPAN.get(precision)
    if span is None:
        # Geological precisions (2–5) — spans of 10 kyr and up. We do not
        # pretend to represent those as year bounds.
        return None, None
    # Truncate toward negative infinity so BCE dates bound correctly.
    base = (year // span) * span
    return base, base + span - 1


#: Years this far back are never renumbered (place#369): at that depth a year's
#: difference is noise, and the figure is a round one that should stay round.
_UNSHIFTED_BEFORE = -100_000


def astronomical_year(year: "int | None") -> "int | None":
    """Historical year (``-500`` is 500 BCE, no year 0) → astronomical
    (``-499``), the numbering stored years are meant to use (place#369).

    Only for sources known to write historical numbering, such as the Wikidata
    JSON dump. Applying it to an astronomical source moves every BCE date.
    """
    if year is None or year >= 0 or year <= _UNSHIFTED_BEFORE:
        return year
    return year + 1


def wikibase_bounds(year: "int | None", precision: "int | None") -> "tuple[int | None, int | None]":
    """``(earliest, latest)`` of a Wikibase time value, in **historical** years.

    Follows what Wikibase itself displays, which differs from
    :func:`precision_bounds`' truncation: ``+1200`` at century precision reads
    "12th century" (1101–1200), ``+2000`` at millennium precision "2nd
    millennium" (1001–2000), and ``-0500`` at decade precision "500s BCE"
    (509–500 BCE). Centuries and millennia count up from 1 on both sides of
    the era; decades are named by their digits. ``(None, None)`` for an
    unknown or geological precision.
    """
    if year is None or precision is None:
        return None, None
    if precision >= PRECISION_YEAR:
        return year, year
    span = _PRECISION_SPAN.get(precision)
    if span is None:
        return None, None
    magnitude = abs(year)
    if span == 10:
        low = magnitude // 10 * 10
        high = low + 9
        low = max(low, 1)
    else:
        high = max(-(-magnitude // span), 1) * span
        low = high - span + 1
    return (low, high) if year >= 0 else (-high, -low)
