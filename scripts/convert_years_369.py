#!/usr/bin/env python3
"""One-off: move CHGIS, Cliopatria and contributed (whg) years from historical to astronomical (place#369).

``staged NS``  rewrite staged/<NS>/final (run on CRC; keeps .pre369 copies)
``prepare``    save the live documents that change, before and after (on pitt)
``apply``      write the "after" values to the live places index
``revert``     write the "before" values back

``prepare whg``, ``apply whg`` and ``revert whg`` do the same for contributed
records, keeping their own before/after files.

Running ``staged`` twice is refused; ``apply`` and ``revert`` write stored
values, so they can be repeated.
"""

from __future__ import annotations

import base64
import copy
import json
import os
import sys
import urllib.request
from pathlib import Path

NAMESPACES = ("chgis", "clio")
#: Stand-ins for "unknown" in contributed data, not years: left as they are.
PLACEHOLDERS = frozenset({-9999, -10_000, -99_999})
LOGS = Path("/vast/ishi/elastic/logs")


def files(tag):
    stem = "years369" + (f"_{tag}" if tag else "")
    return LOGS / f"{stem}_before.jsonl", LOGS / f"{stem}_after.jsonl"


def shift(node):
    """Add one to every BCE year inside any ``timespans`` list, in place."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "timespans" and isinstance(value, list):
                for span in value:
                    for bound in ("start", "end"):
                        years = span.get(bound) or {}
                        for k, y in years.items():
                            if isinstance(y, int) and -100_000 < y < 0 and y not in PLACEHOLDERS:
                                years[k] = y + 1
                            elif not (y is None or isinstance(y, int)):
                                raise ValueError(f"non-integer year {y!r}")
            else:
                shift(value)
    elif isinstance(node, list):
        for item in node:
            shift(item)
    return node


def close_year_zero(doc):
    """Cliopatria's seven ``ToYear`` 0 polities, staged without an end year."""
    for key in ("toponyms", "geometries"):
        for entry in doc.get(key) or []:
            for span in entry.get("timespans") or []:
                if not (span.get("end") or {}).get("in") and span.get("end") != {"in": 0}:
                    span["end"] = {"in": -1}
    return doc


def staged(namespace):
    from processing.staged_parquet import write_parquet_from_jsonl
    assert namespace in NAMESPACES or namespace == "whg" or namespace.startswith("whg/datasets/")
    final = Path("/vast/ishi/staged") / namespace / "final"
    jsonl, parquet = final / "places.jsonl", final / "places.parquet"
    keep = final / "places.jsonl.pre369"
    if keep.exists():
        sys.exit(f"{keep} exists: already converted")
    os.link(jsonl, keep)
    if parquet.exists():
        os.link(parquet, final / "places.parquet.pre369")
    tmp, docs, changed = final / "places.jsonl.tmp369", 0, 0
    with jsonl.open() as src, tmp.open("w") as out:
        for line in src:
            doc = json.loads(line)
            old = copy.deepcopy(doc)
            if namespace == "clio":
                close_year_zero(doc)
            shift(doc)
            docs += 1
            changed += doc != old
            out.write(json.dumps(doc, ensure_ascii=True) + "\n")
    tmp.replace(jsonl)
    parquet.unlink(missing_ok=True)
    ok = write_parquet_from_jsonl(jsonl, parquet)
    print(f"{namespace}: {changed} of {docs} documents changed; parquet {ok}")


def es(path, body, kind="application/json"):
    password = Path("/ix1/ishi/es/config/elastic.password").read_text().strip()
    request = urllib.request.Request(
        "http://localhost:9201/" + path,
        body if isinstance(body, bytes) else json.dumps(body).encode(),
        {"Content-Type": kind,
         "Authorization": "Basic " + base64.b64encode(f"elastic:{password}".encode()).decode()})
    return json.load(urllib.request.urlopen(request, timeout=120))


def prepare(tag):
    BEFORE, AFTER = files(tag)
    if BEFORE.exists():
        sys.exit(f"{BEFORE} exists: prepare has already run")
    seen = changed = 0
    with BEFORE.open("w") as before, AFTER.open("w") as after:
        for namespace in ((tag,) if tag else NAMESPACES):
            last = None
            while True:
                body = {"size": 2000, "sort": [{"place_id": "asc"}],
                        "query": {"term": {"namespace": namespace}}}
                if last:
                    body["search_after"] = last
                hits = es("places/_search", body)["hits"]["hits"]
                if not hits:
                    break
                last = hits[-1]["sort"]
                for hit in hits:
                    seen += 1
                    new = shift(copy.deepcopy(hit["_source"]))
                    keys = [k for k in new if new[k] != hit["_source"][k]]
                    if keys:
                        changed += 1
                        for out, source in ((before, hit["_source"]), (after, new)):
                            out.write(json.dumps({"_id": hit["_id"], "_index": hit["_index"],
                                                  "doc": {k: source[k] for k in keys}}) + "\n")
    print(f"{changed} of {seen} documents change")


def write(path):
    rows = [json.loads(line) for line in path.open()]
    for i in range(0, len(rows), 200):
        payload = "".join(
            json.dumps({"update": {"_index": r["_index"], "_id": r["_id"]}}) + "\n"
            + json.dumps({"doc": r["doc"]}) + "\n" for r in rows[i:i + 200])
        result = es("_bulk", payload.encode(), "application/x-ndjson")
        if result["errors"]:
            sys.exit(json.dumps(result)[:2000])
    es("places/_refresh", b"")
    print(f"{len(rows)} documents written from {path.name}")


if __name__ == "__main__":
    command = sys.argv[1]
    if command == "staged":
        staged(sys.argv[2])
    else:
        tag = sys.argv[2] if len(sys.argv) > 2 else ""
        if command == "prepare":
            prepare(tag)
        else:
            before, after = files(tag)
            write({"apply": after, "revert": before}[command])
