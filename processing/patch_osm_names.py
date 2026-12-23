"""Add the ``name:*`` names an OSM/OHM extract wrongly rejected, without re-extracting.

The extracts of run rebuild-20261222T100000Z used a language filter that refused
``name:ja_kana``, ``name:zh_pinyin``, ``name:ar1`` and the like. This reads the
tags of the same PBF and appends what the current filter accepts and that one did
not. Toponyms take the timespans of the record's primary name, as in the extract.

    osmium tags-filter -R planet.osm.pbf 'nwr/name:*' -o named.osm.pbf
    python -m processing.patch_osm_names collect --namespace osm --pbf named.osm.pbf --out names.jsonl
    python -m processing.patch_osm_names apply --names names.jsonl <stage>/places.jsonl ...
"""

from __future__ import annotations

import argparse
import os
import re
from pathlib import Path

import orjson

from processing import helpers
from processing.staged_parquet import write_parquet_from_jsonl

#: The pattern the affected extracts ran with.
_OLD_SHAPE = re.compile(r'^[A-Za-z]{2,3}(-[A-Za-z0-9]{1,8})*$')
_OLD_NORMALISE = {"simple", "en1", "en2", "en3", "en4"}


def newly_accepted(subkey: str) -> str | None:
    """The language tag for ``name:<subkey>`` if only the current filter takes it."""
    if subkey in _OLD_NORMALISE:
        return None
    base = subkey.split('-')[0].split('_')[0].split(':')[0].lower()
    if _OLD_SHAPE.match(subkey) and base in helpers._LANG_ALLOWLIST:
        return None
    return helpers.language_subtag_or_none(subkey)


def collect(pbf: str, namespace: str, out: str) -> int:
    import osmium

    found = 0
    with open(out, "wb") as f:
        for obj in osmium.FileProcessor(pbf):
            names = []
            for t in obj.tags:
                if t.k.startswith('name:'):
                    lang = newly_accepted(t.k[5:])
                    if lang is not None:
                        names.append(f"{t.v}@{lang}")
            if names:
                pid = f"{namespace}:{obj.type_str()}{obj.id}"
                f.write(orjson.dumps({"place_id": pid, "toponym_ids": names}) + b"\n")
                found += 1
    print(f"collected: {found:,} objects -> {out}")
    return found


def add_names(doc: dict, toponym_ids: list[str]) -> int:
    toponyms = doc.get("toponyms") or []
    have = {t.get("toponym_id") for t in toponyms}
    primary = toponyms[0] if toponyms else {}
    added = 0
    for tid in toponym_ids:
        if tid not in have:
            toponyms.append({**primary, "toponym_id": tid})
            have.add(tid)
            added += 1
    doc["toponyms"] = toponyms
    return added


def apply(names_path: str, targets: list[str]) -> None:
    if helpers._LANG_ALLOWLIST is None:
        raise SystemExit("pycountry unavailable: cannot tell a language from a subkey")
    with open(names_path, "rb") as f:
        patch = {d["place_id"]: d["toponym_ids"] for d in map(orjson.loads, f)}
    for target in map(Path, targets):
        tmp = target.with_name(target.name + ".names_tmp")
        docs = found = added = 0
        with open(target, "rb") as src, open(tmp, "wb") as dst:
            for line in src:
                docs += 1
                doc = orjson.loads(line)
                ids = patch.get(doc["place_id"])
                if ids:
                    found += 1
                    added += add_names(doc, ids)
                    line = orjson.dumps(doc) + b"\n"
                dst.write(line)
        os.replace(tmp, target)
        parquet = target.with_suffix(".parquet")
        if parquet.exists():
            parquet.unlink()  # readers prefer it; a stale one would win
            if not write_parquet_from_jsonl(target, parquet):
                print(f"WARNING: no parquet written for {target}; readers use the jsonl")
        print(f"{target}: docs={docs:,} patched_records={found:,} of {len(patch):,} "
              f"names_added={added:,}", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("collect")
    c.add_argument("--namespace", required=True, choices=["osm", "ohm"])
    c.add_argument("--pbf", required=True)
    c.add_argument("--out", required=True)
    a = sub.add_parser("apply")
    a.add_argument("--names", required=True)
    a.add_argument("targets", nargs="+")
    args = ap.parse_args()
    if args.cmd == "collect":
        collect(args.pbf, args.namespace, args.out)
    else:
        apply(args.names, args.targets)


if __name__ == "__main__":
    main()
