"""Batch 12 — TGN ↔ Wikidata hard links (place#259).

Getty's export carries no Wikidata link, so the only assertion available is
Wikidata's P1667 (Getty TGN ID), which ``authorities/wikidata-places.py``
writes to ``WIKIDATA_TGN_FILE`` as ``{qid, tgn_id, mapping_type}`` rows. A
P1667 statement alone is not enough to lend geometry across, so each pairing is
tested against the staged ``final/`` records of ``wd`` and ``tgn``. This must
run after the ``wd`` geoshape merge.

A row is dropped if its P4390 mapping type is neither absent, exact nor close,
or if either record is absent. Over the surviving pairings:

* ``exactMatch`` — 1:1, a shared normalised toponym, coordinates agree, and the
  mapping type is absent or exact.
* ``closeMatch`` — otherwise, the name or the coordinate test passes.
* no edge — both fail; the row is written to the rejects file.

Never ``sameAs``.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterator

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from clustering.sqlite_overlay import builder, insert_rows
from processing.settings import STAGED_BASE_DIR, WIKIDATA_TGN_FILE


_SOURCE_CATEGORY = "authority"
_SOURCE_ID = "wd"

EXACT_MATCH_QID = "Q39893449"
CLOSE_MATCH_QID = "Q39893184"

MAX_POINT_KM = 10.0
MIN_PAD_DEG = 0.05
PAD_FRACTION = 0.10

_COLUMNS = ("place_id", "toponyms", "geometries")


class MissingInput(RuntimeError):
    """An input is absent or unusable; harvesting would report a false zero."""


# ---------------------------------------------------------------------------
# Tests on a pair of records
# ---------------------------------------------------------------------------


def normalise_name(name: str) -> str:
    """NFKC, casefold, strip diacritics, punctuation to space, collapse.

    Marks are stripped only from Latin, Greek and Cyrillic letters: in scripts
    such as Devanagari or Thai they are vowels, and dropping them would make
    different names equal.
    """
    text = unicodedata.normalize("NFKC", name).casefold()
    chars = []
    strip = False
    for ch in unicodedata.normalize("NFD", text):
        category = unicodedata.category(ch)
        if category.startswith("M"):
            if strip:
                continue
        else:
            strip = unicodedata.name(ch, "").startswith(("LATIN", "GREEK", "CYRILLIC"))
        chars.append(" " if category.startswith("P") else ch)
    return " ".join(unicodedata.normalize("NFC", "".join(chars)).split())


def haversine_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Great-circle distance between two ``(lon, lat)`` points."""
    lon1, lat1, lon2, lat2 = map(math.radians, (*a, *b))
    h = (math.sin((lat2 - lat1) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2)
    return 2 * 6371.0088 * math.asin(min(1.0, math.sqrt(h)))


def point_in_padded_bounds(point: tuple[float, float],
                           bounds: list[float]) -> bool | None:
    """Is ``(lon, lat)`` inside ``[minLon, minLat, maxLon, maxLat]``, padded?

    ``minLon > maxLon`` is read as a box crossing the antimeridian. A box wider
    than 180 degrees returns None: a min/max box over a geometry split at the
    antimeridian looks like that, and would contain almost any longitude.
    """
    min_lon, min_lat, max_lon, max_lat = bounds
    width = max_lon - min_lon
    if width < 0:
        width += 360.0
    if width > 180.0:
        return None
    pad_lon = max(MIN_PAD_DEG, PAD_FRACTION * width)
    pad_lat = max(MIN_PAD_DEG, PAD_FRACTION * (max_lat - min_lat))
    lon, lat = point
    if not min_lat - pad_lat <= lat <= max_lat + pad_lat:
        return False
    return (lon - (min_lon - pad_lon)) % 360.0 <= width + 2 * pad_lon


def coordinate_test(wd: dict, tgn: dict) -> tuple[bool, bool]:
    """``(passed, failed_for_antimeridian)``."""
    if wd["is_area"]:
        unsafe = False
        for point in tgn["points"]:
            for bounds in wd["area_bounds"]:
                inside = point_in_padded_bounds(point, bounds)
                if inside:
                    return True, False
                unsafe = unsafe or inside is None
        return False, unsafe
    return any(haversine_km(a, b) <= MAX_POINT_KM
               for a in wd["points"] for b in tgn["points"]), False


def _project(doc: dict) -> dict:
    """The parts of a staged document the two tests need."""
    names = set()
    for toponym in doc.get("toponyms") or []:
        toponym_id = (toponym or {}).get("toponym_id") or ""
        name = normalise_name(toponym_id.rsplit("@", 1)[0])
        if name:
            names.add(name)
    points, area_bounds, is_area = [], [], False
    for geom in doc.get("geometries") or []:
        if not geom:
            continue
        rp = geom.get("repr_point") or {}
        if rp.get("lon") is not None and rp.get("lat") is not None:
            points.append((float(rp["lon"]), float(rp["lat"])))
        if geom.get("geom_class") == "area":
            is_area = True
            bounds = geom.get("bounds")
            if bounds and len(bounds) == 4:
                area_bounds.append(bounds)
    return {"names": names, "points": points,
            "area_bounds": area_bounds, "is_area": is_area}


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------


def _final_source(namespace: str, staged_dir: Path) -> Path:
    base = staged_dir / namespace / "final"
    for name in ("places.parquet", "places.jsonl"):
        if (base / name).exists():
            return base / name
    raise MissingInput(f"no staged final/ snapshot for {namespace} under {base}")


def _parquet_has_area(column: pa.ChunkedArray | pa.Array) -> bool:
    if not pa.types.is_list(column.type):
        return False
    entries = pc.list_flatten(column)
    if entries.type.get_field_index("geom_class") < 0:
        return False
    classes = pc.struct_field(entries, "geom_class")
    return bool(pc.any(pc.equal(classes, "area")).as_py())


def load_records(path: Path, wanted: set[str]) -> tuple[dict[str, dict], bool]:
    """``({place_id: projection}, any_area)`` — only ``wanted`` ids are kept;
    ``any_area`` covers the whole snapshot."""
    records: dict[str, dict] = {}
    any_area = False
    if path.suffix == ".parquet":
        parquet = pq.ParquetFile(path)
        present = [c for c in _COLUMNS if c in parquet.schema_arrow.names]
        if "place_id" not in present or "toponyms" not in present:
            raise MissingInput(f"{path} lacks place_id/toponyms columns")
        value_set = pa.array(sorted(wanted), type=pa.string())
        for batch in parquet.iter_batches(batch_size=20_000, columns=present):
            if not any_area and "geometries" in present:
                any_area = _parquet_has_area(batch.column("geometries"))
            mask = pc.is_in(batch.column("place_id"), value_set=value_set)
            for doc in batch.filter(mask).to_pylist():
                records[doc["place_id"]] = _project(doc)
        return records, any_area
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            doc = json.loads(line)
            if not any_area:
                any_area = any(g and g.get("geom_class") == "area"
                               for g in doc.get("geometries") or [])
            if doc.get("place_id") in wanted:
                records[doc["place_id"]] = _project(doc)
    return records, any_area


def read_side_file(path: Path) -> list[dict]:
    if not path.exists():
        raise MissingInput(f"P1667 side file not found: {path}")
    with path.open("r", encoding="utf-8") as fh:
        rows = [json.loads(line) for line in fh if line.strip()]
    if not rows:
        raise MissingInput(f"P1667 side file is empty: {path}")
    return rows


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------


def classify(side_file: Path, staged_dir: Path,
             ) -> tuple[list[dict], list[dict], dict[str, Any]]:
    """Return ``(edge_rows, rejects, report)``."""
    raw = read_side_file(side_file)
    dropped: Counter = Counter()

    mapped = []
    for row in raw:
        if row.get("mapping_type") not in (None, EXACT_MATCH_QID, CLOSE_MATCH_QID):
            dropped["mapping_type"] += 1
            continue
        mapped.append((f"wd:{row['qid']}", f"tgn:{row['tgn_id']}",
                       row.get("mapping_type")))

    wd, any_area = load_records(_final_source("wd", staged_dir),
                                {m[0] for m in mapped})
    if not any_area:
        raise MissingInput(
            "staged wd final/ has no area geometry at all — the geoshape merge "
            "has not landed in it")
    tgn, _ = load_records(_final_source("tgn", staged_dir),
                          {m[1] for m in mapped})

    # One entry per pairing; a close statement outweighs an exact duplicate.
    pairs: dict[tuple[str, str], str | None] = {}
    for wd_id, tgn_id, mapping in mapped:
        if wd_id not in wd:
            dropped["wd_absent"] += 1
        elif tgn_id not in tgn:
            dropped["tgn_absent"] += 1
        elif (wd_id, tgn_id) in pairs:
            dropped["duplicate_pairing"] += 1
            if mapping == CLOSE_MATCH_QID:
                pairs[(wd_id, tgn_id)] = mapping
        else:
            pairs[(wd_id, tgn_id)] = mapping
    if not pairs:
        raise MissingInput(
            f"none of {len(raw):,} P1667 rows survived (dropped: "
            f"{dict(dropped)}) — wrong or truncated staged inputs")

    partners_of_wd, partners_of_tgn = defaultdict(set), defaultdict(set)
    for wd_id, tgn_id in pairs:
        partners_of_wd[wd_id].add(tgn_id)
        partners_of_tgn[tgn_id].add(wd_id)

    edges: list[dict] = []
    rejects: list[dict] = []
    counts: Counter = Counter()
    for (wd_id, tgn_id), mapping in sorted(pairs.items()):
        w, t = wd[wd_id], tgn[tgn_id]
        one_to_one = len(partners_of_wd[wd_id]) == 1 and len(partners_of_tgn[tgn_id]) == 1
        name_ok = not w["names"].isdisjoint(t["names"])
        coord_ok, unsafe = coordinate_test(w, t)
        counts["antimeridian_unsafe"] += unsafe
        if not (name_ok or coord_ok):
            counts["rejected"] += 1
            rejects.append({
                "qid": wd_id[3:], "tgn_id": tgn_id[4:], "mapping_type": mapping,
                "one_to_one": one_to_one,
                "reason": ("name_failed;coordinate_antimeridian_unsafe" if unsafe
                           else "name_and_coordinate_failed"),
            })
            continue
        exact = (one_to_one and name_ok and coord_ok
                 and mapping != CLOSE_MATCH_QID)
        relation = "exactMatch" if exact else "closeMatch"
        counts[relation] += 1
        if exact and w["is_area"]:
            counts["exactMatch_wd_area"] += 1
        passed = [label for label, ok in (("name", name_ok),
                                          ("coordinate", coord_ok),
                                          ("1:1", one_to_one)) if ok]
        place_a, place_b = sorted((wd_id, tgn_id))
        edges.append({
            "place_a": place_a,
            "place_b": place_b,
            "relation_type": relation,
            "source_category": _SOURCE_CATEGORY,
            "source_id": _SOURCE_ID,
            "asserted_at": None,
            "justification": f"Wikidata P1667; tests passed: {', '.join(passed)}",
        })

    report = {
        "rows_read": len(raw),
        "dropped": dict(dropped),
        "pairings_tested": len(pairs),
        "rejected": counts["rejected"],
        "closeMatch": counts["closeMatch"],
        "exactMatch": counts["exactMatch"],
        "exactMatch_wd_area": counts["exactMatch_wd_area"],
        "antimeridian_unsafe": counts["antimeridian_unsafe"],
    }
    return edges, rejects, report


# ---------------------------------------------------------------------------
# Driver
# ---------------------------------------------------------------------------


def harvest(
    *,
    db_path: Path,
    side_file: Path | None = None,
    staged_dir: Path | None = None,
    rejects_path: Path | None = None,
    batch_size: int = 5_000,
) -> dict[str, Any]:
    db_path = Path(db_path)
    edges, rejects, report = classify(
        Path(side_file or WIKIDATA_TGN_FILE),
        Path(staged_dir or STAGED_BASE_DIR))
    rejects_path = Path(rejects_path or f"{db_path}.tgn_rejects.jsonl")
    rejects_path.parent.mkdir(parents=True, exist_ok=True)
    with rejects_path.open("w", encoding="utf-8") as fh:
        for row in rejects:
            fh.write(json.dumps(row) + "\n")
    with builder(db_path) as conn:
        report["sqlite"] = insert_rows(conn, edges, batch_size=batch_size)
    report["db_path"] = str(db_path)
    report["rejects_path"] = str(rejects_path)
    return report


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Harvest TGN-Wikidata (P1667) hard links into the SQLite overlay")
    parser.add_argument("--db-path", required=True, help="SQLite output path")
    parser.add_argument("--side-file", help=f"Default: {WIKIDATA_TGN_FILE}")
    parser.add_argument("--staged-dir", help=f"Default: {STAGED_BASE_DIR}")
    parser.add_argument("--rejects-path",
                        help="Default: <db-path>.tgn_rejects.jsonl")
    args = parser.parse_args(argv)
    try:
        report = harvest(db_path=args.db_path, side_file=args.side_file,
                         staged_dir=args.staged_dir,
                         rejects_path=args.rejects_path)
    except MissingInput as exc:
        print(f"REFUSING to harvest TGN links: {exc}", file=sys.stderr)
        sys.exit(1)
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
