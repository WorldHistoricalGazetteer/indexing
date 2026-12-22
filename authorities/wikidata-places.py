# processing/wikidata-places.py

"""
Stage Wikidata places data to ``{STAGED_BASE_DIR}/wd/extract/places.jsonl``.

OPTIMIZED — uses orjson and byte-scanning for 3-5× speedup over the
naive parser.
"""

import gzip
import re
import sys
import os
import traceback
from urllib.parse import quote

import orjson  # Much faster than json
from processing.helpers import enrich_geometry, write_staged_place_doc
from processing.settings import (
    GEOSHAPE_REFS_FILE,
    WIKIDATA_DUMP_FILE,
    WIKIDATA_P1014_FILE,
    WIKIDATA_TGN_FILE,
)
from processing.titles import preferred_label
from processing.temporal import (
    PRECISION_YEAR,
    attested_at,
    astronomical_year,
    attested_window,
    bounded,
    lifespan,
    wikibase_bounds,
)
from typesystem.extract_wikidata_p1014 import extract_p1014_ids

# Wikipedia sitelink allow-list. A well-known place can carry 100–300 sitelinks;
# storing every URL bloats the index, so we keep only these language wikis.
# Tune this set to taste (kept broad enough to cover the WHG UI languages plus
# the largest Wikipedias). `enwiki` is effectively always desired.
WIKIPEDIA_SITELINK_LANGS = frozenset({
    'en', 'fr', 'de', 'es', 'it', 'pt', 'nl', 'ru', 'pl', 'sv',
    'zh', 'ja', 'ar', 'fa', 'tr', 'uk', 'he', 'el', 'cs', 'ca',
})

# Pre-compile byte patterns for fast scanning
SKIP_BYTES = {b'[', b']', b''}
GEOGRAPHIC_TYPES = {
    b'"Q82794"', b'"Q515"', b'"Q486972"', b'"Q532"', b'"Q7275"', b'"Q6256"',
    b'"Q23442"', b'"Q8502"', b'"Q4022"', b'"Q23397"', b'"Q34763"', b'"Q33837"'
}
NON_GEOGRAPHIC_TYPES = {b'"Q5"', b'"Q35127"', b'"Q4167836"', b'"Q13442814"'}


#: External-identifier statements turned into identity relations (place#270):
#: (property, place_id prefix, label, accepted value shape).
IDENTIFIER_RELATIONS = (
    ('P1566', 'gn:', 'GeoNames', re.compile(r'\d+')),
    ('P1584', 'pl:', 'Pleiades', re.compile(r'\d+')),
    ('P1958', 'tm:', 'Trismegistos', re.compile(r'\d+')),
    # Wikidata holds the bare number; CHGIS ids are ``hvd_<number>``.
    ('P4711', 'chgis:hvd_', 'CHGIS', re.compile(r'\d+')),
)

# P4390 (mapping relation type), a qualifier that weakens an identifier claim.
_EXACT_MATCH = 'Q39893449'
_CLOSE_MATCH = 'Q39893184'


def _mapping_type_qid(claim):
    """QID of the claim's P4390 qualifier, or None."""
    for snak in (claim.get('qualifiers') or {}).get('P4390') or ():
        try:
            return snak['datavalue']['value']['id']
        except (KeyError, TypeError):
            continue
    return None


def extract_identifier_relations(claims):
    """``sameAs`` relations for every usable external identifier.

    Every non-deprecated value of each property counts, not just the first. A
    P4390 qualifier of "close match" downgrades the relation to ``closeMatch``;
    broad, narrow and related matches are not identity and are skipped.
    """
    relations = []
    seen = set()
    for prop, prefix, label, shape in IDENTIFIER_RELATIONS:
        for claim in claims.get(prop) or ():
            if claim.get('rank') == 'deprecated':
                continue
            try:
                value = claim['mainsnak']['datavalue']['value']
            except (KeyError, TypeError):
                continue
            if not isinstance(value, str) or not shape.fullmatch(value):
                continue
            mapping = _mapping_type_qid(claim)
            if mapping in (None, _EXACT_MATCH):
                relation_type = 'sameAs'
            elif mapping == _CLOSE_MATCH:
                relation_type = 'closeMatch'
            else:
                continue
            target = f"{prefix}{value}"
            if target in seen:
                continue
            seen.add(target)
            relations.append({
                'relation_type': relation_type,
                'related_place_id': target,
                'label': label,
            })
    return relations


def extract_tgn_rows(qid, claims):
    """Side-output rows for P1667 (Getty TGN ID) — see WIKIDATA_TGN_FILE."""
    rows = []
    for claim in claims.get('P1667') or ():
        if claim.get('rank') == 'deprecated':
            continue
        try:
            value = claim['mainsnak']['datavalue']['value']
        except (KeyError, TypeError):
            continue
        if isinstance(value, str) and re.fullmatch(r'\d+', value):
            rows.append({'qid': qid, 'tgn_id': value,
                         'mapping_type': _mapping_type_qid(claim)})
    return rows


def stream_wikidata_fast(file_path):
    """Generator yielding Wikidata entities - OPTIMIZED."""
    with gzip.open(file_path, 'rb') as f:  # Binary mode for orjson
        for line in f:
            line = line.strip()
            if line in SKIP_BYTES or line == b'[' or line == b']':
                continue
            if line.endswith(b','):
                line = line[:-1]

            # Quick pre-filter: skip if no geographic markers at all — but KEEP
            # lines carrying P1014 (Getty AAT ID), which sit on non-geographic
            # type-concept entities and feed the AAT crosswalk side-output.
            if (b'"P625"' not in line and b'"P3896"' not in line
                    and b'"P31"' not in line and b'"P1014"' not in line):
                continue

            try:
                yield orjson.loads(line)
            except:
                continue


def is_geographic_entity_fast(entity, entity_bytes):
    """Check if geographic - OPTIMIZED with byte scanning."""
    claims = entity.get('claims')
    if not claims:
        return False

    # Fast byte check for P31 (instance of)
    if b'"P31"' in entity_bytes:
        # Check for non-geographic types first (faster rejection)
        for non_geo in NON_GEOGRAPHIC_TYPES:
            if non_geo in entity_bytes:
                return False

        # Check for geographic types
        for geo in GEOGRAPHIC_TYPES:
            if geo in entity_bytes:
                return True

    # Has coordinates?
    if 'P625' in claims:
        return True

    # Has geoshape?
    if 'P3896' in claims:
        return True

    return False


_EARTH = 'http://www.wikidata.org/entity/Q2'


def _by_rank(claims, prop):
    """Claims of ``prop``, preferred rank first, deprecated ones dropped."""
    usable = [c for c in claims.get(prop) or () if c.get('rank') != 'deprecated']
    return sorted(usable, key=lambda c: c.get('rank') != 'preferred')


def extract_coordinates_fast(claims):
    """``[lon, lat]`` of the best-ranked coordinate **on Earth**, else None.

    P625 names the globe it is measured on. Ignoring it put lunar craters and
    Martian volcanoes on the map of the Earth.
    """
    for claim in _by_rank(claims, 'P625'):
        try:
            coords = claim['mainsnak']['datavalue']['value']
            if coords.get('globe') not in (None, _EARTH):
                continue
            return [coords['longitude'], coords['latitude']]
        except (KeyError, TypeError, AttributeError):
            continue

    return None


def is_off_earth(claims):
    """True when the entity's coordinates are all on another body."""
    globes = []
    for claim in _by_rank(claims, 'P625'):
        try:
            globes.append(claim['mainsnak']['datavalue']['value'].get('globe'))
        except (KeyError, TypeError, AttributeError):
            continue
    return bool(globes) and all(g not in (None, _EARTH) for g in globes)


def extract_geoshape_ref_fast(claims):
    """Extract the best-ranked geoshape reference."""
    for claim in _by_rank(claims, 'P3896'):
        try:
            value = claim['mainsnak']['datavalue']['value']
            if isinstance(value, str) and value.startswith('Data:'):
                return value[5:]
        except (KeyError, TypeError):
            continue

    return None


def extract_population_fast(claims):
    """Extract population - OPTIMIZED."""
    p1082 = claims.get('P1082')
    if not p1082:
        return None

    for claim in p1082:
        try:
            amount = claim['mainsnak']['datavalue']['value']['amount']
            return int(float(amount.lstrip('+')))
        except (KeyError, TypeError, ValueError):
            continue

    return None


def _year_from_wikidata_time(time_str):
    """Parse a Wikidata time string into an integer year.

    Format is ``+YYYY-MM-DDTHH:MM:SSZ`` (CE) or ``-YYYY-MM-DDTHH:MM:SSZ``
    (BCE), with variable-width year for deep past. Returns ``None`` for
    unparseable input.
    """
    if not isinstance(time_str, str) or len(time_str) < 5:
        return None
    sign = time_str[0]
    if sign not in ("+", "-"):
        return None
    rest = time_str[1:]
    dash = rest.find("-")
    if dash <= 0:
        return None
    try:
        year = int(rest[:dash])
    except ValueError:
        return None
    return -year if sign == "-" else year


def _claims_with_precision(claims, prop):
    """``[(year, precision)]`` for every usable claim of ``prop``.

    Wikibase time values carry a ``precision`` code beside the timestamp
    (11 day · 10 month · 9 year · 8 decade · 7 century · 6 millennium).
    Ingestion read ``["time"]`` and **never** ``["precision"]``, so a
    century-precision inception (``+1200-…``, precision 7) became
    ``start.in = 1200`` — "began exactly in 1200" — where Wikidata said "some
    time in the 12th century". That is ~3.55% of dated claims, concentrated in
    ancient and medieval places (place#164).
    """
    out = []
    for claim in claims.get(prop) or ():
        if claim.get("rank") == "deprecated":
            continue
        try:
            value = claim["mainsnak"]["datavalue"]["value"]
        except (KeyError, TypeError):
            continue
        if not isinstance(value, dict):
            continue
        year = _year_from_wikidata_time(value.get("time"))
        if year is None:
            continue
        out.append((year, value.get("precision")))
    return out


def _endpoint_from_claims(entries, pick):
    """``(earliest, latest)`` for one endpoint, in astronomical years.

    ``pick`` is ``min`` for a start and ``max`` for an end. An exact
    (year-or-finer) value yields ``(Y, Y)``; a coarse one yields the containing
    decade / century / millennium. Geological precisions fall back to the raw
    year rather than inventing a 10-kyr span.

    The JSON dump numbers years historically (``-0399`` is 399 BCE), so the
    bounds are worked out in that numbering and converted last (place#369).
    """
    if not entries:
        return None, None
    year, precision = pick(entries, key=lambda e: e[0])
    lo, hi = wikibase_bounds(year, precision)
    if lo is None:
        lo = hi = year
    return astronomical_year(lo), astronomical_year(hi)


def build_wikidata_timespans(claims):
    """Build a ``timespans`` list from Wikidata temporal claims.

    Properties consulted:
      * P571 — inception (start)
      * P580 — start time (alternative start)
      * P576 — dissolved, abolished or demolished (end)
      * P582 — end time (alternative end)
      * P585 — point in time — an **attestation**, not a lifespan

    Three place#164 fixes:

    1. **P585 was written as a point lifespan** — ``{"start": {"in": Y},
       "end": {"in": Y}}`` claimed the place existed *only* in year Y, where
       "point in time" means it was *recorded* then. Now an attestation.
    2. **Precision was discarded** — see :func:`_claims_with_precision`.
    3. **Closure rule** — an entity with P576 but no P571 gains
       ``start.latest`` from its end, without which it can never test as
       *definitely* alive at any year.

    P571 inception and P576 dissolution are **genuine** starts and ends, so
    ``in`` remains correct for them: most of ``wd`` is a real lifespan, not an
    attestation. Returns ``[]`` when no usable temporal data is present, so
    undated docs don't drag the corpus-wide extent toward today.
    """
    start_entries = _claims_with_precision(claims, "P571") or \
        _claims_with_precision(claims, "P580")
    end_entries = _claims_with_precision(claims, "P576") or \
        _claims_with_precision(claims, "P582")

    start_lo, start_hi = _endpoint_from_claims(start_entries, min)
    end_lo, end_hi = _endpoint_from_claims(end_entries, max)

    if start_lo is None and end_lo is None:
        # P585 "point in time": the place was RECORDED then. Attestation.
        point_entries = _claims_with_precision(claims, "P585")
        if not point_entries:
            return []
        lo, hi = _endpoint_from_claims(point_entries, min)
        return attested_window(lo, hi) if lo != hi else attested_at(lo)

    # Exact on both sides → a genuine lifespan, which is what `in` is for.
    if start_lo == start_hi and end_lo == end_hi:
        return lifespan(start_lo, end_lo)
    return bounded(start_lo, start_hi, end_lo, end_hi)


def create_place_doc_fast(entity, entity_bytes):
    """Create place document - OPTIMIZED."""
    qid = entity.get('id')
    if not qid:
        return None, None

    # Quick geographic check with byte scanning
    if not is_geographic_entity_fast(entity, entity_bytes):
        return None, None

    claims = entity.get('claims', {})

    # A Moon or Mars feature is not a place on this map, geoshape or not.
    if is_off_earth(claims):
        return None, None

    # Extract coordinates and geoshape
    coords = extract_coordinates_fast(claims)
    geoshape_ref = extract_geoshape_ref_fast(claims)

    # Must have spatial data
    if not coords and not geoshape_ref:
        return None, None

    # Extract labels efficiently
    labels = entity.get('labels', {})

    # Build toponyms — attach the entity-level timespan when available so
    # toponym attestations span the period the place actually existed (real
    # historical settlements, dissolved kingdoms, etc.). Authorities without
    # temporal data emit no timespans, leaving them out of the corpus-wide
    # extent rather than pinning them to today.
    timespans = build_wikidata_timespans(claims)

    toponyms = []
    seen = set()
    names = []  # (label, lang) in stored order — the title is chosen from these

    for lang, label_obj in labels.items():
        name = label_obj.get('value')
        if not name:
            continue
        lst = f"{name}@{lang}"
        if lst not in seen:
            entry = {'toponym_id': lst}
            if timespans:
                entry['timespans'] = timespans
            toponyms.append(entry)
            seen.add(lst)
            names.append((name, lang))

    # Add aliases
    for lang, alias_list in entity.get('aliases', {}).items():
        for alias_obj in alias_list:
            name = alias_obj.get('value')
            if not name:
                continue
            lst = f"{name}@{lang}"
            if lst not in seen:
                entry = {'toponym_id': lst}
                if timespans:
                    entry['timespans'] = timespans
                toponyms.append(entry)
                seen.add(lst)
                names.append((name, lang))

    # Title: the preferred name (en, en-*, mul, else the first name), the
    # QID only when the entity has no usable name at all. The rule is shared
    # with the gateway's read-time repair (processing/titles.py) so a
    # re-ingest shows the same name the repair already shows (place#290).
    # 2.72M wd records were stored with the QID as title by the old
    # `labels['en'] or labels['mul'] or qid` fallback; the QID remains the
    # identifier (`place_id` = wd:Q…) whichever name is chosen.
    title = preferred_label(names) or qid

    # Build base document
    doc = {
        'place_id': f"wd:{qid}",
        'title': title,
        'toponyms': toponyms
    }

    # Add geometries — propagate timespans onto each geometry entry too so
    # gazetteer_temporal_extent picks them up alongside the toponyms.
    if coords:
        point_geom = {'type': 'Point', 'coordinates': coords}
        geom_entry = enrich_geometry(point_geom, timespans=timespans or None)
        if geom_entry:
            doc['geometries'] = [geom_entry]

    # Add optional fields
    ccodes = []
    if 'P297' in claims:
        for claim in claims['P297']:
            try:
                code = claim['mainsnak']['datavalue']['value']
                if code:
                    ccodes.append(code)
            except (KeyError, TypeError):
                pass
    if ccodes:
        doc['ccodes'] = ccodes

    # Population
    population = extract_population_fast(claims)
    if population is not None:
        doc['population'] = population

    # Elevation
    if 'P2044' in claims:
        try:
            elev = claims['P2044'][0]['mainsnak']['datavalue']['value']['amount']
            doc['elevation'] = int(float(elev))
        except (KeyError, TypeError, ValueError, IndexError):
            pass

    # Types
    types = []
    if 'P31' in claims:
        for claim in claims['P31']:
            try:
                qid_type = claim['mainsnak']['datavalue']['value']['id']
                types.append({
                    'identifier': qid_type,
                    'label': 'wikidata',
                    'sourceLabel': qid_type
                })
            except (KeyError, TypeError):
                pass
    if types:
        doc['types'] = types

    # Co-references to the other gazetteers we index (place#270).
    relations = extract_identifier_relations(claims)
    if relations:
        doc['relations'] = relations

    # Wikipedia links from Wikidata sitelinks. `seeAlso` is the LPF/SKOS-neutral
    # choice for an article URL (NOT closeMatch/exactMatch — those are reserved
    # for authority co-references). O(sitelinks), allocation-light: this runs in
    # the hot per-entity loop over the whole dump.
    wiki_links = []
    for site, sl in (entity.get('sitelinks') or {}).items():
        if not site.endswith('wiki'):  # skip wikiquote/wikivoyage/commons/etc.
            continue
        lang = site[:-4]  # 'enwiki' -> 'en'
        if lang not in WIKIPEDIA_SITELINK_LANGS:
            continue
        title = sl.get('title')
        if not title:
            continue
        url = f"https://{lang}.wikipedia.org/wiki/" + quote(title.replace(' ', '_'))
        wiki_links.append({'type': 'seeAlso', 'identifier': url})
    if wiki_links:
        doc['links'] = wiki_links

    return doc, geoshape_ref


#: A record that raises is skipped; this many means the extractor is broken, and
#: a 96 h run that stages a fraction of the dump must not report success.
MAX_ENTITY_ERRORS = 1000


def stage_wikidata(file_path, geoshape_refs_file, p1014_file=WIKIDATA_P1014_FILE,
                   tgn_file=WIKIDATA_TGN_FILE):
    """Process Wikidata dump and stage records to /vast/ishi/staged/wd/extract/.

    Emits two side-outputs during the single (expensive) dump scan:
      * ``geoshape_refs_file`` — ``{qid, geoshape_ref}`` for P3896 geoshapes.
      * ``p1014_file`` — the Wikidata→Getty AAT crosswalk (``{qid, aat_id}``),
        extracted independently of the geographic place filter (the P1014-bearing
        type-concept entities are not places). Consumed by ``aat_mapper wikidata``.
      * ``tgn_file`` — ``{qid, tgn_id, mapping_type}`` for staged places with a
        P1667 statement (place#270, place#259).
    """
    place_count = 0
    processed = 0
    skipped = 0
    geoshape_count = 0
    p1014_count = 0
    tgn_count = 0
    errors = 0
    relation_counts = {}

    print("Starting Wikidata processing (OPTIMIZED with orjson)...")
    print(f"Saving geoshape references to: {geoshape_refs_file}")
    print(f"Saving P1014 (AAT) crosswalk to: {p1014_file}")

    os.makedirs(os.path.dirname(geoshape_refs_file), exist_ok=True)
    os.makedirs(os.path.dirname(p1014_file), exist_ok=True)

    print(f"Saving P1667 (TGN) statements to: {tgn_file}")
    os.makedirs(os.path.dirname(tgn_file), exist_ok=True)

    with open(geoshape_refs_file, 'wb') as refs_f, \
            open(p1014_file, 'wb') as p1014_f, \
            open(tgn_file, 'wb') as tgn_f:
        for entity in stream_wikidata_fast(file_path):
            processed += 1

            if processed % 100000 == 0:
                sys.stdout.write(
                    f"\rProcessed {processed:,} entities... "
                    f"(places: {place_count:,}, geoshapes: {geoshape_count:,}, "
                    f"p1014: {p1014_count:,}, skipped: {skipped:,})")
                sys.stdout.flush()

            # AAT crosswalk side-output — BEFORE the place filter, since the
            # type-concept entities that carry P1014 are non-geographic and get
            # dropped by create_place_doc_fast.
            try:
                qid_e = entity.get('id')
                if qid_e:
                    for aat_id in extract_p1014_ids(entity.get('claims', {})):
                        p1014_f.write(orjson.dumps({'qid': qid_e, 'aat_id': aat_id}) + b'\n')
                        p1014_count += 1
            except Exception:
                pass

            try:
                entity_bytes = orjson.dumps(entity)
                place_doc, geoshape_ref = create_place_doc_fast(entity, entity_bytes)

                if not place_doc:
                    skipped += 1
                    continue

                qid = entity['id']
                if geoshape_ref:
                    ref_doc = {'qid': qid, 'geoshape_ref': geoshape_ref}
                    refs_f.write(orjson.dumps(ref_doc) + b'\n')
                    geoshape_count += 1

                write_staged_place_doc("wd", place_doc)
                place_count += 1

                for row in extract_tgn_rows(qid, entity.get('claims', {})):
                    tgn_f.write(orjson.dumps(row) + b'\n')
                    tgn_count += 1
                for rel in place_doc.get('relations', ()):
                    ns = rel['related_place_id'].split(':', 1)[0]
                    relation_counts[ns] = relation_counts.get(ns, 0) + 1

            except OSError:
                raise  # disk or filesystem trouble: stop, don't skip past it
            except Exception:
                skipped += 1
                errors += 1
                if errors <= 5:
                    traceback.print_exc()
                if errors > MAX_ENTITY_ERRORS:
                    raise RuntimeError(
                        f"more than {MAX_ENTITY_ERRORS} entities raised; aborting")
                continue

    print(f"\n\nStaging complete!")
    print(f"Total entities processed: {processed:,}")
    print(f"Places staged: {place_count:,}")
    print(f"Geoshape references saved: {geoshape_count:,}")
    print(f"P1014 (AAT) crosswalk rows saved: {p1014_count:,}")
    print(f"Identity relations by namespace: {relation_counts}")
    print(f"P1667 (TGN) rows saved: {tgn_count:,}")
    print(f"Skipped (non-geographic or unreadable): {skipped:,}")
    print(f"  of which raised an error: {errors:,}")


if __name__ == "__main__":
    WIKIDATA_FILE = WIKIDATA_DUMP_FILE

    print(f"Starting to stage Wikidata from {WIKIDATA_FILE}")
    print(f"Saving geoshape references to: {GEOSHAPE_REFS_FILE}")
    print(f"Saving P1014 (AAT) crosswalk to: {WIKIDATA_P1014_FILE}\n")

    stage_wikidata(WIKIDATA_FILE, GEOSHAPE_REFS_FILE, WIKIDATA_P1014_FILE)
