# authorities/trismegistos/places.py

"""
Stage Trismegistos Geo places to the staged extract directory.

Reads from the pre-built SQLite database (tm_geo.db) produced by
build_database.py. Each geo record with valid coordinates becomes a
place document; georelations are mapped to relations (WHG authorities)
and links (external partners).

Output: ``{STAGED_BASE_DIR}/tm/extract/places.jsonl``

ES indexing for this authority happens later via ``index_from_stage`` —
this script no longer talks to Elasticsearch.

Records: ~24K places with coordinates (out of ~65K geo entries total).
"""

import argparse
import re
import sqlite3
import sys
import time
import unicodedata
from pathlib import Path

from processing.helpers import enrich_geometry, write_staged_place_doc
from processing.temporal import attested_window, to_astronomical

NAMESPACE = "tm"
DIR = Path(__file__).resolve().parent
DB_FILE = DIR / "tm_geo.db"

# -------------------------------------------------------------------------
# Country name → ISO 3166-1 alpha-2 mapping
# Covers every country value in the TM database (including uncertain "?")
# -------------------------------------------------------------------------
COUNTRY_TO_CCODE: dict[str, str] = {
    "Afghanistan": "AF",
    "Albania": "AL",
    "Algeria": "DZ",
    "Armenia": "AM",
    "Austria": "AT",
    "Azerbaijan": "AZ",
    "Bahrain": "BH",
    "Bangladesh": "BD",
    "Belgium": "BE",
    "Bosnia and Herzegovina": "BA",
    "Bulgaria": "BG",
    "Cameroon": "CM",
    "Chad": "TD",
    "China": "CN",
    "Croatia": "HR",
    "Cyprus": "CY",
    "Czech Republic": "CZ",
    "Denmark": "DK",
    "Djibouti": "DJ",
    "Egypt": "EG",
    "Eritrea": "ER",
    "Estonia": "EE",
    "Ethiopia": "ET",
    "France": "FR",
    "Georgia": "GE",
    "Germany": "DE",
    "Greece": "GR",
    "Hungary": "HU",
    "Iceland": "IS",
    "India": "IN",
    "Iran": "IR",
    "Iraq": "IQ",
    "Ireland": "IE",
    "Israel": "IL",
    "Italy": "IT",
    "Jordan": "JO",
    "Kazakhstan": "KZ",
    "Kenya": "KE",
    "Kosovo": "XK",
    "Kuwait": "KW",
    "Kyrgyzstan": "KG",
    "Lebanon": "LB",
    "Libya": "LY",
    "Liechtenstein": "LI",
    "Luxembourg": "LU",
    "Luxemburg": "LU",  # TM's spelling; "Luxembourg" kept in case a later dump corrects it
    "Malta": "MT",
    "Mauritania": "MR",
    "Moldova": "MD",
    "Monaco": "MC",
    "Montenegro": "ME",
    "Morocco": "MA",
    "Mozambique": "MZ",
    "Nepal": "NP",
    "Netherlands": "NL",
    "Niger": "NE",
    "Nigeria": "NG",
    "North Macedonia": "MK",
    "Norway": "NO",
    "Oman": "OM",
    "Pakistan": "PK",
    "Palestine": "PS",
    "Poland": "PL",
    "Portugal": "PT",
    "Qatar": "QA",
    "Romania": "RO",
    "Russia": "RU",
    "Saudi Arabia": "SA",
    "Senegal": "SN",
    "Serbia": "RS",
    "Slovakia": "SK",
    "Slovenia": "SI",
    "Somalia": "SO",
    "South Africa": "ZA",
    "South Sudan": "SS",
    "Spain": "ES",
    "Sri Lanka": "LK",
    "Sudan": "SD",
    "Sweden": "SE",
    "Switzerland": "CH",
    "Syria": "SY",
    "Tajikistan": "TJ",
    "Tanzania": "TZ",
    "Tunisia": "TN",
    "Turkey": "TR",
    "Turkmenistan": "TM",
    "Uganda": "UG",
    "Ukraine": "UA",
    "United Arab Emirates": "AE",
    "United Kingdom": "GB",
    "Uzbekistan": "UZ",
    "Vatican": "VA",
    "Yemen": "YE",
}

# -------------------------------------------------------------------------
# TM status → type identifier normalisation
# -------------------------------------------------------------------------
# The status field contains free-text type descriptions, sometimes with
# qualifiers like "village: kome", "city: oppidum", etc. We extract a
# canonical identifier from the first word/phrase.
STATUS_TYPE_MAP: dict[str, str] = {
    "city": "city",
    "village": "village",
    "topos": "topos",
    "kleros": "kleros",
    "fundus": "fundus",
    "people": "people",
    "church": "church",
    "monastery": "monastery",
    "region": "region",
    "island": "island",
    "nome": "nome",
    "fort": "fort",
    "quarry": "quarry",
    "mine": "mine",
    "port": "port",
    "harbour": "port",
    "temple": "temple",
    "road": "road",
    "canal": "canal",
    "mountain": "mountain",
    "oasis": "oasis",
    "desert": "desert",
    "well": "well",
    "lake": "lake",
    "river": "river",
    "spring": "spring",
    "bath": "bath",
    "camp": "camp",
    "customs": "customs",
    "market": "market",
    "station": "station",
    "district": "district",
    "province": "province",
    "amphitheatre": "amphitheatre",
    "military": "military",
    "border": "border",
    "garden": "garden",
    "farm": "farm",
    "tower": "tower",
    "circus": "circus",
    "gate": "gate",
    "bridge": "bridge",
}

# Script/language tag for non-Latin name fields. ``greek_unicode`` is the
# DEFAULT tag only: a value in that field is re-tagged by
# ``greek_field_lang`` when it is recognisably Latin (place#315).
NAME_FIELD_LANGS = {
    "greek_unicode": "grc",     # Ancient Greek
    "coptic_unicode": "cop",    # Coptic
    "egyptian_unicode": "egy",  # Ancient Egyptian
}

# -------------------------------------------------------------------------
# Lacunae (place#315)
# -------------------------------------------------------------------------
# TM records a place whose name is lost in the source as an editorial lacuna
# (``[ ]``, ``.[ ]``, ``...``, ``[ ]...``) in whichever name fields it fills.
# Those are not names: indexed, they became toponyms such as ``[ ]@grc`` and
# ``...@egy``. A value made ONLY of brackets, dots and whitespace is skipped
# from every name field. A value with any letter or digit is kept, so a
# partially preserved name (``Ker[ ]is``, ``[ ]polis``) is still a name.
_LACUNA_CHARS = frozenset("[]⟦⟧⟨⟩().…·?")


def is_lacuna(value: str) -> bool:
    """True if ``value`` is only an editorial lacuna (no recoverable name).

    Brackets, dots (incl. ``…``), uncertainty marks and whitespace only. An
    empty string is not a lacuna (it is simply absent; callers skip it anyway).
    """
    if not value or not value.strip():
        return False
    return all(ch in _LACUNA_CHARS or ch.isspace() for ch in value)


# -------------------------------------------------------------------------
# Latin in the Greek field (place#315)
# -------------------------------------------------------------------------
# TM's ``greek_unicode`` occasionally holds a LATIN name (tm:66146 "templum
# Mercurii", tm:66147 "mons Arueri" — Roman Britain, where there is no Greek
# form), which was blindly tagged ``grc``.
#
# Heuristic, deliberately conservative — a value is re-tagged ``la`` only if
# ALL of these hold:
#   1. it contains no Greek-script character (Greek and Coptic block
#      U+0370–U+03FF, Greek Extended U+1F00–U+1FFF). Real Greek in this field
#      is in Greek script, so it can never be re-tagged;
#   2. every letter in it is Latin script (so a Coptic/Demotic/other-script
#      value is never re-tagged);
#   3. at least one word is in ``_LATIN_PLACE_WORDS``, a closed list of Latin
#      topographic nouns / prepositions common in Roman place names.
#
# Condition 3 is what keeps TRANSLITERATED Greek as ``grc``: "Kome Ibion",
# "Nesos Ptolemaiou", "Psenarpsenesis topos" contain no listed word, so they
# keep the default tag. The listed words were chosen because they do not
# occur as Greek words in transliteration.
#
# Limits (known and accepted): a Latin name in the Greek field WITHOUT a
# listed word (a bare "Londinium", "Mercurii") stays ``grc`` — a miss, not a
# mis-tag; extend the list rather than loosen the rule. A transliterated-Greek
# name that happens to contain a listed word (e.g. a hybrid "Ad ...") would be
# tagged ``la``. Measured against tm_geo.db (64,196 non-ghost records,
# 2026-11-29): the field holds exactly 2 Latin-script values that are not
# lacunae, both re-tagged; no transliterated Greek occurs there at all.
_LATIN_PLACE_WORDS = frozenset({
    "ad", "aquae", "campus", "canabae", "castellum", "castra", "castrum",
    "civitas", "collis", "colonia", "fanum", "flumen", "fluvius", "fons",
    "fontes", "forum", "horrea", "insula", "lacus", "lucus", "mansio",
    "mons", "montes", "municipium", "mutatio", "oppidum", "pagus", "palus",
    "pons", "porta", "portus", "praetorium", "promontorium", "promunturium",
    "ripa", "saltus", "silva", "sinus", "statio", "templum", "turris",
    "vallis", "via", "vicus", "villa",
})


def _is_greek_char(ch: str) -> bool:
    cp = ord(ch)
    return 0x0370 <= cp <= 0x03FF or 0x1F00 <= cp <= 0x1FFF


def _is_latin_letter(ch: str) -> bool:
    return unicodedata.name(ch, "").startswith("LATIN ")


def greek_field_lang(name: str) -> str:
    """Language tag for one name taken from TM's ``greek_unicode`` field.

    ``"la"`` when the value is recognisably Latin (see the heuristic above),
    otherwise ``"grc"`` (the field's default, unchanged).
    """
    if any(_is_greek_char(ch) for ch in name):
        return "grc"
    letters = [ch for ch in name if ch.isalpha()]
    if not letters or not all(_is_latin_letter(ch) for ch in letters):
        return "grc"
    words = re.findall(r"[^\W\d_]+", name.lower())
    if any(w in _LATIN_PLACE_WORDS for w in words):
        return "la"
    return "grc"


def parse_coordinates(coord_str: str) -> tuple[float, float] | None:
    """Parse TM coordinate string (lat,lon) → (lon, lat) for GeoJSON.

    Returns (lon, lat) tuple or None if unparseable.
    """
    if not coord_str:
        return None
    parts = coord_str.split(",")
    if len(parts) != 2:
        return None
    try:
        lat = float(parts[0].strip())
        lon = float(parts[1].strip())
    except ValueError:
        return None

    # Basic sanity check
    if not (-90 <= lat <= 90) or not (-180 <= lon <= 180):
        return None

    return (lon, lat)


def parse_status(status: str) -> dict | None:
    """Parse TM status string into a type dict.

    Returns: {identifier, label, sourceLabel} or None.
    """
    if not status:
        return None

    # Clean trailing '?' marker
    clean = status.rstrip("?").strip()

    # Try to match the first word against known types
    first_word = clean.split(":")[0].split("(")[0].strip().lower()
    # Also try stripping a leading question mark word
    first_word = first_word.rstrip("?").strip()

    identifier = STATUS_TYPE_MAP.get(first_word)
    if not identifier:
        # Try matching any key as a substring
        for key, val in STATUS_TYPE_MAP.items():
            if key in clean.lower():
                identifier = val
                break

    if not identifier:
        identifier = "place"

    return {
        "identifier": identifier,
        "label": "trismegistos",
        "sourceLabel": status,
    }


def parse_name_variants(name_str: str) -> list[str]:
    """Split a TM name field that may contain variants separated by ' - '.

    Also handles parenthetical alternates. TM uses two patterns:
    - Latin: "Aegae - Aegaeae" (simple variants) and "(var. Fryx)" (strip)
    - Egyptian: "Pȝy-ỉw-wʿb (Pr-ỉw-wʿb - Pr-wʿb)" (variants inside parens)

    Returns a deduplicated list of non-empty name strings.
    """
    if not name_str:
        return []

    # First extract parenthetical groups that contain variant separators " - "
    # These are additional variants, not qualifiers to strip
    extra_variants: list[str] = []
    def extract_paren_variants(m):
        inner = m.group(1)
        if inner.startswith("var."):
            return ""  # Strip "(var. ...)" qualifiers entirely
        elif " - " in inner:
            # Parenthetical contains variants — extract them
            for part in inner.split(" - "):
                part = part.strip().rstrip("?")
                if part:
                    extra_variants.append(part)
            return ""  # Remove from main string
        else:
            return ""  # Strip other parentheticals (location qualifiers)

    cleaned = re.sub(r"\(([^)]*)\)", extract_paren_variants, name_str)

    # Split the remaining text on " - "
    parts = re.split(r"\s+-\s+", cleaned)

    names = []
    seen: set[str] = set()
    for part in parts + extra_variants:
        part = part.strip().rstrip("?").strip()
        if part and part not in seen:
            seen.add(part)
            names.append(part)

    return names


def country_to_ccode(country: str) -> str | None:
    """Map TM country name to ISO 3166-1 alpha-2 code."""
    if not country:
        return None
    # Strip trailing '?' for uncertain attributions
    clean = country.rstrip("?").strip()
    return COUNTRY_TO_CCODE.get(clean)


def build_place_doc(row: dict, relations: list[tuple[str, str]]) -> dict:
    """Build an ES place document from a TM geo row + its georelations.

    Args:
        row: dict from the geo table
        relations: list of (partner, partner_id) tuples from georelations

    Returns:
        Place document dict. Geometry is optional when coordinates are missing.
    """
    coords = parse_coordinates(row["coordinates"])
    tm_id = row["tm_geo_id"]
    place_id = f"tm:{tm_id}"

    # ---- Title: prefer standard_name, then latin_name, then full_name ----
    title = row["standard_name"] or row["latin_name"] or row["full_name"]
    if not title:
        title = f"TM Geo {tm_id}"

    # ---- Toponyms ----
    toponyms = []
    seen_ids: set[str] = set()

    # Timespans from TM dates (negative = BCE, positive = CE). These bound the
    # documents in which the place is *referenced*, not its existence — TM is a
    # papyrological/epigraphic reference index. So `246–249` means "attested in
    # documents dated somewhere in 246–249", which is an attestation window and
    # NOT the lifespan `start.in 246 / end.in 249` this used to write: that
    # claimed the place came into being in 246 and ceased in 249 (place#164,
    # class B). The definite core of a multi-year window is legitimately empty.
    begin = row["begin_date"]
    end = row["end_date"]
    # TM numbers years historically ("-228" is its "BC 228"): place#369.
    timespans = attested_window(
        to_astronomical(begin) if begin != 0 else None,
        to_astronomical(end) if end != 0 else None,
    )

    def add_toponym(name: str, lang: str = "und"):
        """Add a toponym if not already seen.

        Lacuna-only values are dropped here, so the rule covers every name
        field (and the title fallback) in one place (place#315). A record
        whose every name is a lacuna therefore gets NO toponyms: it is a
        real attested place whose name is lost, findable by id, not by name.
        """
        if is_lacuna(name):
            return
        tid = f"{name}@{lang}"
        if tid not in seen_ids:
            seen_ids.add(tid)
            entry: dict = {"toponym_id": tid}
            if timespans:
                entry["timespans"] = timespans
            toponyms.append(entry)

    # Standard name (primary)
    if row["standard_name"]:
        add_toponym(row["standard_name"], "und")

    # Latin name variants
    if row["latin_name"]:
        for name in parse_name_variants(row["latin_name"]):
            add_toponym(name, "la")

    # Full name often duplicates standard but may have extra context
    if row["full_name"]:
        # Full name has format "Country, Region - Name (Modern)"
        # Extract just the meaningful name part after the last " - "
        parts = row["full_name"].split(" - ")
        if len(parts) > 1:
            for part in parts[1:]:
                clean = re.sub(r"\([^)]*\)", "", part).strip()
                if clean:
                    add_toponym(clean, "und")

    # Greek Unicode names
    for field, lang in NAME_FIELD_LANGS.items():
        raw = row.get(field, "")
        if raw and raw != "a":  # Some records have placeholder "a"
            for name in parse_name_variants(raw):
                if field == "greek_unicode":
                    add_toponym(name, greek_field_lang(name))
                else:
                    add_toponym(name, lang)

    # Ethnicon (inhabitants' name) — useful for search but different kind
    if row["ethnicon"]:
        for name in parse_name_variants(row["ethnicon"]):
            add_toponym(name, "und")

    if not toponyms:
        add_toponym(title, "und")

    # ---- Document ----
    doc: dict = {
        "place_id": place_id,
        "title": title,
        "toponyms": toponyms,
    }

    # ---- Geometry (optional) ----
    if coords:
        lon, lat = coords
        # Build the entry via enrich_geometry like every other authority: it is
        # what rounds the coordinates, and what writes `bounds` and `has_geom`.
        # Hand-rolling the dict here left all 24,538 tm geometries without a
        # `bounds` (place#145) — the field the gateway's region builder uses for
        # its bbox gate, and the one recompute_h3_index reads to decide whether a
        # feature is sub-cell. h3 fields are added later by `h3_stage`.
        geom_entry = enrich_geometry({"type": "Point", "coordinates": [lon, lat]},
                                     timespans=timespans or None)
        if geom_entry:
            doc["geometries"] = [geom_entry]

    # ---- Country codes ----
    ccode = country_to_ccode(row["country"])
    if ccode:
        doc["ccodes"] = [ccode]

    # ---- Types ----
    type_entry = parse_status(row["status"])
    if type_entry:
        doc["types"] = [type_entry]
    else:
        doc["types"] = [{"identifier": "place", "label": "trismegistos", "sourceLabel": "tm-geo"}]

    # ---- Relations & Links from georelations ----
    # WHG authority partners become relations (sameAs); others become links
    rel_list = []
    link_list = []

    for partner, partner_id in relations:
        if partner == "pleiades":
            rel_list.append({
                "relation_type": "sameAs",
                "related_place_id": f"pl:{partner_id}",
                "label": "Pleiades",
            })
        elif partner == "geonames":
            rel_list.append({
                "relation_type": "sameAs",
                "related_place_id": f"gn:{partner_id}",
                "label": "GeoNames",
            })
        elif partner == "wikidata":
            rel_list.append({
                "relation_type": "sameAs",
                "related_place_id": f"wd:{partner_id}",
                "label": "Wikidata",
            })
        else:
            # External links for non-WHG partners
            link_list.append({
                "type": partner,
                "identifier": str(partner_id),
            })

    if rel_list:
        doc["relations"] = rel_list
    if link_list:
        doc["links"] = link_list

    return doc


def load_georelations(conn: sqlite3.Connection) -> dict[int, list[tuple[str, str]]]:
    """Load all georelations into a dict keyed by tm_geo_id."""
    cur = conn.cursor()
    cur.execute("SELECT tm_geo_id, partner, partner_id FROM georelations ORDER BY tm_geo_id")

    rels: dict[int, list[tuple[str, str]]] = {}
    for tm_id, partner, partner_id in cur:
        rels.setdefault(tm_id, []).append((partner, partner_id))

    return rels


def stage_trismegistos():
    """Read TM SQLite database and write staged place docs."""
    if not DB_FILE.exists():
        print(f"ERROR: Database not found: {DB_FILE}")
        print("Run 'python -m authorities.trismegistos.build_database' first.")
        sys.exit(1)

    conn = sqlite3.connect(str(DB_FILE))
    conn.row_factory = sqlite3.Row

    print("Loading georelations...")
    georelations = load_georelations(conn)
    print(f"  {sum(len(v) for v in georelations.values()):,} links for "
          f"{len(georelations):,} places")

    cur = conn.cursor()
    cur.execute("""
        SELECT COUNT(*) FROM geo
        WHERE country != 'ghost name'
    """)
    total = cur.fetchone()[0]
    print(f"\nStaging {total:,} TM places")

    cur.execute("""
        SELECT * FROM geo
        WHERE country != 'ghost name'
        ORDER BY tm_geo_id
    """)

    staged = 0
    skipped = 0
    with_geometry = 0
    without_geometry = 0
    start_time = time.time()

    for row in cur:
        row_dict = dict(row)
        tm_id = row_dict["tm_geo_id"]

        try:
            rels = georelations.get(tm_id, [])
            doc = build_place_doc(row_dict, rels)
            if doc.get("geometries"):
                with_geometry += 1
            else:
                without_geometry += 1

            write_staged_place_doc(NAMESPACE, doc)
            staged += 1

            if staged % 1000 == 0:
                elapsed = time.time() - start_time
                rate = staged / elapsed if elapsed > 0 else 0
                sys.stdout.write(
                    f"\r  {staged:,}/{total:,} staged ({rate:.0f}/s)"
                )
                sys.stdout.flush()

        except Exception as e:
            print(f"\nError processing TM {tm_id}: {e}")
            skipped += 1
            continue

    conn.close()
    elapsed = time.time() - start_time

    print(f"\n\n{'=' * 60}")
    print(f"  TRISMEGISTOS STAGING COMPLETE")
    print(f"{'=' * 60}")
    print(f"  Staged:   {staged:,}")
    print(f"  Skipped:  {skipped:,}")
    print(f"  With geometry:    {with_geometry:,}")
    print(f"  Without geometry: {without_geometry:,}")
    print(f"  Time:     {elapsed:.0f}s ({elapsed / 60:.1f}m)")
    if elapsed > 0:
        print(f"  Rate:     {staged / elapsed:.0f} docs/s")
    print()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Stage Trismegistos Geo places")
    args = parser.parse_args()

    print("=" * 60)
    print("TRISMEGISTOS GEO PLACES STAGING")
    print("=" * 60)
    print(f"Source: {DB_FILE}")
    print()

    stage_trismegistos()
    print("COMPLETE")




