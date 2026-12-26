"""Which vocabulary each ``types[]`` entry comes from (place#305, additive half).

Adds to each entry, where one exists:

* ``scheme``        — the vocabulary's IRI;
* ``schemeVersion`` — only where it is known (none of these vocabularies states
  a version in the data we hold, so today it is never set);
* ``uri``           — the concept's URI;
* ``conceptLabel``  — the concept's human-readable label.

``identifier`` becomes the URI wherever there is one, and ``label`` stops naming
the source: it is the concept's label, else the source's own wording (place#305).
A source category with no vocabulary therefore has no ``identifier``; its wording
is in ``label``. ``sourceLabel`` is never changed. The source's code is recovered
with :func:`native_identifier`.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

from processing.aat_data_lookup import GEONAMES_FEATURE_CLASSES

AAT_SCHEME = "http://vocab.getty.edu/aat/"
WIKIDATA_SCHEME = "http://www.wikidata.org/entity/"
GEONAMES_SCHEME = "https://www.geonames.org/ontology"
OSM_SCHEME = "https://wiki.openstreetmap.org/wiki/Map_features"
PLEIADES_SCHEME = "https://pleiades.stoa.org/vocabularies/place-types"

#: scheme IRI → version, for schemes whose version is known.
SCHEME_VERSIONS: dict[str, str] = {}

_SCHEMES_BY_PREFIX = (
    ("vocab.getty.edu/aat/", AAT_SCHEME),
    ("www.wikidata.org/entity/", WIKIDATA_SCHEME),
    ("www.geonames.org/ontology", GEONAMES_SCHEME),
    ("pleiades.stoa.org/vocabularies/place-types", PLEIADES_SCHEME),
    ("wiki.openstreetmap.org/wiki/Tag:", OSM_SCHEME),
)
OSM_TAG = "https://wiki.openstreetmap.org/wiki/Tag:"
#: ``label`` values that only name the source a type came from.
SOURCE_LABELS = GEONAMES_FEATURE_CLASSES | frozenset({
    "aat", "alcedo", "chgis", "cliopatria", "dgsd", "dplace", "gb1900", "hgis",
    "indexvillaris", "kain_par", "nativeland", "ohm", "osm", "ottgaz", "ottnfs",
    "periodo", "pleiades", "tgn", "trismegistos", "ukhc", "un", "vob_cty",
    "vob_lgd", "vob_rc", "vob_rd", "wikidata",
})
#: GeoNames feature classes, for the records that carry a class and no code.
GEONAMES_CLASS_LABELS = {
    "A": "country, state, region", "H": "stream, lake", "L": "parks, area",
    "P": "city, village", "R": "road, railroad", "S": "spot, building, farm",
    "T": "mountain, hill, rock", "U": "undersea", "V": "forest, heath",
}
_AAT_BARE = re.compile(r"^3\d{8}$")
_AAT_CURIE = re.compile(r"^aat:(\d+)$")
_QID = re.compile(r"^Q\d+$")
#: OSM values that say only "this key applies", so are no label.
_EMPTY_VALUES = frozenset({"yes", "no", "unknown", "user defined", "other"})


def _values(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    return list(data.get("values") or ()) + list(data.get("deprecated") or ())


def load_concept_labels(data_dir: Path) -> dict[str, dict[str, str]]:
    """``{"wd"|"pl"|"gn": {key: label}}`` from the typesystem data files. AAT
    labels come from the hierarchy the enrichment already loads."""
    data_dir = Path(data_dir)
    labels = {
        key: {str(v["value"]): v["label"] for v in _values(data_dir / name)
              if v.get("value") and v.get("label")}
        for key, name in (("wd", "wikidata.json"), ("pl", "pleiades.json"))
    }
    gn: dict[str, str] = {}
    path = data_dir / "geonames.json"
    if path.exists():
        for fclass, block in json.loads(path.read_text(encoding="utf-8")).items():
            if isinstance(block, dict):
                for v in block.get("values") or ():
                    if v.get("value") and v.get("name"):
                        gn[f"{fclass}.{v['value']}"] = v["name"]
    labels["gn"] = gn
    return labels


def _aat(aat_id: str, hierarchy) -> tuple[str, str, str | None]:
    label = ((hierarchy or {}).get(int(aat_id)) or {}).get("label_en")
    return AAT_SCHEME, f"{AAT_SCHEME}{aat_id}", label


def native_identifier(entry: dict) -> str:
    """The source's own code for a ``types[]`` entry: ``PPL``, ``stream``,
    ``Q515``, ``aat:300008347`` (bare digits for TGN), or a source's category.

    ``identifier`` holds the URI since place#305, and is absent for a category
    with no vocabulary, whose wording is in ``label``. Everything keyed on the
    code (AAT mappings, vocabulary labels, tile properties) reads it through
    here. An entry still carrying a code is returned as it is.
    """
    identifier = str(entry.get("identifier") or "").strip()
    label = str(entry.get("label") or "")
    source_label = str(entry.get("sourceLabel") or "")
    if not identifier:
        return "" if entry.get("uri") or label in SOURCE_LABELS else label
    if not identifier.startswith(("http://", "https://")):
        return identifier
    if identifier.startswith(GEONAMES_SCHEME + "#"):
        tail = unquote(identifier[len(GEONAMES_SCHEME) + 1:])
        return tail.partition(".")[2] or tail
    if identifier.startswith(OSM_TAG):
        if "=" in source_label:
            return source_label.partition("=")[2]
        return unquote(identifier[len(OSM_TAG):]).partition("=")[2]
    if identifier.startswith(AAT_SCHEME):
        tail = identifier[len(AAT_SCHEME):]
        return tail if source_label.startswith("getty-tgn") else f"aat:{tail}"
    for prefix in (WIKIDATA_SCHEME, PLEIADES_SCHEME + "/"):
        if identifier.startswith(prefix):
            return unquote(identifier[len(prefix):])
    return identifier


def type_scheme(entry: dict, labels: dict, hierarchy) -> tuple[str | None, str | None, str | None]:
    """``(scheme, uri, conceptLabel)`` for one ``types[]`` entry."""
    raw = str(entry.get("identifier") or "").strip()
    if entry.get("scheme") and raw.startswith(("http://", "https://")):
        return entry["scheme"], raw, entry.get("conceptLabel")
    identifier = native_identifier(entry)
    label = entry.get("label")
    source_label = str(entry.get("sourceLabel") or "")

    m = _AAT_CURIE.match(identifier)
    if m:
        return _aat(m.group(1), hierarchy)
    if identifier.startswith(("http://", "https://")):
        bare = identifier.split("://", 1)[1]
        for prefix, scheme in _SCHEMES_BY_PREFIX:
            if bare.startswith(prefix):
                if scheme == AAT_SCHEME and bare[len(prefix):].isdigit():
                    return _aat(bare[len(prefix):], hierarchy)
                return scheme, identifier, None
        return None, identifier, None
    # TGN place types ARE AAT concepts.
    if label in ("tgn", "aat") and identifier.isdigit():
        return _aat(identifier, hierarchy)
    # Contributed data gives bare AAT ids.
    if label not in SOURCE_LABELS and _AAT_BARE.match(identifier):
        return _aat(identifier, hierarchy)
    if label == "wikidata" and _QID.match(identifier):
        return WIKIDATA_SCHEME, f"{WIKIDATA_SCHEME}{identifier}", labels.get("wd", {}).get(identifier)
    if label == "pleiades" and identifier:
        return (PLEIADES_SCHEME, f"{PLEIADES_SCHEME}/{quote(identifier)}",
                labels.get("pl", {}).get(identifier))
    if label in GEONAMES_FEATURE_CLASSES:
        fclass, _, code = source_label.partition(".")
        if source_label == label and identifier == label:
            return (GEONAMES_SCHEME, f"{GEONAMES_SCHEME}#{label}",
                    GEONAMES_CLASS_LABELS.get(label))
        if fclass == label and code:
            return (GEONAMES_SCHEME, f"{GEONAMES_SCHEME}#{quote(source_label)}",
                    labels.get("gn", {}).get(source_label))
        return None, None, None
    if label in ("osm", "ohm"):
        key, sep, value = source_label.partition("=")
        if not (sep and key and value):
            return None, None, None
        words = value.replace("_", " ").strip()
        concept = None if ";" in value or words in _EMPTY_VALUES else words
        uri = "https://wiki.openstreetmap.org/wiki/Tag:" + quote(
            f"{key}={value.replace(' ', '_')}", safe="=:_-.")
        return OSM_SCHEME, uri, concept
    return None, None, None


def _restated(entry: dict, labels: dict, hierarchy) -> dict:
    """One ``types[]`` entry in its place#305 form."""
    scheme, uri, concept = type_scheme(entry, labels, hierarchy)
    out = dict(entry)
    for key, value in (("scheme", scheme),
                       ("schemeVersion", SCHEME_VERSIONS.get(scheme)),
                       ("uri", uri), ("conceptLabel", concept), ("identifier", uri)):
        if value:
            out[key] = value
    if entry.get("label") in SOURCE_LABELS:
        source_label = str(entry.get("sourceLabel") or "")
        code = native_identifier(entry)
        if entry["label"] in ("osm", "ohm") or entry["label"] in GEONAMES_FEATURE_CLASSES:
            code = source_label or code
        out["label"] = concept or entry.get("conceptLabel") or code or source_label
        # A category with no vocabulary: it is now in ``label``.
        if not uri and out["label"] == out.get("identifier"):
            del out["identifier"]
    if out.get("identifier") == "":
        del out["identifier"]
    return out


def add_type_schemes(doc: dict, labels: dict, hierarchy) -> dict:
    """``doc`` with its ``types[]`` in the place#305 form; unchanged (the same
    object) if nothing differs. Idempotent."""
    types = doc.get("types")
    if not isinstance(types, list) or not types:
        return doc
    out = [_restated(e, labels, hierarchy) if isinstance(e, dict) else e for e in types]
    return {**doc, "types": out} if out != types else doc
