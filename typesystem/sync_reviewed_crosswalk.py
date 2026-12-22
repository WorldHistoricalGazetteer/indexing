"""Make the ``types`` index agree with the crosswalk files (place#402, #142).

The whg3 mapping UI reads and writes ``gn_fcodes`` / ``osm_tags`` / ``ohm_tags``
on the ``types`` index, while enrichment reads ``typesystem/data``. For every
native code the files map, this moves the code onto that concept and off any
other. Codes the files do not map are left as they are. Dry run by default;
stdlib only so it runs on the VM.

    python -m typesystem.sync_reviewed_crosswalk --data-dir DIR [--execute]
"""
from __future__ import annotations

import argparse
import base64
import json
import urllib.request
from pathlib import Path

PASSWORD_FILE = "/ix1/ishi/es/config/elastic.password"
FILES = {"gn_fcodes": "geonames.json", "osm_tags": "osm.json",
         "ohm_tags": "ohm.json"}


def wanted_codes(data: dict) -> dict[str, int]:
    """``{native code: aat_id}`` from a keyed-by-group vocab file."""
    out = {}
    sep = "." if "A" in data else "="
    for group, block in data.items():
        for entry in (block.get("values") or []) if isinstance(block, dict) else []:
            found = entry.get("aat_mapping")
            if found and entry.get("value"):
                out[f"{group}{sep}{entry['value']}"] = int(found["aat_id"])
    return out


def plan(concepts: dict[int, dict], wanted: dict[str, dict[str, int]]) -> dict[int, dict]:
    """``{aat_id: {field: new list}}`` for the concepts that must change."""
    changes: dict[int, dict] = {}
    for field, codes in wanted.items():
        by_concept: dict[int, set] = {}
        for code, aat_id in codes.items():
            by_concept.setdefault(aat_id, set()).add(code)
        for aat_id, row in concepts.items():
            have = set(row.get(field) or [])
            want = (have - codes.keys()) | by_concept.get(aat_id, set())
            if want != have:
                changes.setdefault(aat_id, {})[field] = sorted(want)
    return changes


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data-dir", required=True)
    ap.add_argument("--es-host", default="http://localhost:9201")
    ap.add_argument("--backup", help="write the fields about to change here")
    ap.add_argument("--execute", action="store_true")
    args = ap.parse_args()

    auth = base64.b64encode(
        ("elastic:" + Path(PASSWORD_FILE).read_text().strip()).encode()).decode()

    def call(path, body, ctype="application/json"):
        req = urllib.request.Request(
            f"{args.es_host}/{path}", body.encode(),
            {"Authorization": f"Basic {auth}", "Content-Type": ctype})
        with urllib.request.urlopen(req, timeout=300) as resp:
            return json.load(resp)

    concepts = {}
    page = call("types/_search?scroll=5m", json.dumps(
        {"size": 5000, "_source": ["aat_id", *FILES]}))
    while page["hits"]["hits"]:
        for hit in page["hits"]["hits"]:
            concepts[hit["_source"]["aat_id"]] = dict(hit["_source"], _id=hit["_id"])
        page = call("_search/scroll", json.dumps(
            {"scroll": "5m", "scroll_id": page["_scroll_id"]}))

    wanted = {field: wanted_codes(json.loads(
        (Path(args.data_dir) / name).read_text(encoding="utf-8")))
        for field, name in FILES.items()}
    absent = sorted({i for codes in wanted.values() for i in codes.values()}
                    - concepts.keys())
    if absent:
        raise SystemExit(f"ids not in the types index: {absent}")
    changes = plan(concepts, wanted)
    print(f"{len(concepts):,} concepts read; codes wanted: "
          + ", ".join(f"{f} {len(c)}" for f, c in wanted.items())
          + f"; concepts to change: {len(changes)}")
    if args.backup:
        with open(args.backup, "w", encoding="utf-8") as fh:
            for aat_id, fields in changes.items():
                fh.write(json.dumps({"_id": concepts[aat_id]["_id"], **{
                    f: concepts[aat_id].get(f) or [] for f in fields}}) + "\n")
    if not args.execute:
        print("dry run; nothing written")
        return
    lines = "".join(
        json.dumps({"update": {"_index": "types", "_id": concepts[i]["_id"]}})
        + "\n" + json.dumps({"doc": fields}) + "\n"
        for i, fields in changes.items())
    result = call("_bulk?refresh=true", lines, "application/x-ndjson")
    failed = [i for i in result["items"] if i["update"].get("error")]
    print(f"written: {len(result['items']) - len(failed)}, errors: {len(failed)}")


if __name__ == "__main__":
    main()
