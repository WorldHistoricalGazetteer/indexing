# processing/pleiades-places.py

"""
Stage Pleiades places data to ``{STAGED_BASE_DIR}/pl/extract/places.jsonl``
using memory-efficient streaming via ijson.
"""

import gzip
import ijson
from processing.helpers import (
    enrich_geometry,
    compute_h3_fields,
    select_h3_cover_geometry,
    write_staged_place_doc,
)
from processing.settings import DATA_DIR
from processing.temporal import attested_window, to_astronomical

NAMESPACE = "pl"


def extract_geometries(pleiades_record):
    """
    Extract all geometries from Pleiades locations array with temporal attestations.
    Returns: list of geometry objects with optional timespans
    """
    place_id = f"pl:{pleiades_record['id']}"
    geometries = []

    locations = pleiades_record.get('locations', [])

    # Keys are numbered by position in `geometries` (which becomes
    # geometry_index), not by position in the source: skipped locations
    # otherwise leave the stored shape under a key nothing looks up.
    for loc in locations:
        geometry = loc.get('geometry')
        if not geometry:
            continue

        # Drop Polygon / MultiPolygon entries: in Pleiades these are almost
        # entirely Barrington-Atlas 1°×1° representative bboxes (~3,860 of
        # ~4,372 polygon docs) plus a long tail of "Undetermined location"
        # gestures. The few real ones (fort walls, archaeological outlines)
        # are sub-tile at the zoom levels we render, so the visual loss is
        # negligible compared with the noise removed.
        if geometry.get('type') in ('Polygon', 'MultiPolygon'):
            continue

        # Add temporal attestations if present
        # Pleiades has start/end directly on location
        # Pleiades location start/end is the range across which the location
        # is ATTESTED by the sources, not a birth/death of the place: the
        # place is attested somewhere within it (place#164). Encoding it as
        # start.in/end.in claimed the place was alive across the whole span
        # and dead outside it.
        # Pleiades numbers years historically (-30 is 30 BC): place#369.
        timespans = attested_window(to_astronomical(loc.get('start')),
                                    to_astronomical(loc.get('end'))) or None

        geom_entry = enrich_geometry(geometry, timespans=timespans,
                                     geom_key=f"{place_id}_{len(geometries)}")
        if geom_entry:
            geometries.append(geom_entry)

    # Fallback to reprPoint if no locations
    if not geometries and pleiades_record.get('reprPoint'):
        coords = pleiades_record['reprPoint']
        geom_entry = enrich_geometry({'type': 'Point', 'coordinates': coords},
                                     geom_key=f"{place_id}_0")
        if geom_entry:
            geometries.append(geom_entry)

    return geometries


def extract_toponyms(pleiades_record):
    """Extract name data with temporal scoping using timespans array."""
    toponyms = []
    seen_lsts = set()

    for name_obj in pleiades_record.get('names', []):
        romanized = name_obj.get('romanized', '')
        attested = name_obj.get('attested', '')

        name_str = attested if attested else romanized
        if not name_str:
            continue

        # Split comma-separated names
        names = [n.strip() for n in name_str.split(',') if n.strip()]

        for name in names:
            lang = name_obj.get('language', 'und') or 'und'
            toponym_id = f"{name}@{lang}"

            if toponym_id in seen_lsts:
                continue

            seen_lsts.add(toponym_id)

            toponym_entry = {'toponym_id': toponym_id}

            # Add temporal information as timespans array
            start = to_astronomical(name_obj.get('start'))
            end = to_astronomical(name_obj.get('end'))
            if start is not None or end is not None:
                timespan = {}
                if start is not None:
                    timespan['start'] = {'in': start}
                if end is not None:
                    timespan['end'] = {'in': end}
                toponym_entry['timespans'] = [timespan]

            toponyms.append(toponym_entry)

    # Where a name has an original-script form, its Latin spelling is a name
    # too: "Empourios" beside "Εμπουρειός" (place#389).
    held = {t['toponym_id'].rpartition('@')[0].casefold() for t in toponyms}
    for name_obj in pleiades_record.get('names', []):
        if not name_obj.get('attested'):
            continue
        lang = name_obj.get('language', 'und') or 'und'
        for name in (n.strip() for n in (name_obj.get('romanized') or '').split(',')):
            if not name or name.casefold() in held:
                continue
            held.add(name.casefold())
            entry = {'toponym_id': f"{name}@{lang if lang == 'und' or 'Latn' in lang else lang + '-Latn'}"}
            timespan = {}
            if name_obj.get('start') is not None:
                timespan['start'] = {'in': to_astronomical(name_obj['start'])}
            if name_obj.get('end') is not None:
                timespan['end'] = {'in': to_astronomical(name_obj['end'])}
            if timespan:
                entry['timespans'] = [timespan]
            toponyms.append(entry)

    return toponyms


def title_toponyms(title, toponyms):
    """The record's title, and each side of a "/" in it, as names it does not
    already have. A place is looked for by its title (place#389)."""
    title = (title or '').strip()
    if not title or title.lower().startswith('untitled'):
        return []
    held = {t['toponym_id'].rpartition('@')[0].casefold() for t in toponyms}
    out = []
    for name in [title] + [p.strip() for p in title.split('/')]:
        if name and name.casefold() not in held:
            held.add(name.casefold())
            out.append({'toponym_id': f"{name}@und"})
    return out


def extract_place_types(pleiades_record):
    """Extract place types."""
    types = []

    for place_type in pleiades_record.get('placeTypes', []):
        if place_type:
            types.append({
                'identifier': place_type,
                'label': 'pleiades',
                'sourceLabel': place_type
            })

    return types if types else None


def create_place_doc(pleiades_record):
    """
    Create a place document from a Pleiades record.

    Uses new schema:
    - geometries: array of {geom, repr_point, timespans[]} for temporal geometries
    - toponyms with timespans array
    - relations with timespans array

    Returns: place_doc dict or None
    """
    place_id = f"pl:{pleiades_record['id']}"

    # Extract toponyms with timespans array
    toponyms = extract_toponyms(pleiades_record)

    # The title is a name too. A record with neither a name nor a real title
    # cannot be searched for, and is skipped (place#389).
    toponyms += title_toponyms(pleiades_record.get('title'), toponyms)
    if not toponyms:
        return None

    # Extract all geometries with temporal attestations
    geometries = extract_geometries(pleiades_record)

    # Build document (geometry is optional)
    doc = {
        'place_id': place_id,
        'title': pleiades_record.get('title', ''),
        'toponyms': toponyms,
        'geometries': geometries
    }

    # Extract place types
    types = extract_place_types(pleiades_record)
    if types:
        doc['types'] = types

    # Extract connections with schema field names
    connections = pleiades_record.get('connectsWith', [])
    if connections:
        relations = []
        for conn_uri in connections:
            if '/places/' in conn_uri:
                conn_id = conn_uri.split('/places/')[-1]
                relations.append({
                    'relation_type': 'connectedTo',
                    'related_place_id': f"pl:{conn_id}",
                    'label': 'Pleiades Connection'
                    # Note: Pleiades connections don't have temporal data
                })
        if relations:
            doc['relations'] = relations

    # H3 spatial index from primary geometry
    primary = geometries[0] if geometries else None
    if primary and primary.get('repr_point'):
        rp = primary['repr_point']
        locs = pleiades_record.get('locations', [])
        raw_geom = locs[0].get('geometry') if locs else None
        if not raw_geom and pleiades_record.get('reprPoint'):
            raw_geom = {'type': 'Point', 'coordinates': pleiades_record['reprPoint']}
        h3_geom = select_h3_cover_geometry(primary, raw_geom)
        h3c, h3cover = compute_h3_fields(rp['lon'], rp['lat'], h3_geom)
        if h3c:
            primary['h3_centroid'] = h3c
            primary['h3_cover'] = h3cover

    return doc


def stage_pleiades_streaming(file_path):
    """Stream parse Pleiades JSON and write staged place docs."""
    from processing.geom_store import GeomStoreWriter, configure_module_writer
    from processing.settings import GEOM_STORE_STAGING_DIR

    place_count = 0
    skipped = 0

    print(f"Streaming Pleiades data from {file_path}")
    print("Using ijson for memory-efficient parsing...")

    with GeomStoreWriter(GEOM_STORE_STAGING_DIR, "pl") as gsw:
        configure_module_writer(gsw)
        try:
            is_gzipped = file_path.endswith('.gz')

            if is_gzipped:
                try:
                    file_obj = gzip.open(file_path, 'rb')
                    file_obj.read(100)
                    file_obj.seek(0)
                except gzip.BadGzipFile:
                    print("Warning: File has .gz extension but is not gzipped")
                    file_obj = open(file_path, 'rb')
            else:
                file_obj = open(file_path, 'rb')

            with file_obj:
                first_bytes = file_obj.read(1000)
                first_text = first_bytes.decode('utf-8', errors='ignore')
                is_graph = '@graph' in first_text

                file_obj.seek(0)

                if is_graph:
                    parser = ijson.items(file_obj, '@graph.item')
                    print("Detected JSON-LD format with @graph")
                else:
                    parser = ijson.items(file_obj, 'item')
                    print("Detected JSON array format")

                for i, record in enumerate(parser):
                    if (i + 1) % 1000 == 0:
                        print(f"\rProcessed {i + 1:,} records... (places: {place_count:,})", end='', flush=True)

                    try:
                        place_doc = create_place_doc(record)
                        if not place_doc:
                            skipped += 1
                            continue
                        write_staged_place_doc(namespace=NAMESPACE, doc=place_doc)
                        place_count += 1
                    except Exception as e:
                        print(f"\nError processing record {record.get('id', 'unknown')}: {e}")
                        skipped += 1
                        continue

        except ImportError:
            configure_module_writer(None)
            print("\nERROR: ijson library not installed")
            return stage_pleiades_standard(file_path)
        finally:
            configure_module_writer(None)

    print(f"\n\nStaging complete!")
    print(f"Places staged: {place_count:,}")
    print(f"Skipped (no name): {skipped:,}")
    print(f"Geometries in VAST store: {gsw.count:,}")


def stage_pleiades_standard(file_path):
    """Standard method - loads entire file into memory. Fallback only."""
    import json

    place_count = 0
    skipped = 0

    print(f"Loading Pleiades data from {file_path}")
    print("WARNING: Loading entire file into memory...")

    with gzip.open(file_path, 'rt', encoding='utf-8') as f:
        data = json.load(f)

    if isinstance(data, dict) and '@graph' in data:
        records = data['@graph']
    elif isinstance(data, list):
        records = data
    else:
        print("Unexpected Pleiades structure")
        return

    print(f"Found {len(records)} Pleiades records")

    for i, record in enumerate(records):
        if (i + 1) % 1000 == 0:
            print(f"\rProcessed {i + 1:,} records... (places: {place_count:,})", end='', flush=True)

        try:
            place_doc = create_place_doc(record)
            if not place_doc:
                skipped += 1
                continue
            write_staged_place_doc(namespace=NAMESPACE, doc=place_doc)
            place_count += 1
        except Exception as e:
            print(f"\nError processing record {record.get('id', 'unknown')}: {e}")
            skipped += 1
            continue

    print(f"\n\nStaging complete!")
    print(f"Places staged: {place_count:,}")
    print(f"Skipped (no name): {skipped:,}")


if __name__ == "__main__":
    # Where fetch_authorities writes. The old DATA_DIR/pleiades/ copy is a
    # July 2025 leftover: reading it silently dropped 967 places.
    PLEIADES_FILE = f"{DATA_DIR}/authorities/pl/pleiades-places-latest.json.gz"

    print(f"Starting to stage Pleiades from {PLEIADES_FILE}\n")

    stage_pleiades_streaming(PLEIADES_FILE)