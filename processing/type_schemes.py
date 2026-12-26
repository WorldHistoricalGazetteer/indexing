"""Which vocabulary each ``types[]`` entry comes from (place#305, additive half).

Adds to each entry, where one exists:

* ``scheme``        — the vocabulary's IRI;
* ``schemeVersion`` — only where it is known (none of these vocabularies states
  a version in the data we hold, so today it is never set);
* ``uri``           — the concept's URI;
* ``conceptLabel``  — the concept's human-readable label.

``identifier`` becomes the URI wherever there is one (place#305); the code it
replaces is recovered with :func:`native_identifier`. ``label`` and
``sourceLabel`` are never changed.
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
)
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
    ``Q515``, ``aat:300008347`` (bare digits for TGN).

    ``identifier`` holds the URI since place#305; everything keyed on the code
    (AAT mappings, vocabulary labels, tile properties) reads it through here.
    An entry still carrying a code is returned as it is.
    """
    identifier = str(entry.get("identifier") or "").strip()
    if not identifier.startswith(("http://", "https://")):
        return identifier
    label = entry.get("label")
    source_label = str(entry.get("sourceLabel") or "")
    if label in GEONAMES_FEATURE_CLASSES and "." in source_label:
        return source_label.partition(".")[2]
    if label in ("osm", "ohm") and "=" in source_label:
        return source_label.partition("=")[2]
    if identifier.startswith(AAT_SCHEME):
        tail = identifier[len(AAT_SCHEME):]
        return tail if label == "tgn" else f"aat:{tail}"
    for prefix in (WIKIDATA_SCHEME, PLEIADES_SCHEME + "/"):
        if identifier.startswith(prefix):
            return unquote(identifier[len(prefix):])
    return identifier


def type_scheme(entry: dict, labels: dict, hierarchy) -> tuple[str | None, str | None, str | None]:
    """``(scheme, uri, conceptLabel)`` for one ``types[]`` entry."""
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
    if label == "wikidata" and _QID.match(identifier):
        return WIKIDATA_SCHEME, f"{WIKIDATA_SCHEME}{identifier}", labels.get("wd", {}).get(identifier)
    if label == "pleiades" and identifier:
        return (PLEIADES_SCHEME, f"{PLEIADES_SCHEME}/{quote(identifier)}",
                labels.get("pl", {}).get(identifier))
    if label in GEONAMES_FEATURE_CLASSES:
        fclass, _, code = source_label.partition(".")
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


def add_type_schemes(doc: dict, labels: dict, hierarchy) -> dict:
    """``doc`` with the vocabulary fields on its ``types[]`` and ``identifier``
    set to the URI where there is one (place#305); unchanged (the same object)
    if no entry has any. Idempotent."""
    types = doc.get("types")
    if not isinstance(types, list) or not types:
        return doc
    out, changed = [], False
    for entry in types:
        if isinstance(entry, dict):
            scheme, uri, concept = type_scheme(entry, labels, hierarchy)
            extra = {k: v for k, v in (("scheme", scheme),
                                       ("schemeVersion", SCHEME_VERSIONS.get(scheme)),
                                       ("uri", uri),
                                       ("conceptLabel", concept)) if v}
            if uri:
                extra["identifier"] = uri
            if extra:
                entry = {**entry, **extra}
                changed = True
        out.append(entry)
    return {**doc, "types": out} if changed else doc
