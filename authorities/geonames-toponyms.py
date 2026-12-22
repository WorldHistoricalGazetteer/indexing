# authorities/geonames-toponyms.py

"""
Stage GeoNames alternate-names as a Phase 3 update patch.

Reads ``alternateNamesV2.zip`` and emits a per-place patch JSONL at
``staged/gn/update_patch/places.update.jsonl`` consumed by
``processing/update_merge.py``. Each row carries the toponyms to add (as
``toponyms_to_add``), the preferred title (when present), and any
cross-authority relations derived from the ``wkdt`` / ``link`` lines
(``relations_to_add``).

Per Master Plan + Batch 4c Phase 3: this script never contacts
Elasticsearch. The ``update_merge`` stage collapses the patch into the
namespace's ``update_merged/`` snapshot before H3 derivation.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections import defaultdict
from pathlib import Path

from processing.settings import BATCH_SIZE, DATA_DIR, STAGED_BASE_DIR
from processing.staging_contract import UPDATE_PATCH_FILENAME
from processing.temporal import lifespan
from processing.utilities import stream_file


# ----------------------------------------------------------------------------
# Source-line parsing (carried over from the legacy ES path)
# ----------------------------------------------------------------------------


def normalize_lst(name, lang="und"):
    """``name@lang``. Always appends: GeoNames values are bare names, and one
    containing ``@`` ("Ali @ I") was taken as already tagged, which made the
    rest of the name its language. Readers split on the LAST ``@``."""
    if not name:
        return None
    return f"{name}@{lang}"


_YEAR_RE = re.compile(r"^-?\d{1,4}$")
_YEAR_MONTH_RE = re.compile(r"^(\d{4})-?(0[1-9]|1[0-2])$")
_YEAR_MONTH_DAY_RE = re.compile(r"^(\d{4})-?(0[1-9]|1[0-2])-?(0[1-9]|[12]\d|3[01])$")


def parse_year(year_str):
    """Parse a GeoNames alternate-name ``from``/``to`` value into a year.

    The columns are free text. Most values are a bare year (``1950``, and
    negative years), but dates also occur: ``YYYYMM`` (``196411``),
    ``YYYYMMDD`` (``20260927``), and hyphenated ``YYYY-MM[-DD]``. A bare
    ``int()`` read those as the years 196411 and 20260927 (place#288: 601
    start years above 2027 and 245 end years, 241 above 100,000, in the live
    ``gn`` toponyms). A date is reduced to its year; anything that is not a
    year or a recognisable date is ``None`` rather than a number.
    """
    if not year_str:
        return None
    text = year_str.strip()
    if not text:
        return None
    if _YEAR_RE.match(text):
        return int(text)
    for rx in (_YEAR_MONTH_DAY_RE, _YEAR_MONTH_RE):
        m = rx.match(text)
        if m:
            return int(m.group(1))
    return None


#: ``isolanguage`` values that mark an identifier, not a name. The last four were
#: indexed as toponyms (place#249): lauc 71,605, uicn 10,649, geoid 939 and
#: nuts 629 in the live index, all bare codes.
NON_NAME_CODES = frozenset({
    "post", "iata", "icao", "faac", "unlc", "tcid", "abbr",
    "lauc", "uicn", "geoid", "nuts",
})


def parse_alternatename_line(line):
    """Parse one alternateNamesV2 line.

    Returns one of:
    - ``("toponym", lst, timespans_list, is_preferred, place_id)``
    - ``("relation", place_id, relation_dict)``
    - ``(None,)`` for skipped/non-linguistic entries.
    """
    fields = line.split("\t")

    lang_code = fields[2] if len(fields) > 2 else ""
    geoname_id = fields[1]
    value = fields[3] if len(fields) > 3 else ""
    place_id = f"gn:{geoname_id}"

    # Cross-authority: Wikidata QID
    if lang_code == "wkdt" and value:
        return (
            "relation", place_id,
            {
                "relation_type": "sameAs",
                "related_place_id": f"wd:{value}",
                "label": "Wikidata",
            },
        )

    # External link
    if lang_code == "link" and value:
        return (
            "relation", place_id,
            {
                "relation_type": "describedBy",
                "related_place_id": value,
                "label": "External Link",
            },
        )

    # Skip non-linguistic entries (postal codes, airport codes, etc.).
    if lang_code in NON_NAME_CODES:
        return (None,)

    if not value:
        return (None,)

    if lang_code:
        lang_code = lang_code.replace("_", "-")
        lst = normalize_lst(value, lang_code)
    else:
        lst = normalize_lst(value, "und")

    year_from = parse_year(fields[8]) if len(fields) > 8 else None
    year_to = parse_year(fields[9]) if len(fields) > 9 else None

    # GeoNames `from`/`to` bound when a name was in use — a genuine lifespan,
    # so `in` is right. The closure rule matters here though: a name with only
    # a `to` used to get `end.in` and nothing else, and a record with no upper
    # bound on its start can never test as *definitely* alive at any year
    # (place#164). `lifespan` adds `start.latest = to` for that case.
    timespans_list = lifespan(year_from, year_to) or None

    is_preferred = fields[4] == "1" if len(fields) > 4 else False
    return ("toponym", lst, timespans_list, is_preferred, place_id)


# ----------------------------------------------------------------------------
# Patch emission
# ----------------------------------------------------------------------------


def _patch_path() -> Path:
    return Path(STAGED_BASE_DIR) / "gn" / "update_patch" / UPDATE_PATCH_FILENAME


def _flush(buffer: dict, fh) -> int:
    """Write one JSONL row per place_id to ``fh``; return count written."""
    written = 0
    for place_id, data in buffer.items():
        toponyms_to_add = data["toponyms"]
        relations_to_add = data["relations"]
        title = data["title"]
        if not toponyms_to_add and not relations_to_add and not title:
            continue
        row: dict = {"place_id": place_id}
        if title:
            row["title"] = title
        if toponyms_to_add:
            row["toponyms_to_add"] = toponyms_to_add
        if relations_to_add:
            row["relations_to_add"] = relations_to_add
        fh.write(json.dumps(row, ensure_ascii=True) + "\n")
        written += 1
    buffer.clear()
    return written


def stage_alternatenames(file_path: str) -> dict:
    """Stream the alternateNames file, emit one patch row per place.

    Buffer size matches ``BATCH_SIZE`` so memory stays bounded; the same
    ``place_id`` may appear in multiple flush windows when its lines aren't
    contiguous in the source — ``update_merge`` folds those rows on read.
    """
    out_path = _patch_path()
    out_path.parent.mkdir(parents=True, exist_ok=True)

    buffer = defaultdict(
        lambda: {"toponyms": [], "seen": set(), "relations": [], "title": None}
    )
    rows_written = 0
    processed = 0
    skipped = 0

    print("=" * 80)
    print("GEONAMES TOPONYMS — STAGED PATCH EMISSION")
    print("=" * 80)
    print(f"Source: {file_path}")
    print(f"Output: {out_path}")

    with out_path.open("w", encoding="utf-8") as fh:
        # Name the member explicitly: alternateNamesV2.zip also contains
        # iso-languagecodes.txt, whose rows are not places.
        for line in stream_file(file_path, member="alternateNamesV2.txt"):
            if not line or line.startswith("#"):
                continue
            processed += 1
            if processed % 100_000 == 0:
                sys.stdout.write(
                    f"\r  Processed {processed:,} lines | rows {rows_written:,}"
                )
                sys.stdout.flush()

            try:
                result = parse_alternatename_line(line)
            except Exception:
                skipped += 1
                continue

            if result[0] == "toponym":
                _, lst, timespans_list, is_preferred, place_id = result
                if lst is None or lst in buffer[place_id]["seen"]:
                    continue
                buffer[place_id]["seen"].add(lst)
                entry: dict = {"toponym_id": lst}
                if timespans_list:
                    entry["timespans"] = timespans_list
                buffer[place_id]["toponyms"].append(entry)
                if is_preferred and buffer[place_id]["title"] is None:
                    name = lst.split("@")[0] if "@" in lst else lst
                    buffer[place_id]["title"] = name
            elif result[0] == "relation":
                _, place_id, relation = result
                # Cheap dedupe within a flush window; update_merge does the
                # final cross-window dedupe by (relation_type, related_place_id).
                key = (relation["relation_type"], relation["related_place_id"])
                if key in buffer[place_id].setdefault("rel_seen", set()):
                    continue
                buffer[place_id]["rel_seen"].add(key)
                buffer[place_id]["relations"].append(relation)
            else:
                skipped += 1

            if len(buffer) >= BATCH_SIZE:
                rows_written += _flush(buffer, fh)

        rows_written += _flush(buffer, fh)

    print(
        f"\nProcessed {processed:,} lines | skipped {skipped:,} | "
        f"emitted {rows_written:,} patch rows"
    )
    print(f"Patch written: {out_path}")
    return {
        "lines_processed": processed,
        "lines_skipped": skipped,
        "rows_written": rows_written,
        "patch_path": str(out_path),
    }


def main():
    alternatenames_file = os.environ.get(
        "GEONAMES_ALTERNATENAMES_FILE",
        f"{DATA_DIR}/authorities/gn/alternateNamesV2.zip",
    )
    if not os.path.exists(alternatenames_file):
        print(f"ERROR: source not found: {alternatenames_file}", file=sys.stderr)
        sys.exit(1)
    summary = stage_alternatenames(alternatenames_file)
    print(json.dumps(summary, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
