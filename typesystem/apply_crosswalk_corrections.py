"""Apply the reviewed AAT crosswalk corrections of 2026-12-22 (place#402).

The hand-typed static tables and the label-prefix ("es_fuzzy") matches put
millions of records on the wrong concept (lakes as bays, islands as lakes).
This rewrites ``typesystem/data/*.json`` and the static tables in
``aat_mapper.py`` from the reviewed tables in
``developer/aat-crosswalk-2026-12/``. Idempotent.

``--types-export`` is a JSON-lines dump of the live ``types`` index, used for
terms, paths and the ``wd_qids`` mappings.

    python -m typesystem.apply_crosswalk_corrections --types-export FILE
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
TABLES = HERE.parent / "developer" / "aat-crosswalk-2026-12"
BUILT_ENVIRONMENT = "300264550"
KEEP_FUZZY_OSM = {"natural=coastline", "landuse=construction"}
#: wd ids where the file is right and the types index is not.
WD_KEEP_FILE = {"Q16970", "Q1076486", "Q207326"}


#: Wrong concepts found by checking every remaining id against the live index.
RESIDUAL = {
    "aeroway=aerodrome": 300000681,     # was a guide term; airports
    "building=government": 300005993,   # was absent; government office buildings
    "building=barracks": 300005665,     # was a contagious-diseases guide term
    "building=library": 300006824,      # was "medical buildings"
    "landuse=harbour": 300008678,       # was ports (settlements); harbors
    "building=pagoda": 300004829,       # was absent; pagodas (buildings)
}


def mapping(aat_id, term, confidence="curated", source="review_2026_12"):
    return {"aat_id": aat_id, "aat_term": term,
            "confidence": confidence, "source": source}


def read(name):
    return json.loads((DATA / name).read_text(encoding="utf-8"))


def write(name, data):
    (DATA / name).write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def fix_gn(table):
    data, seen = read("geonames.json"), set()
    for fclass, block in data.items():
        for entry in (block.get("values") or []) if isinstance(block, dict) else []:
            key = f"{fclass}.{entry.get('value', '')}"
            seen.add(key)
            row = table.get(key)
            if row:
                entry["aat_mapping"] = mapping(row["aat_id"], row["aat_term"])
            else:
                entry.pop("aat_mapping", None)
    for key, row in table.items():
        if key in seen:
            continue
        fclass, code = key.split(".", 1)
        data.setdefault(fclass, {}).setdefault("values", []).append(
            {"value": code, "feature_class": fclass,
             "count": row.get("live_count", 0),
             "aat_mapping": mapping(row["aat_id"], row["aat_term"])})
    write("geonames.json", data)


def fix_tags(name, count_key, corrections, types):
    data, seen = read(name), set()
    for tag, block in data.items():
        if tag.startswith("_") or not isinstance(block, dict):
            continue
        for entry in block.get("values") or []:
            key = f"{tag}={entry.get('value', '')}"
            seen.add(key)
            if key in corrections:
                row = corrections[key]
                entry["aat_mapping"] = mapping(row["aat_id"], row["aat_term"])
                continue
            current = entry.get("aat_mapping")
            if not current:
                continue
            conf = current.get("confidence")
            path = (types.get(current.get("aat_id")) or {}).get("path", "")
            if ((conf == "es_fuzzy" and key not in KEEP_FUZZY_OSM)
                    or (conf == "es_exact"
                        and not path.startswith(BUILT_ENVIRONMENT))):
                del entry["aat_mapping"]
    for key, row in corrections.items():
        if key in seen or not row.get(count_key):
            continue
        tag, value = key.split("=", 1)
        data.setdefault(tag, {}).setdefault("values", []).append(
            {"value": value, "count": row[count_key],
             "aat_mapping": mapping(row["aat_id"], row["aat_term"])})
    write(name, data)


def fix_flat(name, qid_map=None, types=None):
    data = read(name)
    for entry in (data.get("values") or []) + (data.get("deprecated") or []):
        key = str(entry.get("value") or entry.get("identifier"))
        if (entry.get("aat_mapping") or {}).get("confidence") == "es_fuzzy":
            del entry["aat_mapping"]
        if qid_map and key in qid_map and key not in WD_KEEP_FILE:
            aat_id = qid_map[key]
            entry["aat_mapping"] = mapping(
                aat_id, types[aat_id]["term"], source="types_index")
    write(name, data)


def usable(row):
    """A real concept: present, not a guide term or hierarchy node."""
    return bool(row) and not row["term"].startswith("<") \
        and "hierarchy name" not in row["term"]


def settle_file(name, types):
    """Make every stored term the live one; drop ids that are not concepts."""
    def visit(node, tag=None):
        if isinstance(node, dict):
            current = node.get("aat_mapping")
            if current:
                key = f"{tag}={node.get('value')}"
                aat_id = RESIDUAL.get(key, int(current["aat_id"]))
                if usable(types.get(aat_id)):
                    current["aat_id"] = aat_id
                    current["aat_term"] = types[aat_id]["term"]
                else:
                    del node["aat_mapping"]
            for k, v in node.items():
                if k != "aat_mapping":
                    visit(v, k if k not in ("values",) else tag)
        elif isinstance(node, list):
            for item in node:
                visit(item, tag)
    data = read(name)
    visit(data)
    write(name, data)


def fix_static_table(source, name, rows, drop_unlisted, types):
    """Rewrite one ``NAME = {...}`` literal in aat_mapper.py."""
    start = source.index(f"\n{name} = {{")
    end = source.index("\n}\n", start) + 3
    namespace: dict = {}
    exec(source[start:end], namespace)  # a literal from our own module
    table = dict(namespace[name])
    for key in list(table):
        if key in rows:
            table[key] = (rows[key]["aat_id"], rows[key]["aat_term"])
        elif drop_unlisted:
            del table[key]
    for key, row in rows.items():
        table[key] = (row["aat_id"], row["aat_term"])
    for key, (aat_id, _) in list(table.items()):
        aat_id = RESIDUAL.get(key, aat_id)
        if usable(types.get(aat_id)):
            table[key] = (aat_id, types[aat_id]["term"])
        else:
            del table[key]
    body = "".join(f"    {k!r}: ({v[0]}, {v[1]!r}),\n" for k, v in table.items())
    return source[:start] + f"\n{name} = {{\n{body}}}\n" + source[end:]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--types-export", required=True)
    args = ap.parse_args()

    types = {}
    with open(args.types_export, encoding="utf-8") as fh:
        for line in fh:
            row = json.loads(line)
            types[row["aat_id"]] = row
    qid_map: dict[str, int] = {}
    for aat_id, row in sorted(types.items()):
        for qid in row.get("wd_qids") or []:
            if qid in qid_map:
                print(f"wd {qid}: two concepts, keeping {qid_map[qid]} not {aat_id}")
            else:
                qid_map[qid] = aat_id

    gn = json.loads((TABLES / "gn_crosswalk_proposed.json").read_text())
    osm = json.loads((TABLES / "osm_ohm_corrections.json").read_text())
    fix_gn(gn)
    fix_tags("osm.json", "osm_live", osm, types)
    fix_tags("ohm.json", "ohm_live", osm, types)
    fix_flat("wikidata.json", qid_map, types)
    fix_flat("pleiades.json")

    for name in ("geonames.json", "osm.json", "ohm.json", "wikidata.json",
                 "pleiades.json"):
        settle_file(name, types)

    mapper = HERE / "aat_mapper.py"
    source = mapper.read_text(encoding="utf-8")
    source = fix_static_table(source, "GEONAMES_STATIC_MAPPINGS", gn, True, types)
    source = fix_static_table(source, "OSM_OHM_STATIC_MAPPINGS", osm, False, types)
    source = fix_static_table(source, "PLEIADES_STATIC_MAPPINGS", {}, False, types)
    mapper.write_text(source, encoding="utf-8")


if __name__ == "__main__":
    main()
