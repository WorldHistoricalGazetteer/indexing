# types/aat_mapper.py

"""
Automated AAT mapping augmentation for WHG type vocabulary files.

Reads the JSON files in types/data/ and augments each value entry with
AAT (Art & Architecture Thesaurus) mappings using multiple strategies:

Subcommands:
    static     — Apply curated static mappings for OSM/OHM/GeoNames/Pleiades
    sparql     — Query AAT SPARQL endpoint for label matches
    wikidata   — Bridge Wikidata Q-items → AAT via P1014 (Getty AAT ID)
    validate   — Validate existing AAT IDs against the AAT vocabulary
    report     — Report mapping coverage statistics

Usage:
    python -m typesystem.aat_mapper static
    python -m typesystem.aat_mapper sparql
    python -m typesystem.aat_mapper wikidata
    python -m typesystem.aat_mapper validate
    python -m typesystem.aat_mapper report
"""

import json
import os
import sys
import tempfile
import time
from pathlib import Path
from urllib.request import urlopen, Request
from urllib.parse import urlencode, quote

from typesystem.aat_config import AAT_SPARQL_ENDPOINT, AAT_JSON_API

DATA_DIR = Path(__file__).parent / "data"


# ============================================================================
# I/O Helpers
# ============================================================================

def load_data_file(name):
    """Load a types/data/*.json file."""
    path = DATA_DIR / name
    with open(path) as f:
        return json.load(f)


def save_data_file(name, data):
    """Write a types/data/*.json file (atomic: write to temp, then rename)."""
    path = DATA_DIR / name
    fd, tmp_path = tempfile.mkstemp(dir=DATA_DIR, suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        os.replace(tmp_path, path)
    except BaseException:
        os.unlink(tmp_path)
        raise
    print(f"  Saved {path}")


def iter_values(data, namespace):
    """
    Yield (key_path, entry) tuples for all value entries in a data file.
    Handles the different structures of each namespace's JSON.
    """
    if namespace in ("osm", "ohm"):
        # Keyed by tag key (place, natural, etc.) → .values[]
        for tag_key, tag_data in data.items():
            if tag_key.startswith("_"):
                continue
            if not isinstance(tag_data, dict):
                continue
            for entry in tag_data.get("values", []):
                yield f"{tag_key}={entry.get('value', '')}", entry

    elif namespace == "geonames":
        # Keyed by feature class (A, H, P, etc.) → .values[]
        for fclass, fclass_data in data.items():
            if not isinstance(fclass_data, dict):
                continue
            for entry in fclass_data.get("values", []):
                yield f"{fclass}.{entry.get('value', '')}", entry

    elif namespace == "wikidata":
        for entry in data.get("values", []):
            yield entry.get("value", ""), entry

    elif namespace == "pleiades":
        for entry in data.get("values", []):
            yield entry.get("value", ""), entry
        for entry in data.get("deprecated", []):
            yield entry.get("value", ""), entry


def set_aat_mapping(entry, aat_id, aat_term, confidence, source):
    """Set the AAT mapping on a value entry."""
    entry["aat_mapping"] = {
        "aat_id": aat_id,
        "aat_term": aat_term,
        "confidence": confidence,
        "source": source,
    }


# ============================================================================
# SPARQL Helper
# ============================================================================

def sparql_query(query, timeout=60):
    """Execute a SPARQL query against the AAT endpoint. Returns parsed JSON."""
    params = urlencode({"query": query, "format": "json"})
    url = f"{AAT_SPARQL_ENDPOINT}?{params}"
    req = Request(url, headers={
        "User-Agent": "WHG-indexing/1.0 (whgazetteer.org)",
        "Accept": "application/sparql-results+json",
    })
    with urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def sparql_label_search(label, limit=10):
    """
    Search AAT for concepts matching a label string.
    Returns list of (aat_id, term, score_hint) tuples.
    """
    # Use lucene full-text search via the GVP ontology
    query = f"""
    PREFIX gvp: <http://vocab.getty.edu/ontology#>
    PREFIX skos: <http://www.w3.org/2004/02/skos/core#>
    PREFIX luc: <http://www.ontotext.com/owlim/lucene#>
    PREFIX aat: <http://vocab.getty.edu/aat/>

    SELECT ?concept ?term ?scopeNote WHERE {{
      ?concept a gvp:Concept ;
               gvp:prefLabelGVP/gvp:term ?term .
      ?concept luc:term "{label}" .
      OPTIONAL {{
        ?concept skos:scopeNote/rdf:value ?scopeNote .
        FILTER(LANG(?scopeNote) = "en")
      }}
    }}
    LIMIT {limit}
    """
    try:
        result = sparql_query(query)
        matches = []
        for binding in result.get("results", {}).get("bindings", []):
            concept_uri = binding.get("concept", {}).get("value", "")
            term = binding.get("term", {}).get("value", "")
            if "/aat/" in concept_uri:
                aat_id_str = concept_uri.split("/aat/")[-1]
                try:
                    aat_id = int(aat_id_str)
                    matches.append((aat_id, term))
                except ValueError:
                    pass
        return matches
    except Exception as e:
        print(f"    SPARQL query failed for '{label}': {e}")
        return []


def sparql_exact_match(label):
    """
    Search AAT for an exact preferred-label match.
    Returns (aat_id, term) or None.
    """
    escaped = label.replace('"', '\\"')
    query = f"""
    PREFIX gvp: <http://vocab.getty.edu/ontology#>
    PREFIX xl: <http://www.w3.org/2008/05/skos-xl#>

    SELECT ?concept ?term WHERE {{
      ?concept a gvp:Concept ;
               gvp:prefLabelGVP [xl:literalForm ?term] .
      FILTER(LCASE(STR(?term)) = "{escaped.lower()}")
    }}
    LIMIT 5
    """
    try:
        result = sparql_query(query)
        for binding in result.get("results", {}).get("bindings", []):
            concept_uri = binding.get("concept", {}).get("value", "")
            term = binding.get("term", {}).get("value", "")
            if "/aat/" in concept_uri:
                aat_id_str = concept_uri.split("/aat/")[-1]
                try:
                    return int(aat_id_str), term
                except ValueError:
                    pass
    except Exception as e:
        print(f"    SPARQL exact match failed for '{label}': {e}")
    return None


# ============================================================================
# ES types-index lookups (replaces SPARQL for label resolution)
# ============================================================================

ES_TYPES_INDEX = "types"


def es_labels_by_ids(es, aat_ids):
    """
    Batch-fetch preferred labels for a collection of AAT IDs from the local
    ES types index.  Returns dict: aat_id (int) → label (str).
    """
    if not aat_ids:
        return {}
    docs = [{"_index": ES_TYPES_INDEX, "_id": f"aat:{aid}"} for aid in aat_ids]
    resp = es.mget(docs=docs, source_includes=["term"])
    labels = {}
    for doc in resp.get("docs", []):
        if doc.get("found"):
            aid = doc["_source"].get("aat_id") or int(doc["_id"].split(":")[1])
            labels[aid] = doc["_source"].get("term", "")
    return labels


def es_label_search(es, label, limit=5):
    """
    Search the local ES types index for AAT concepts matching a label string.

    Two-phase:
      1. Exact match on term.keyword (case-sensitive but fast)
      2. Folded match on term.folded (lowercase + asciifolding)

    Returns list of (aat_id, term, confidence) tuples.
    """
    results = []

    # Phase 1: exact keyword match
    resp = es.search(
        index=ES_TYPES_INDEX,
        size=limit,
        query={"term": {"term.keyword": label}},
        source=["aat_id", "term"],
    )
    for hit in resp["hits"]["hits"]:
        src = hit["_source"]
        results.append((src["aat_id"], src["term"], "es_exact"))

    if results:
        return results

    # Phase 2: folded text match (case-insensitive, asciifolding)
    resp = es.search(
        index=ES_TYPES_INDEX,
        size=limit,
        query={"match": {"term.folded": {"query": label, "operator": "and"}}},
        source=["aat_id", "term"],
    )
    for hit in resp["hits"]["hits"]:
        src = hit["_source"]
        results.append((src["aat_id"], src["term"], "es_fuzzy"))

    return results


# ============================================================================
# Wikidata → AAT bridge
# ============================================================================

def load_p1014_crosswalk(path, wanted_qids):
    """Load the Wikidata → AAT (P1014) crosswalk for a set of Q-items.

    Reads the JSONL crosswalk (``{"qid": "Q515", "aat_id": "300008389"}``)
    produced by ``typesystem.extract_wikidata_p1014`` — either as a side-output
    of the place-ingest dump scan or a standalone scan — and returns
    ``{qid: aat_id (int)}`` restricted to ``wanted_qids`` (first value wins).

    This replaces the retired WDQS/SPARQL P1014 lookup (rate-limited /
    outage-prone); the crosswalk is derived offline from the Wikidata dump we
    already ingest.
    """
    wanted = set(wanted_qids)
    result = {}
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
                qid = row["qid"]
                if qid in wanted and qid not in result:
                    result[qid] = int(row["aat_id"])
            except (ValueError, KeyError, TypeError):
                continue
    return result


# ============================================================================
# Static mappings — curated lookup tables
# ============================================================================

# OSM/OHM: sourceLabel → (aat_id, aat_term)
# These are authoritative hand-curated mappings.
OSM_OHM_STATIC_MAPPINGS = {
    'place=hamlet': (300008369, 'hamlets'),
    'place=village': (300008372, 'villages'),
    'place=isolated_dwelling': (300005425, 'dwellings'),
    'place=islet': (300386852, 'islets'),
    'place=neighbourhood': (300000745, 'neighborhoods'),
    'place=plot': (300000837, 'lots (land)'),
    'place=farm': (300000206, 'farms'),
    'place=suburb': (300000745, 'neighborhoods'),
    'place=quarter': (300000745, 'neighborhoods'),
    'place=town': (300008375, 'towns'),
    'place=square': (300008304, 'squares (open spaces)'),
    'place=island': (300008791, 'islands (landforms)'),
    'place=municipality': (300265612, 'municipalities'),
    'place=city': (300008389, 'cities'),
    'place=county': (300000771, 'counties'),
    'place=civil_parish': (300387092, 'parishes'),
    'place=region': (300182722, 'regions (geographic)'),
    'place=archipelago': (300386854, 'archipelagos'),
    'place=state': (300000776, 'states (political divisions)'),
    'place=borough': (300000778, 'boroughs'),
    'place=country': (300128207, 'nations'),
    'place=sea': (300008694, 'seas'),
    'place=continent': (300128176, 'continents'),
    'place=ocean': (300008687, 'oceans (marine bodies of water)'),
    'natural=water': (300266059, 'bodies of water (natural)'),
    'natural=wood': (300008863, 'forests (cultural landscapes)'),
    'natural=scrub': (300386891, 'scrublands'),
    'natural=wetland': (300008899, 'wetlands'),
    'natural=peak': (300008798, 'peaks (landforms)'),
    'natural=cliff': (300008749, 'cliffs (landforms)'),
    'natural=heath': (300132294, 'natural landscapes'),
    'natural=sand': (300008750, 'dunes'),
    'natural=spring': (300008697, 'springs (bodies of water)'),
    'natural=ridge': (300266640, 'ridges (landforms)'),
    'natural=beach': (300008816, 'beaches'),
    'natural=reef': (300008808, 'reefs'),
    'natural=glacier': (300008835, 'glaciers (bodies of water)'),
    'natural=bay': (300132316, 'bays (bodies of water)'),
    'natural=saddle': (300386884, 'saddles (landforms)'),
    'natural=cave_entrance': (300008746, 'caves'),
    'natural=valley': (300008761, 'valleys (landforms)'),
    'natural=cape': (300008850, 'capes (landforms)'),
    'natural=volcano': (300132325, 'volcanoes'),
    'natural=strait': (300266559, 'straits'),
    'natural=hot_spring': (300312197, 'hot springs'),
    'natural=peninsula': (300008804, 'peninsulas'),
    'water=pond': (300008688, 'ponds (water)'),
    'water=lake': (300008680, 'lakes (bodies of water)'),
    'water=reservoir': (300006191, 'reservoirs (water distribution structures)'),
    'water=river': (300008707, 'rivers'),
    'water=canal': (300006075, 'canals (waterways)'),
    'water=stream': (300008699, 'streams'),
    'water=oxbow': (300008707, 'rivers'),
    'water=ditch': (300006178, 'ditches'),
    'water=lagoon': (300008679, 'lagoons (bodies of water)'),
    'water=moat': (300003716, 'moats'),
    'water=harbour': (300008678, 'harbors'),
    'waterway=stream': (300008699, 'streams'),
    'waterway=ditch': (300006178, 'ditches'),
    'waterway=river': (300008707, 'rivers'),
    'waterway=canal': (300006075, 'canals (waterways)'),
    'waterway=dam': (300006084, 'dams (hydraulic structures)'),
    'waterway=waterfall': (300008736, 'waterfalls (natural bodies of water)'),
    'waterway=dock': (300120801, 'docks (waterfront spaces)'),
    'historic=memorial': (300006956, 'memorials (monuments)'),
    'historic=archaeological_site': (300000810, 'archaeological sites'),
    'historic=ruins': (300008057, 'ruins'),
    'historic=wayside_shrine': (300395577, 'wayside shrines'),
    'historic=boundary_stone': (300006962, 'boundary stones'),
    'historic=building': (300004792, 'buildings (structures)'),
    'historic=tomb': (300005926, 'tombs'),
    'historic=monument': (300006958, 'monuments'),
    'historic=castle': (300006891, 'castles (fortifications)'),
    'historic=manor': (300005579, 'manor houses'),
    'historic=mine': (300000390, 'mines (extracting complexes)'),
    'historic=church': (300007466, 'churches (buildings)'),
    'historic=fort': (300006909, 'forts'),
    'historic=city_gate': (300005080, 'city gates'),
    'historic=milestone': (300006973, 'milestones'),
    'historic=wreck': (300188746, 'shipwrecks'),
    'historic=monastery': (300443474, 'monasteries (institutions)'),
    'historic=farm': (300000206, 'farms'),
    'historic=bridge': (300007836, 'bridges (built works)'),
    'historic=tower': (300004847, 'towers (single built works)'),
    'historic=battlefield': (300000835, 'battlefields'),
    'historic=cemetery': (300266755, 'cemeteries'),
    'historic=palace': (300005734, 'palaces (official residences)'),
    'historic=temple': (300007595, 'temples (buildings)'),
    'historic=aqueduct': (300006165, 'aqueducts'),
    'historic=lighthouse': (300007741, 'lighthouses'),
    'boundary=administrative': (300261086, 'political administrative bodies'),
    'boundary=protected_area': (300386975, 'protected areas'),
    'boundary=historic': (300261086, 'political administrative bodies'),
    'boundary=national_park': (300008189, 'national parks'),
    'landuse=farmland': (300008631, 'agricultural land'),
    'landuse=residential': (300000742, 'residential districts'),
    'landuse=forest': (300008863, 'forests (cultural landscapes)'),
    'landuse=meadow': (300008876, 'meadows'),
    'landuse=orchard': (300008890, 'orchards'),
    'landuse=industrial': (300000739, 'industrial districts'),
    'landuse=vineyard': (300000206, 'farms'),
    'landuse=cemetery': (300266755, 'cemeteries'),
    'landuse=commercial': (300000725, 'business districts'),
    'landuse=quarry': (300000390, 'mines (extracting complexes)'),
    'landuse=reservoir': (300006191, 'reservoirs (water distribution structures)'),
    'landuse=recreation_ground': (300008072, 'open spaces'),
    'landuse=military': (300164060, 'military installations'),
    'landuse=port': (300120801, 'docks (waterfront spaces)'),
    'landuse=harbour': (300008678, 'harbors'),
    'amenity=place_of_worship': (300007391, 'religious buildings'),
    'amenity=school': (300006495, 'schools (buildings)'),
    'amenity=hospital': (300006676, 'hospitals (buildings for health facility)'),
    'amenity=fountain': (300006179, 'fountains'),
    'amenity=townhall': (300006063, 'town halls'),
    'amenity=grave_yard': (300000360, 'graveyards'),
    'amenity=library': (300312241, 'libraries (institutions)'),
    'amenity=marketplace': (300000250, 'marketplaces'),
    'amenity=college': (300006610, 'colleges (building complexes)'),
    'amenity=university': (300006617, 'universities (building complexes)'),
    'amenity=theatre': (300007117, 'theaters (buildings)'),
    'amenity=courthouse': (300005969, 'courthouses'),
    'amenity=monastery': (300000641, 'monasteries (built complexes)'),
    'amenity=prison': (300006460, 'prisons (buildings)'),
    'tourism=hotel': (300007166, 'hotels (built public accommodations)'),
    'tourism=attraction': (300006958, 'monuments'),
    'tourism=museum': (300005768, 'museums (buildings)'),
    'tourism=gallery': (300444151, 'galleries (buildings)'),
    'tourism=zoo': (300312333, 'zoos (institutions)'),
    'tourism=castle': (300006891, 'castles (fortifications)'),
    'leisure=garden': (300008090, 'gardens (open spaces)'),
    'leisure=park': (300008072, 'open spaces'),
    'leisure=nature_reserve': (300008189, 'national parks'),
    'leisure=stadium': (300007271, 'stadiums'),
    'leisure=marina': (300120824, 'marinas (water transportation complexes)'),
    'man_made=tower': (300004847, 'towers (single built works)'),
    'man_made=water_well': (300006207, 'wells (structures)'),
    'man_made=bridge': (300007836, 'bridges (built works)'),
    'man_made=works': (300006232, 'factories (structures)'),
    'man_made=water_tower': (300006204, 'water towers'),
    'man_made=pier': (300120801, 'docks (waterfront spaces)'),
    'man_made=dyke': (300170882, 'dikes'),
    'man_made=aqueduct': (300006165, 'aqueducts'),
    'man_made=windmill': (300006273, 'windmills'),
    'man_made=lighthouse': (300007741, 'lighthouses'),
    'man_made=watermill': (300006270, 'water mills'),
    'man_made=observatory': (300007680, 'observatories'),
    'military=barracks': (300005665, 'barracks'),
    'military=bunker': (300006940, 'bunkers'),
    'military=base': (300000455, 'military bases'),
    'military=airfield': (300000679, 'airfields'),
    'military=naval_base': (300000467, 'naval bases'),
    'building=school': (300006495, 'schools (buildings)'),
    'building=church': (300007466, 'churches (buildings)'),
    'building=university': (300006617, 'universities (building complexes)'),
    'building=hospital': (300006676, 'hospitals (buildings for health facility)'),
    'building=hotel': (300007166, 'hotels (built public accommodations)'),
    'building=chapel': (300004590, 'chapels (rooms or structures)'),
    'building=mosque': (300007544, 'mosques (buildings)'),
    'building=government': (300005993, 'government office buildings'),
    'building=temple': (300007595, 'temples (buildings)'),
    'building=stadium': (300007271, 'stadiums'),
    'building=tomb': (300005926, 'tombs'),
    'building=tower': (300004847, 'towers (single built works)'),
    'building=shrine': (300007558, 'shrines (structures)'),
    'building=military': (300000455, 'military bases'),
    'building=castle': (300006891, 'castles (fortifications)'),
    'building=monastery': (300000641, 'monasteries (built complexes)'),
    'building=cathedral': (300007501, 'cathedrals (works by context)'),
    'building=museum': (300005768, 'museums (buildings)'),
    'building=barracks': (300005665, 'barracks'),
    'building=prison': (300343479, 'prisons (institutions)'),
    'building=water_tower': (300006204, 'water towers'),
    'building=library': (300006824, 'libraries (buildings)'),
    'building=synagogue': (300007590, 'synagogues (buildings)'),
    'building=train_station': (300007783, 'railroad stations'),
    'building=theatre': (300007117, 'theaters (buildings)'),
    'building=pagoda': (300004829, 'pagodas (buildings)'),
    'building=palace': (300005734, 'palaces (official residences)'),
    'aeroway=aerodrome': (300000681, 'airports'),
    'railway=station': (300007783, 'railroad stations'),
    'railway=halt': (300007783, 'railroad stations'),
    'natural=hill': (300008777, 'hills (landforms)'),
    'natural=grassland': (300008874, 'grasslands'),
    'natural=rock': (300404733, 'rocks (landforms)'),
    'natural=dune': (300008750, 'dunes'),
    'natural=slope': (300132356, 'slopes (landforms)'),
    'natural=arch': (300386837, 'natural arches'),
    'natural=plateau': (300132339, 'plateaus (landforms)'),
    'amenity=post_office': (300006036, 'post offices'),
    'building=house': (300005433, 'houses'),
    'historic=house': (300005433, 'houses'),
    'amenity=restaurant': (300005182, 'restaurants'),
    'amenity=bank': (300005214, 'banks (buildings)'),
    'amenity=fire_station': (300006044, 'fire stations'),
    'amenity=cinema': (300007135, 'motion picture theaters'),
    'amenity=cafe': (300005176, 'cafés (restaurants)'),
    'amenity=bar': (300005158, 'bars (commercial buildings)'),
    'building=yes': (300004792, 'buildings (structures)'),
    'place=locality': (300387575, 'areas (geography)'),
}

# GeoNames: sourceLabel (e.g. "P.PPL") → (aat_id, aat_term)
GEONAMES_STATIC_MAPPINGS = {
    'P.PPL': (300008347, 'inhabited places'),
    'P.PPLA': (300387264, 'administrative centres'),
    'P.PPLA2': (300387264, 'administrative centres'),
    'P.PPLA3': (300387264, 'administrative centres'),
    'P.PPLA4': (300387264, 'administrative centres'),
    'P.PPLA5': (300387264, 'administrative centres'),
    'P.PPLC': (300387219, 'national capitals'),
    'P.PPLL': (300008347, 'inhabited places'),
    'P.PPLR': (300387272, 'religious centers'),
    'P.PPLS': (300008347, 'inhabited places'),
    'P.PPLX': (300000745, 'neighborhoods'),
    'A.ADM1': (300387064, 'first level subdivisions (political entities)'),
    'A.ADM2': (300387145, 'second level subdivisions (political entities)'),
    'A.ADM3': (300387198, 'third level subdivisions (political entities)'),
    'A.ADM4': (300387199, 'fourth level subdivisions (political entities)'),
    'A.ADM5': (300443857, 'fifth level subdivisions'),
    'A.ADMD': (300232418, 'divisions (political administrative bodies)'),
    'A.PCLI': (300387053, 'independent political entities'),
    'A.PCLD': (300387048, 'dependent political entities'),
    'A.PCLIX': (300387047, 'political entities'),
    'A.PCLF': (300387049, 'freely associated states'),
    'A.PCLS': (300387052, 'semi-independent political entities'),
    'A.TERR': (300135982, 'territories'),
    'H.STM': (300008699, 'streams'),
    'H.STMS': (300008699, 'streams'),
    'H.LK': (300008680, 'lakes (bodies of water)'),
    'H.LKS': (300008680, 'lakes (bodies of water)'),
    'H.RSV': (300006191, 'reservoirs (water distribution structures)'),
    'H.SPNG': (300008697, 'springs (bodies of water)'),
    'H.BAY': (300132316, 'bays (bodies of water)'),
    'H.OCN': (300008687, 'oceans (marine bodies of water)'),
    'H.SEA': (300008694, 'seas'),
    'H.CHNL': (300387028, 'lake channels'),
    'H.FLLS': (300008736, 'waterfalls (natural bodies of water)'),
    'H.STRT': (300266559, 'straits'),
    'T.MT': (300008795, 'mountains (landforms)'),
    'T.MTS': (300008795, 'mountains (landforms)'),
    'T.PK': (300008798, 'peaks (landforms)'),
    'T.VLC': (300132325, 'volcanoes'),
    'T.ISL': (300008791, 'islands (landforms)'),
    'T.ISLS': (300008791, 'islands (landforms)'),
    'T.PEN': (300008804, 'peninsulas'),
    'T.CAPE': (300008850, 'capes (landforms)'),
    'T.CLF': (300008749, 'cliffs (landforms)'),
    'T.VAL': (300008761, 'valleys (landforms)'),
    'T.PLN': (300008805, 'plains (landforms)'),
    'T.PLAT': (300132339, 'plateaus (landforms)'),
    'T.BCH': (300008816, 'beaches'),
    'T.DSRT': (300008916, 'deserts'),
    'T.GRGE': (300008767, 'gorges (landforms)'),
    'S.CH': (300007466, 'churches (buildings)'),
    'S.CSTL': (300006891, 'castles (fortifications)'),
    'S.FT': (300006909, 'forts'),
    'S.TMPL': (300007595, 'temples (buildings)'),
    'S.LIBR': (300006824, 'libraries (buildings)'),
    'S.MUS': (300005768, 'museums (buildings)'),
    'S.HSP': (300006676, 'hospitals (buildings for health facility)'),
    'S.SCH': (300006495, 'schools (buildings)'),
    'S.UNIV': (300006617, 'universities (building complexes)'),
    'S.LTHSE': (300007741, 'lighthouses'),
    'S.BDG': (300007836, 'bridges (built works)'),
    'S.RSTN': (300007783, 'railroad stations'),
    'S.AIRP': (300000681, 'airports'),
    'S.CMTY': (300266755, 'cemeteries'),
    'S.MN': (300000390, 'mines (extracting complexes)'),
    'S.DAM': (300006084, 'dams (hydraulic structures)'),
    'L.PRK': (300008187, 'parks (public recreation areas)'),
    'L.RESN': (300008178, 'nature reserves'),
    'L.RESW': (300008181, 'wildlife refuges'),
    'L.AREA': (300387575, 'areas (geography)'),
    'L.RGN': (300387346, 'general regions'),
    'L.CONT': (300128176, 'continents'),
    'R.RD': (300008217, 'roads'),
    'R.RR': (300008591, 'railroads (infrastructure)'),
    'U.RDGU': (300387581, 'undersea landforms'),
    'U.TRNU': (300387581, 'undersea landforms'),
    'V.FRST': (300008863, 'forests (cultural landscapes)'),
    'T.HLL': (300008777, 'hills (landforms)'),
    'S.FRM': (300000206, 'farms'),
    'H.STMI': (300266554, 'intermittent watercourses'),
    'S.HTL': (300007166, 'hotels (built public accommodations)'),
    'L.LCTY': (300387575, 'areas (geography)'),
    'S.BLDG': (300004792, 'buildings (structures)'),
    'T.PT': (300386846, 'points (landforms)'),
    'H.WLL': (300006207, 'wells (structures)'),
    'H.PND': (300008688, 'ponds (water)'),
    'H.WAD': (300379998, 'wadis'),
    'H.MRSH': (300008903, 'marshes'),
    'H.SWMP': (300008905, 'swamps'),
    'P.PPLQ': (300443856, 'former inhabited places'),
    'S.PO': (300006036, 'post offices'),
    'L.FLD': (300343519, 'fields (land)'),
    'H.CNL': (300006075, 'canals (waterways)'),
    'S.HMSD': (300000291, 'homesteads'),
    'T.RDGE': (300266640, 'ridges (landforms)'),
    'H.COVE': (300132317, 'coves (bodies of water)'),
    'T.PASS': (300259572, 'passes (landforms)'),
    'S.HSE': (300005433, 'houses'),
    'S.MSTY': (300000641, 'monasteries (built complexes)'),
    'S.CMP': (300000517, 'camps (recreation areas)'),
    'A.ADM5H': (300387179, 'former administrative divisions'),
    'H.RVN': (300008773, 'ravines'),
    'H.INLT': (300185707, 'inlets'),
    'T.RK': (300404733, 'rocks (landforms)'),
    'S.TOWR': (300004847, 'towers (single built works)'),
    'S.SHRN': (300007558, 'shrines (structures)'),
    'T.HLLS': (300008777, 'hills (landforms)'),
    'S.BUSTP': (300003837, 'bus stops'),
    'H.RSVT': (300006203, 'water tanks'),
    'P.PPLF': (300404010, 'farm villages'),
    'S.EST': (300387502, 'estates (commercial agricultural holding)'),
    'S.RUIN': (300008057, 'ruins'),
    'S.MALL': (300005270, 'shopping malls'),
    'S.TRIG': (300387033, 'triangulation stations'),
    'H.RSVI': (300006191, 'reservoirs (water distribution structures)'),
    'S.RNCH': (300000241, 'ranches (agricultural complexes)'),
    'T.ISLET': (300386852, 'islets'),
    'R.RDJCT': (300003871, 'intersections'),
    'T.SLP': (300132356, 'slopes (landforms)'),
    'L.RESF': (300008865, 'forest reserves'),
    'R.ST': (300008247, 'streets'),
    'T.DPR': (300386860, 'depressions (landforms)'),
    'L.GRAZ': (300386990, 'grazing areas'),
    'T.SPUR': (300387002, 'spurs (landforms)'),
    'S.AIRF': (300000679, 'airfields'),
    'S.HSPC': (300006665, 'clinics (buildings, medical)'),
    'R.TRL': (300000626, 'trails (recreation areas)'),
    'H.RPDS': (300008739, 'rapids'),
    'S.MSQE': (300007544, 'mosques (buildings)'),
    'S.TMB': (300005926, 'tombs'),
    'V.CULT': (300008631, 'agricultural land'),
    'T.HDLD': (300387499, 'headlands'),
    'H.CHN': (300008713, 'channels (water bodies)'),
    'H.RF': (300008808, 'reefs'),
    'L.RES': (300403956, 'reserves'),
    'S.FRMT': (300000206, 'farms'),
    'S.RSTP': (300007783, 'railroad stations'),
    'T.DUNE': (300008750, 'dunes'),
    'H.SHOL': (300387036, 'shoals (landforms)'),
    'S.RECG': (300000586, 'golf courses'),
    'T.GAP': (300386834, 'gaps'),
    'H.WTRH': (300387029, 'waterholes'),
    'H.GLCR': (300008835, 'glaciers (bodies of water)'),
    'H.LKI': (300387086, 'intermittent lakes'),
    'S.HUT': (300004824, 'huts (houses)'),
    'S.ADMF': (300435537, 'headquarters (administrative settlement)'),
    'A.ADM4H': (300387179, 'former administrative divisions'),
    'T.MESA': (300008811, 'mesas (landforms)'),
    'T.RKS': (300404733, 'rocks (landforms)'),
    'U.SHSU': (300387036, 'shoals (landforms)'),
    'H.STMC': (300008699, 'streams'),
    'S.HSTS': (300000809, 'sites (locations)'),
    'H.HBR': (300008678, 'harbors'),
    'H.PNDI': (300387019, 'intermittent bodies of water'),
    'S.RSRT': (300000547, 'resorts'),
    'S.ANS': (300000810, 'archaeological sites'),
    'L.CLG': (300386890, 'clearings (landforms)'),
    'V.GROVE': (300404741, 'woodland areas'),
    'L.TRB': (300387323, 'tribal areas'),
    'T.BAR': (300386885, 'bars (landforms)'),
    'L.OILF': (300000401, 'oil fields'),
    'S.SQR': (300008304, 'squares (open spaces)'),
    'S.AIRH': (300000686, 'heliports (airports)'),
    'S.MFG': (300006232, 'factories (structures)'),
    'H.MOOR': (300386886, 'moors (landforms)'),
    'H.CHNM': (300387026, 'marine channels'),
    'H.STMX': (300387032, 'sections of watercourses'),
    'T.CNYN': (300008763, 'canyons'),
    'S.AIRQ': (300404093, 'abandoned airfields'),
    'S.FRMQ': (300008633, 'abandoned farms'),
    'H.STMB': (300387050, 'bends (streams)'),
    'H.STMD': (300387055, 'distributaries (streams)'),
    'S.CTRR': (300387272, 'religious centers'),
    'S.RSD': (300000690, 'railroad yards'),
    'L.INDS': (300000739, 'industrial districts'),
    'H.DTCH': (300006178, 'ditches'),
    'S.MNMT': (300006958, 'monuments'),
    'S.CAVE': (300008746, 'caves'),
    'H.LGN': (300008679, 'lagoons (bodies of water)'),
    'H.OVF': (300266059, 'bodies of water (natural)'),
    'S.PS': (300000414, 'power plants (complexes)'),
    'H.POOL': (300008692, 'pools (bodies of water)'),
    'L.PRT': (300120599, 'ports (settlements)'),
    'S.SCHC': (300006610, 'colleges (building complexes)'),
    'S.HSEC': (300005567, 'country houses'),
    'V.MDW': (300008876, 'meadows'),
    'A.ADM3H': (300387179, 'former administrative divisions'),
    'S.LDNG': (300007928, 'landings (marine structures)'),
    'S.STDM': (300007271, 'stadiums'),
    'V.VIN': (300000248, 'vineyards'),
    'T.UPLD': (300386856, 'uplands'),
    'S.INSM': (300164060, 'military installations'),
    'H.CRKT': (300387084, 'tidal watercourses'),
    'P.PPLW': (300008542, 'ruined settlements'),
    'S.SWT': (300006218, 'sewage treatment plants'),
    'L.RESV': (300387326, 'native peoples reservations'),
    'S.MSSN': (300008486, 'missions (settlements)'),
    'S.BLDA': (300005707, 'apartment houses'),
    'H.BOG': (300008901, 'bogs'),
    'S.CRRL': (300004983, 'corrals (animal housing)'),
    'S.FCL': (300132384, 'institutional buildings'),
    'S.MKT': (300005238, 'markets (structures or spaces)'),
    'H.WTLD': (300008899, 'wetlands'),
    'T.MND': (300008024, 'mounds'),
    'S.PP': (300404105, 'police posts'),
    'S.GDN': (300008090, 'gardens (open spaces)'),
    'H.LKO': (300008682, 'oxbow lakes'),
    'T.PAN': (300386883, 'pans (landforms)'),
    'H.STMM': (300387057, 'river mouths'),
    'H.LKX': (300008680, 'lakes (bodies of water)'),
    'S.REST': (300005182, 'restaurants'),
    'S.STNF': (300387503, 'forest stations'),
    'V.SCRB': (300386891, 'scrublands'),
    'S.PAL': (300005734, 'palaces (official residences)'),
    'S.MLWND': (300006273, 'windmills'),
    'H.BNK': (300386970, 'banks (landforms)'),
    'S.RSTNQ': (300007783, 'railroad stations'),
    'T.SCRP': (300132353, 'escarpments (landforms)'),
    'T.PLDR': (300006163, 'polders'),
    'H.FJD': (300008676, 'fiords'),
    'V.OCH': (300008890, 'orchards'),
    'H.SBKH': (300386999, 'sabkhas'),
    'T.SHOR': (300008733, 'shores (landforms)'),
    'H.BGHT': (300266557, 'bights'),
    'S.GRVE': (300005907, 'graves'),
    'S.MTRO': (300007783, 'railroad stations'),
    'S.BCN': (300007741, 'lighthouses'),
    'V.HTH': (300386887, 'heaths (landforms)'),
    'H.LKN': (300266556, 'salt lakes'),
    'S.BANK': (300005214, 'banks (buildings)'),
    'T.FORD': (300387042, 'fords'),
    'S.MAR': (300120824, 'marinas (water transportation complexes)'),
    'S.ESTX': (300387502, 'estates (commercial agricultural holding)'),
    'L.AGRC': (300008420, 'agricultural settlements'),
    'S.MNQR': (300000402, 'quarries (extracting complexes)'),
    'P.PPLH': (300443856, 'former inhabited places'),
    'S.STNM': (300007677, 'meteorological stations'),
    'U.SMU': (300386899, 'seamounts'),
    'R.TNL': (300007899, 'tunnels'),
    'T.SAND': (300386870, 'sand areas'),
    'S.ATHF': (300170875, 'athletic fields'),
    'H.ESTY': (300266571, 'estuaries'),
    'S.THTR': (300007117, 'theaters (buildings)'),
    'L.DEVH': (300000498, 'housing developments'),
    'S.CTRCM': (300005120, 'community centers'),
    'V.GRSLD': (300008874, 'grasslands'),
    'S.ML': (300264626, 'mills (buildings)'),
    'A.ADM2H': (300387179, 'former administrative divisions'),
    'H.STMA': (300266560, 'anabranches'),
    'S.RHSE': (300404109, 'resthouses'),
    'S.MNQ': (300000390, 'mines (extracting complexes)'),
    'H.CNLSB': (300404095, 'underground irrigation canals'),
    'T.ISLX': (300008791, 'islands (landforms)'),
    'T.NTK': (300386858, 'nunataks'),
    'H.WTLDI': (300387011, 'intermittent wetlands'),
    'T.SDL': (300386884, 'saddles (landforms)'),
    'S.WHRF': (300120786, 'wharves'),
    'H.SD': (300266558, 'sounds (bodies of water)'),
    'L.PEAT': (300443614, 'peat cutting areas'),
    'S.RDCR': (300008217, 'roads'),
    'S.CMPQ': (300386972, 'abandoned dwellings'),
    'S.BP': (300420986, 'boundary markers'),
    'T.TRGD': (300008750, 'dunes'),
    'H.ANCH': (300386968, 'anchorages'),
    'S.RET': (300005283, 'stores (built works)'),
    'T.PROM': (300008853, 'promontories'),
    'T.ISLT': (300386881, 'land-tied islands'),
    'L.RGNE': (300387346, 'general regions'),
    'T.SBED': (300387043, 'stream channels'),
    'S.PSTP': (300404108, 'patrol posts'),
    'T.LEV': (300006156, 'levees'),
    'S.ESTR': (300000240, 'plantations'),
    'S.PIER': (300120779, 'piers (marine landings)'),
    'S.PSTB': (300193871, 'border inspection stations'),
    'S.ARCH': (300386837, 'natural arches'),
    'S.SHSE': (300265138, 'storehouses'),
    'S.BLDO': (300007043, 'office buildings'),
    'L.SALT': (300386871, 'salt areas'),
    'H.LKNI': (300387086, 'intermittent lakes'),
    'S.RECR': (300000593, 'racetracks (complexes)'),
    'S.OBPT': (300404103, 'observation points'),
    'T.BNCH': (300386861, 'benches (landforms)'),
    'U.CNYU': (300008763, 'canyons'),
    'H.WLLQ': (300006207, 'wells (structures)'),
    'H.FLTT': (300132351, 'salt flats'),
    'A.ADM1H': (300387179, 'former administrative divisions'),
    'S.SCHT': (300448933, 'professional schools'),
    'L.AMUS': (300000512, 'amusement parks'),
    'S.AIRB': (300000456, 'air bases'),
    'U.RFU': (300008808, 'reefs'),
    'U.BSNU': (300386845, 'basins (landforms)'),
    'S.STBL': (300005015, 'stables (animal housing)'),
    'S.PMPW': (300006187, 'pumping stations'),
    'S.AGRF': (300125766, 'agricultural complexes'),
    'H.LBED': (300387087, 'dry lakes'),
    'T.BLOW': (300386841, 'blowouts'),
    'L.RESA': (300403956, 'reserves'),
    'S.PSH': (300000422, 'hydroelectric power plants'),
    'R.PTGE': (300386981, 'portages (routes)'),
    'S.BRKS': (300005665, 'barracks'),
    'T.ISTH': (300008794, 'isthmuses'),
    'H.DCK': (300120801, 'docks (waterfront spaces)'),
    'L.CTRB': (300000725, 'business districts'),
    'R.TNLRD': (300007899, 'tunnels'),
    'U.BNKU': (300386970, 'banks (landforms)'),
    'S.DIP': (300107996, 'diplomatic buildings'),
    'S.PGDA': (300004829, 'pagodas (buildings)'),
    'T.KRST': (300387344, 'karst areas'),
    'S.BUSTN': (300007805, 'bus stations'),
    'S.COMC': (300404097, 'communication centers (buildings)'),
    'H.WTRC': (300387091, 'watercourses'),
    'T.CRTR': (300386991, 'craters (landforms)'),
    'T.BUTE': (300008744, 'buttes'),
    'H.MRSHN': (300387003, 'salt marshes'),
    'H.CNLD': (300164058, 'drainage structures'),
    'S.ITTR': (300007675, 'research institutes (buildings)'),
    'S.CTRM': (300006726, 'medical centers'),
    'S.LNDF': (300000830, 'landfills'),
    'H.FLTM': (300132350, 'flats (landforms)'),
    'S.MLSW': (300006306, 'sawmills (factories)'),
    'U.LDGU': (300386918, 'undersea ledges'),
    'T.SINK': (300343547, 'sinkholes'),
    'S.FY': (300404009, 'ferry terminals'),
    'S.CARN': (300006960, 'cairns'),
    'T.ERG': (300387015, 'sandy deserts'),
    'S.GATE': (300002916, 'gates (barriers)'),
    'S.ZOO': (300000348, 'zoos (built complexes)'),
    'S.STNB': (300387031, 'scientific research bases (facilities)'),
    'T.LAVA': (300386992, 'volcanic landforms'),
    'S.GHSE': (300007179, 'lodging houses'),
    'S.ESTO': (300000240, 'plantations'),
    'S.TNKD': (300265626, 'cattle housing'),
    'S.ESTT': (300000240, 'plantations'),
    'H.RDST': (300443611, 'roadsteads'),
    'S.PRN': (300006460, 'prisons (buildings)'),
    'L.OAS': (300008686, 'oases (landscapes)'),
    'H.GULF': (300132315, 'gulfs (bodies of water)'),
    'H.STMH': (300387035, 'headwaters'),
    'H.SPNT': (300312197, 'hot springs'),
    'H.FISH': (300387593, 'fishing areas (hydrographic features)'),
    'S.FRMS': (300000206, 'farms'),
    'H.DTCHI': (300404100, 'irrigation ditches'),
    'H.RCH': (300386862, 'reaches'),
    'P.PPLCH': (300387219, 'national capitals'),
    'S.WTRW': (300006215, 'waterworks'),
    'T.NTKS': (300386858, 'nunataks'),
    'H.CNLQ': (300404094, 'abandoned canals'),
    'P.STLMT': (300008347, 'inhabited places'),
    'A.PRSH': (300000773, 'parishes (religious divisions)'),
    'A.ADMDH': (300387179, 'former administrative divisions'),
    'H.STMSB': (300387022, 'underground rivers'),
    'H.CNLA': (300006165, 'aqueducts'),
    'H.PNDSF': (300008689, 'fishponds'),
    'H.LKC': (300266561, 'crater lakes'),
    'H.STMQ': (300387088, 'abandoned watercourses (geographic features)'),
    'H.DCKB': (300120801, 'docks (waterfront spaces)'),
    'U.SMSU': (300386899, 'seamounts'),
    'L.RGNH': (300387178, 'historical regions'),
    'H.MGV': (300008905, 'swamps'),
    'H.CNFL': (300387046, 'confluences'),
    'H.CNLX': (300404096, 'sections of canals'),
    'H.CNLI': (300404100, 'irrigation ditches'),
    'H.DTCHD': (300404099, 'drainage ditches'),
    'U.RFSU': (300008808, 'reefs'),
    'H.CNLN': (300006075, 'canals (waterways)'),
    'S.PRKHQ': (300443773, 'park headquarters'),
    'H.CHNN': (300386965, 'navigation channels'),
    'H.CAPG': (300266566, 'ice caps'),
    'T.BDLD': (300387013, 'badlands'),
    'T.BCHS': (300008816, 'beaches'),
    'A.ZN': (300000853, 'zones'),
    'H.WHRL': (300387030, 'whirlpools'),
    'H.CUTF': (300387070, 'cutoffs'),
    'H.HBRX': (300443610, 'sections of harbors'),
    'L.RNGA': (300410458, 'artillery ranges'),
    'H.GYSR': (300380167, 'geysers'),
    'H.LGNX': (300008679, 'lagoons (bodies of water)'),
    'H.FLLSX': (300008736, 'waterfalls (natural bodies of water)'),
    'U.CNSU': (300008763, 'canyons'),
    'S.MFGPH': (300404177, 'phosphate works'),
    'H.LGNS': (300008679, 'lagoons (bodies of water)'),
    'A.PCLH': (300387356, 'former primary political entities'),
    'A.LTER': (300443612, 'concession areas'),
    'U.KNSU': (300375099, 'knolls'),
    'H.DOMG': (300387061, 'icecap domes'),
    'V.VINS': (300000248, 'vineyards'),
    'H.BAYS': (300132316, 'bays (bodies of water)'),
    'P.PPLG': (300387218, 'capitals (seats of government)'),
    'A.ZNB': (300387140, 'neutral zones (administrative districts)'),
    'T.CRQS': (300386859, 'cirques'),
    'H.CNLB': (300404096, 'sections of canals'),
    'A.ADMS': (300000717, 'school districts'),
    'H.INLTQ': (300185707, 'inlets'),
    'H.DTCHM': (300404183, 'ditch mouths'),
    'A.PCL': (300387047, 'political entities'),
    'H.LKSN': (300266556, 'salt lakes'),
    'H.DPRG': (300387060, 'icecap depressions'),
    'H.LKSC': (300266561, 'crater lakes'),
    'H.LKSI': (300387086, 'intermittent lakes'),
    'L.QCKS': (300312094, 'quicksand'),
    'P.PPLCD': (300008410, 'capital cities'),
    'H.FJDS': (300008676, 'fiords'),
    'R.TNLS': (300007899, 'tunnels'),
}


# Curated Pleiades place-type → (aat_id, aat_term) for types that lack a
# source-provided ``same_as`` AAT URI. IDs validated against the production
# aat_hierarchy.json by label. ``cmd_static`` applies these to existing
# pleiades.json entries AND appends any that the vocabulary file is missing
# (several types appear on places but not in the built vocab file).
#
# NB: "station" is DELIBERATELY omitted. In the Pleiades vocabulary it is not a
# generic transit station — it denotes a route stopping-place (mansio/mutatio)
# sense and is applied inconsistently, with no clean AAT equivalent. Mapping it
# would misclassify ~1.2k places, so it is left unmapped on purpose.
PLEIADES_STATIC_MAPPINGS = {
    'fort': (300006909, 'forts'),
    'fort-group': (300006909, 'forts'),
    'province': (300000774, 'provinces'),
    'church': (300007466, 'churches (buildings)'),
    'settlement-modern': (300008347, 'inhabited places'),
    'city-gate': (300005080, 'city gates'),
    'bath': (300007353, 'public baths'),
    'cemetery': (300266755, 'cemeteries'),
    'aqueduct': (300006165, 'aqueducts'),
    'temple': (300007595, 'temples (buildings)'),
    'dam': (300006084, 'dams (hydraulic structures)'),
    'villa': (300005517, 'villas'),
    'military-installation-or-camp-temporary': (300164060, 'military installations'),
}


# ============================================================================
# Subcommands
# ============================================================================

def cmd_static():
    """Apply curated static mappings to all data files."""
    applied = 0

    # --- OSM ---
    try:
        osm_data = load_data_file("osm.json")
        for source_label, entry in iter_values(osm_data, "osm"):
            if source_label in OSM_OHM_STATIC_MAPPINGS:
                aat_id, aat_term = OSM_OHM_STATIC_MAPPINGS[source_label]
                set_aat_mapping(entry, aat_id, aat_term, "curated", "static_osm")
                applied += 1
        save_data_file("osm.json", osm_data)
        print(f"  OSM: {applied} mappings applied")
    except FileNotFoundError:
        print("  OSM: skipped (osm.json not found)")

    # --- OHM ---
    ohm_applied = 0
    try:
        ohm_data = load_data_file("ohm.json")
        for source_label, entry in iter_values(ohm_data, "ohm"):
            if source_label in OSM_OHM_STATIC_MAPPINGS:
                aat_id, aat_term = OSM_OHM_STATIC_MAPPINGS[source_label]
                set_aat_mapping(entry, aat_id, aat_term, "curated", "static_ohm")
                ohm_applied += 1
        save_data_file("ohm.json", ohm_data)
        print(f"  OHM: {ohm_applied} mappings applied")
    except FileNotFoundError:
        print("  OHM: skipped (ohm.json not found)")

    # --- GeoNames ---
    gn_applied = 0
    try:
        gn_data = load_data_file("geonames.json")
        for source_label, entry in iter_values(gn_data, "geonames"):
            if source_label in GEONAMES_STATIC_MAPPINGS:
                aat_id, aat_term = GEONAMES_STATIC_MAPPINGS[source_label]
                set_aat_mapping(entry, aat_id, aat_term, "curated", "static_geonames")
                gn_applied += 1
        save_data_file("geonames.json", gn_data)
        print(f"  GeoNames: {gn_applied} mappings applied")
    except FileNotFoundError:
        print("  GeoNames: skipped (geonames.json not found)")

    # --- Pleiades ---
    pl_applied = 0
    try:
        pl_data = load_data_file("pleiades.json")
        seen_ids = set()
        for identifier, entry in iter_values(pl_data, "pleiades"):
            seen_ids.add(identifier)
            # Source same_as URIs take priority (authoritative).
            if "aat_id" in entry and "aat_mapping" not in entry:
                set_aat_mapping(
                    entry, entry["aat_id"],
                    entry.get("label", identifier),
                    "authoritative", "pleiades_same_as"
                )
                pl_applied += 1
            # Curated top-up for types without a source same_as mapping.
            elif "aat_mapping" not in entry and identifier in PLEIADES_STATIC_MAPPINGS:
                aat_id, aat_term = PLEIADES_STATIC_MAPPINGS[identifier]
                set_aat_mapping(entry, aat_id, aat_term, "curated", "static_pleiades")
                pl_applied += 1
        # Several curated types appear on places but are absent from the vocab
        # file — append them so the committed dict fully reproduces coverage.
        pl_values = pl_data.setdefault("values", [])
        for identifier, (aat_id, aat_term) in PLEIADES_STATIC_MAPPINGS.items():
            if identifier not in seen_ids:
                new_entry = {"value": identifier, "label": identifier}
                set_aat_mapping(new_entry, aat_id, aat_term, "curated", "static_pleiades")
                pl_values.append(new_entry)
                pl_applied += 1
        save_data_file("pleiades.json", pl_data)
        print(f"  Pleiades: {pl_applied} mappings applied (same_as + curated static)")
    except FileNotFoundError:
        print("  Pleiades: skipped (pleiades.json not found)")

    total = applied + ohm_applied + gn_applied + pl_applied
    print(f"\nTotal static mappings applied: {total}")


def cmd_sparql(es=None):
    """Match unmapped entries against AAT labels (via local ES or remote SPARQL)."""
    mode = "ES types index" if es else "AAT SPARQL"
    print(f"AAT label matching via {mode} ...")
    matched = 0
    attempted = 0

    for filename, namespace in [
        ("osm.json", "osm"),
        ("ohm.json", "ohm"),
        ("geonames.json", "geonames"),
        ("pleiades.json", "pleiades"),
        ("wikidata.json", "wikidata"),
    ]:
        try:
            data = load_data_file(filename)
        except FileNotFoundError:
            continue

        file_matched = 0
        file_attempted = 0
        for source_label, entry in iter_values(data, namespace):
            # Skip already mapped
            if "aat_mapping" in entry:
                continue

            # Determine a search label
            if namespace == "wikidata":
                label = entry.get("label", "")
            elif namespace == "pleiades":
                label = entry.get("label", entry.get("value", ""))
            elif namespace == "geonames":
                label = entry.get("name", entry.get("value", ""))
            else:
                # OSM/OHM: use the tag value itself
                label = entry.get("value", "")

            if not label or len(label) < 3:
                continue

            # Clean up underscores
            clean_label = label.replace("_", " ")
            attempted += 1
            file_attempted += 1

            if es is not None:
                # --- ES lookup (fast, local) ---
                results = es_label_search(es, clean_label)
                if results:
                    aat_id, aat_term, confidence = results[0]
                    set_aat_mapping(entry, aat_id, aat_term, confidence, "aat_es")
                    file_matched += 1
                    matched += 1
            else:
                # --- SPARQL fallback (slow, remote) ---
                result = sparql_exact_match(clean_label)
                if result:
                    aat_id, aat_term = result
                    set_aat_mapping(entry, aat_id, aat_term, "sparql_exact", "aat_sparql")
                    file_matched += 1
                    matched += 1
                else:
                    results = sparql_label_search(clean_label, limit=3)
                    if results:
                        aat_id, aat_term = results[0]
                        set_aat_mapping(entry, aat_id, aat_term, "sparql_fuzzy", "aat_sparql")
                        file_matched += 1
                        matched += 1
                # Rate-limit SPARQL requests
                time.sleep(0.5)

            if attempted % 500 == 0:
                print(f"    ... {attempted} attempted, {matched} matched")

            # Periodic save every 500 entries (protects long runs)
            if file_attempted % 500 == 0 and file_matched > 0:
                save_data_file(filename, data)
                print(f"    (checkpoint: {file_matched} matches saved)")

        if file_matched:
            save_data_file(filename, data)
        print(f"  {filename}: {file_matched} new matches "
              f"({file_attempted} attempted)")

    print(f"\nLabel matching: {matched}/{attempted} entries matched")


def cmd_wikidata(es=None, crosswalk=None):
    """Bridge Wikidata Q-items → AAT via P1014, from the offline dump crosswalk.

    Reads the ``{qid, aat_id}`` crosswalk extracted from the Wikidata dump by
    ``typesystem.extract_wikidata_p1014`` (default path
    ``processing.settings.WIKIDATA_P1014_FILE``). No network / WDQS.
    """
    from processing.settings import WIKIDATA_P1014_FILE
    crosswalk = crosswalk or WIKIDATA_P1014_FILE

    try:
        data = load_data_file("wikidata.json")
    except FileNotFoundError:
        print("Error: wikidata.json not found")
        return

    # Collect unmapped Q-items
    unmapped = []
    for qid, entry in iter_values(data, "wikidata"):
        if "aat_mapping" not in entry and qid.startswith("Q"):
            unmapped.append((qid, entry))

    if not unmapped:
        print("No unmapped Wikidata types to process")
        return

    qids = [q for q, _ in unmapped]
    try:
        print(f"  Loading P1014 crosswalk from {crosswalk} ...")
        aat_map = load_p1014_crosswalk(crosswalk, qids)
    except FileNotFoundError:
        print(f"Error: P1014 crosswalk not found at {crosswalk} — build it with "
              f"`python -m typesystem.extract_wikidata_p1014` (or via a Wikidata "
              f"re-ingest, which emits it as a side-output).")
        return
    print(f"    -> {len(aat_map)} of {len(qids)} unmapped Q-items found in crosswalk")

    # Resolve friendly AAT labels from the local ES types index when available;
    # otherwise leave an `aat:<id>` placeholder — `aat_enrich` fills the real
    # term + path from the AAT hierarchy at apply time, so the term is cosmetic.
    matched_aat_ids = set(aat_map.values())
    aat_labels = {}
    if matched_aat_ids and es is not None:
        print(f"  Fetching labels for {len(matched_aat_ids)} AAT concepts from ES ...")
        aat_labels = es_labels_by_ids(es, list(matched_aat_ids))
        print(f"    -> {len(aat_labels)} labels found")

    # Apply mappings
    applied = 0
    for qid, entry in unmapped:
        if qid in aat_map:
            aat_id = aat_map[qid]
            aat_term = aat_labels.get(aat_id, f"aat:{aat_id}")
            set_aat_mapping(entry, aat_id, aat_term, "wikidata_P1014", "wikidata_bridge")
            applied += 1

    save_data_file("wikidata.json", data)
    print(f"\nWikidata → AAT bridge: {applied}/{len(unmapped)} types mapped")


def _walk_to_mapped_ancestor(qid, parents, targets, max_depth):
    """BFS up the P279 graph from ``qid`` to the nearest AAT-mapped ancestor.

    ``parents``: ``{qid: [parent_qid, …]}`` (the P279 edge list).
    ``targets``: ``{qid: aat_id}`` — AAT-mapped concepts (P1014 crosswalk +
    already-mapped wikidata.json items). Returns ``(aat_id, hops)`` for the
    nearest mapped ancestor, or ``(None, None)``. Level-order so the *nearest*
    ancestor wins; ``visited`` guards Wikidata's P279 cycles; ``max_depth``
    bounds how broad an inherited type may be.
    """
    frontier = list(parents.get(qid, ()))
    visited = {qid}
    depth = 1
    while frontier and depth <= max_depth:
        nxt = []
        for node in sorted(set(frontier)):   # deterministic tie-break within a level
            if node in visited:
                continue
            visited.add(node)
            if node in targets:
                return targets[node], depth
            nxt.extend(parents.get(node, ()))
        frontier = nxt
        depth += 1
    return None, None


def cmd_wikidata_p279(crosswalk=None, p279=None, max_depth=4):
    """Pass 2 — walk Wikidata P279 (subclass-of) to the nearest P1014-mapped
    ancestor, offline from the dump-extracted class graph + P1014 crosswalk.

    Assigns the ancestor's AAT id to the unmapped wd type at
    ``confidence=broad`` (``source=wikidata_p279``). No network.
    """
    from processing.settings import WIKIDATA_P1014_FILE, WIKIDATA_P279_FILE
    crosswalk = crosswalk or WIKIDATA_P1014_FILE
    p279 = p279 or WIKIDATA_P279_FILE

    try:
        data = load_data_file("wikidata.json")
    except FileNotFoundError:
        print("Error: wikidata.json not found")
        return

    unmapped = [(q, e) for q, e in iter_values(data, "wikidata")
                if "aat_mapping" not in e and q.startswith("Q")]
    if not unmapped:
        print("No unmapped Wikidata types to process")
        return

    # Target set: every AAT-mapped concept the walk may terminate on —
    # the full P1014 crosswalk (all Getty-linked Q-ids, reusable) plus the
    # Q-items already mapped in wikidata.json (P1014/label/etc.).
    targets = {}
    try:
        with open(crosswalk) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                    targets.setdefault(row["qid"], int(row["aat_id"]))
                except (ValueError, KeyError, TypeError):
                    continue
    except FileNotFoundError:
        print(f"Error: P1014 crosswalk not found at {crosswalk} — run "
              f"`python -m typesystem.extract_wikidata_p1014` first.")
        return
    for q, e in iter_values(data, "wikidata"):
        m = e.get("aat_mapping")
        if m and q not in targets:
            try:
                targets[q] = int(m["aat_id"])
            except (KeyError, ValueError, TypeError):
                pass
    print(f"  {len(targets):,} AAT-mapped target concepts (P1014 crosswalk + existing)")

    # P279 class graph.
    parents = {}
    try:
        with open(p279) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                    parents[row["qid"]] = row["parents"]
                except (ValueError, KeyError, TypeError):
                    continue
    except FileNotFoundError:
        print(f"Error: P279 graph not found at {p279} — run "
              f"`python -m typesystem.extract_wikidata_p279` first.")
        return
    print(f"  {len(parents):,} P279 class nodes loaded; walking {len(unmapped):,} "
          f"unmapped Q-items (max_depth={max_depth}) ...")

    applied = 0
    hop_hist = {}
    for qid, entry in unmapped:
        aat_id, hops = _walk_to_mapped_ancestor(qid, parents, targets, max_depth)
        if aat_id is not None:
            set_aat_mapping(entry, aat_id, f"aat:{aat_id}",
                            "wikidata_p279_broad", "wikidata_p279")
            applied += 1
            hop_hist[hops] = hop_hist.get(hops, 0) + 1

    save_data_file("wikidata.json", data)
    print(f"\nWikidata P279 walk: {applied}/{len(unmapped)} types mapped "
          f"(broad); hops {dict(sorted(hop_hist.items()))}")


def cmd_validate():
    """Validate existing AAT IDs by checking them against the AAT API."""
    print("Validating AAT IDs ...")
    valid = 0
    invalid = 0
    total = 0

    for filename, namespace in [
        ("osm.json", "osm"),
        ("ohm.json", "ohm"),
        ("geonames.json", "geonames"),
        ("wikidata.json", "wikidata"),
        ("pleiades.json", "pleiades"),
    ]:
        try:
            data = load_data_file(filename)
        except FileNotFoundError:
            continue

        for source_label, entry in iter_values(data, namespace):
            mapping = entry.get("aat_mapping")
            if not mapping:
                continue

            aat_id = mapping.get("aat_id")
            if not aat_id:
                continue

            total += 1
            if total % 50 == 0:
                print(f"  ... checked {total} ({valid} valid, {invalid} invalid)")

            try:
                url = AAT_JSON_API.format(aat_id=aat_id)
                req = Request(url, headers={
                    "User-Agent": "WHG-indexing/1.0",
                    "Accept": "application/json",
                })
                with urlopen(req, timeout=15) as resp:
                    if resp.status == 200:
                        valid += 1
                        mapping["validated"] = True
                    else:
                        invalid += 1
                        mapping["validated"] = False
                        print(f"    INVALID: aat:{aat_id} → HTTP {resp.status}")
            except Exception as e:
                invalid += 1
                mapping["validated"] = False
                print(f"    INVALID: aat:{aat_id} → {e}")

            time.sleep(0.3)

        if total:
            save_data_file(filename, data)

    print(f"\nValidation complete: {valid} valid, {invalid} invalid out of {total}")


def cmd_report():
    """Report AAT mapping coverage across all data files."""
    print("=" * 70)
    print("AAT MAPPING COVERAGE REPORT")
    print("=" * 70)

    grand_total = 0
    grand_mapped = 0

    for filename, namespace in [
        ("osm.json", "osm"),
        ("ohm.json", "ohm"),
        ("geonames.json", "geonames"),
        ("wikidata.json", "wikidata"),
        ("pleiades.json", "pleiades"),
    ]:
        try:
            data = load_data_file(filename)
        except FileNotFoundError:
            continue

        total = 0
        mapped = 0
        by_source = {}
        by_confidence = {}

        for source_label, entry in iter_values(data, namespace):
            total += 1
            mapping = entry.get("aat_mapping")
            if mapping:
                mapped += 1
                src = mapping.get("source", "unknown")
                by_source[src] = by_source.get(src, 0) + 1
                conf = mapping.get("confidence", "unknown")
                by_confidence[conf] = by_confidence.get(conf, 0) + 1

        pct = (mapped / total * 100) if total else 0
        print(f"\n{filename} ({namespace}):")
        print(f"  Total types: {total}")
        print(f"  Mapped: {mapped} ({pct:.1f}%)")
        if by_source:
            print(f"  By source: {json.dumps(by_source, indent=4)}")
        if by_confidence:
            print(f"  By confidence: {json.dumps(by_confidence, indent=4)}")

        grand_total += total
        grand_mapped += mapped

    pct = (grand_mapped / grand_total * 100) if grand_total else 0
    print(f"\n{'=' * 70}")
    print(f"TOTAL: {grand_mapped}/{grand_total} ({pct:.1f}%) mapped across all vocabularies")


# ============================================================================
# CLI
# ============================================================================

def main():
    import argparse

    parser = argparse.ArgumentParser(
        description="AAT mapping augmentation for WHG type vocabulary files"
    )
    subparsers = parser.add_subparsers(dest="command")

    subparsers.add_parser("static", help="Apply curated static mappings")

    sp_sparql = subparsers.add_parser("sparql",
        help="Match unmapped entries against AAT labels (ES or SPARQL)")
    sp_sparql.add_argument("--es-host",
        help="ES host with types index (omit to fall back to AAT SPARQL)")

    sp_wd = subparsers.add_parser("wikidata",
        help="Bridge Wikidata → AAT via P1014 (offline, from the dump crosswalk)")
    sp_wd.add_argument("--es-host",
        help="ES host with types index for friendly labels (optional; cosmetic)")
    sp_wd.add_argument("--crosswalk",
        help="P1014 crosswalk JSONL (default: settings.WIKIDATA_P1014_FILE)")

    sp_wd279 = subparsers.add_parser("wikidata-p279",
        help="Pass 2 — walk Wikidata P279 to the nearest P1014-mapped ancestor (offline)")
    sp_wd279.add_argument("--crosswalk",
        help="P1014 crosswalk JSONL (default: settings.WIKIDATA_P1014_FILE)")
    sp_wd279.add_argument("--p279",
        help="P279 class-graph JSONL (default: settings.WIKIDATA_P279_FILE)")
    sp_wd279.add_argument("--max-depth", type=int, default=4,
        help="Max P279 hops to an AAT-mapped ancestor (default 4)")

    subparsers.add_parser("validate", help="Validate existing AAT IDs")
    subparsers.add_parser("report", help="Report mapping coverage")

    args = parser.parse_args()

    # Create ES client for subcommands that support it
    es = None
    if getattr(args, "es_host", None):
        from typesystem.es_client import create_client
        es = create_client(args.es_host)
        print(f"Using ES types index at {args.es_host}")

    if args.command == "static":
        cmd_static()
    elif args.command == "sparql":
        cmd_sparql(es=es)
    elif args.command == "wikidata":
        cmd_wikidata(es=es, crosswalk=getattr(args, "crosswalk", None))
    elif args.command == "wikidata-p279":
        cmd_wikidata_p279(crosswalk=getattr(args, "crosswalk", None),
                          p279=getattr(args, "p279", None),
                          max_depth=args.max_depth)
    elif args.command == "validate":
        cmd_validate()
    elif args.command == "report":
        cmd_report()
    else:
        parser.print_help()


if __name__ == "__main__":
    main()

