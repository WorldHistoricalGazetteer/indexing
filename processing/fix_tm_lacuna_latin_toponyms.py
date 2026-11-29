#!/usr/bin/env python
"""One-off remediation (place#315): remove Trismegistos lacuna "names" and
re-tag the two Latin names TM keeps in its Greek field, in the LIVE indexes.

The extractor fix (``authorities/trismegistos/places.py``: ``is_lacuna`` and
``greek_field_lang``) stops a re-ingest producing these toponyms. This script
corrects what the current generation already holds, in place (no reindex, no
alias swap):

* **toponyms index** (``_id = toponym_id``, ``attestations[]`` of place_ids).
  For every toponym whose name is only a lacuna (``[ ]``, ``.[ ]``, ``...``,
  ``[ ]...``) and every Latin ``X@grc`` that ``greek_field_lang`` re-tags as
  ``la``, the ``tm:`` attestations are stripped. A toponym left with NO
  attestation is deleted; one still attested by another namespace (``...@``
  is also an OSM value) keeps its doc and loses only ``tm``. Each Latin
  attestation is moved to ``X@la`` — created if absent (WITHOUT an embedding,
  like ``index_namespace`` creates new toponyms: it needs the Symphonym
  backfill to become fuzzy-searchable), augmented if present.
* **places index** (``_id = place_id``, nested ``toponyms[].toponym_id``).
  Each affected ``tm:`` place loses its lacuna toponym entries and has its
  Latin ``X@grc`` entry re-tagged ``X@la`` (label unchanged). Written as a
  partial-doc ``_bulk`` *update* — never ``_update_by_query`` and never a
  full ``index`` op, both of which run the ``extract_namespace`` default
  pipeline and rewrite labels (see ``fix_dangling_has_geom``).

Safety:

* **Dry-run by default.** Without ``--apply`` it only reads and prints the plan.
* **Refuses on drift.** The plan found live must equal ``EXPECTED_TOPONYMS`` and
  ``EXPECTED_PLACES`` exactly (ids, actions and attestation sets), and every
  checked place's resulting toponym ids must equal what a re-ingest would
  store: the FIXED extractor's output from ``tm_geo.db`` passed through a port
  of the places pipeline's toponym processor. Which port is ``--pipeline``:
  ``legacy`` (default) for a places generation built before the pipeline
  stopped cutting names (2026-11-29; the generation this was measured
  against), ``current`` for one built after. Any difference — more, fewer,
  or different — exits 2 having written nothing. Edit the constants only
  after reviewing why the live index differs.
* **Backup first.** ``--apply`` writes the full ``_source`` (embeddings and
  geometries included) of every doc it will touch, plus the ids it will
  create, to ``--backup-dir`` and reads the file back before any write.
  ``--restore <backup.jsonl>`` puts those docs back and deletes the created ids.
* **Optimistic concurrency.** Every write carries the ``if_seq_no`` /
  ``if_primary_term`` read at plan time, so a doc changed since is a conflict
  (reported, not overwritten).
* **Verifies after.** Both indexes are refreshed and the plan re-computed;
  it must be empty.

Usage (on pitt, from the repo root)::

    python -m processing.fix_tm_lacuna_latin_toponyms                # dry run
    python -m processing.fix_tm_lacuna_latin_toponyms --apply \\
        --backup-dir /vast/ishi/backups/place315
    python -m processing.fix_tm_lacuna_latin_toponyms \\
        --restore /vast/ishi/backups/place315/<stamp>.jsonl

After ``--apply``: run the Symphonym backfill for the two new ``@la``
toponyms (``phonetics.inference.backfill_embeddings export --namespace tm``,
``compute`` on a CRC GPU node, ``index`` on pitt).
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

from processing.toponym_forms import (
    legacy_places_pipeline_ids,
    places_pipeline_ids,
)
from authorities.trismegistos.places import (
    DB_FILE,
    build_place_doc,
    greek_field_lang,
    is_lacuna,
)

NS = "tm"
NS_PREFIX = f"{NS}:"
PLACES_ALIAS = "places"
TOPONYMS_ALIAS = "toponyms"
DEFAULT_ES_HOST = "http://localhost:9201"

_TM_10_DOTS = frozenset({"tm:10792", "tm:10802", "tm:11384", "tm:11385",
                         "tm:11433", "tm:11547"})

# toponym_id -> (action, tm attestations it concerns). Measured live
# 2026-11-29 against toponyms_v8-20260914t120000z; the four the issue names
# are the first four.
#   delete  strip tm, nothing else attests it -> delete the doc
#   strip   strip tm, other namespaces still attest it -> update the doc
#   create  add these tm attestations to a doc that does not exist yet
#   augment add these tm attestations to an existing doc
EXPECTED_TOPONYMS: dict[str, tuple[str, frozenset[str]]] = {
    "[ ]@grc": ("delete", frozenset({"tm:8783"})),
    ".[ ]@grc": ("delete", frozenset({"tm:11654"})),
    "templum Mercurii@grc": ("delete", frozenset({"tm:66146"})),
    "mons Arueri@grc": ("delete", frozenset({"tm:66147"})),
    "templum Mercurii@la": ("create", frozenset({"tm:66146"})),
    "mons Arueri@la": ("create", frozenset({"tm:66147"})),
    "[ ]@": ("delete", frozenset({"tm:8783", "tm:42654"})),
    ".[ ]@": ("delete", frozenset({"tm:11654"})),
    "[ ]@la": ("delete", frozenset({"tm:42522", "tm:42654"})),
    "[ ]...@": ("delete", frozenset({"tm:10623"})),
    "[ ]...@egy": ("delete", frozenset({"tm:10623"})),
    "...@egy": ("delete", _TM_10_DOTS),
    "...@": ("strip", _TM_10_DOTS),  # also attested by osm: — doc kept
}

EXPECTED_PLACES: frozenset[str] = frozenset({
    "tm:8783", "tm:10623", "tm:10792", "tm:10802", "tm:11384", "tm:11385",
    "tm:11433", "tm:11547", "tm:42522", "tm:42654",
    "tm:66146", "tm:66147",
})
# NOT in EXPECTED_PLACES, deliberately (as measured on a LEGACY-pipeline
# places generation; a generation built by the current pipeline keeps raw ids):
#   tm:11654 (".[ ]") — its places doc already has NO toponyms: the legacy places
#     pipeline truncated ".[ ]" to "." and dropped it (< 2 chars). Only its
#     toponyms-index attestations need removing.
#   tm:9615, tm:9810, tm:58595, tm:58596 — places-index ids such as "...@grc"
#     are the legacy PIPELINE's truncation of real partial names ("...[ ] κλῆρος"),
#     not lacunae; the script checks them and leaves them as a (legacy-pipeline)
#     re-ingest would.

# A regexp over name.keyword that over-selects lacuna candidates (every value
# made only of these characters); ``is_lacuna`` is the actual test.
_LACUNA_REGEXP = "[\\[\\]⟦⟧⟨⟩().…·? ]+"


# ---------------------------------------------------------------------------
# Pure planning (no ES) — unit-tested
# ---------------------------------------------------------------------------

def split_tid(tid: str) -> tuple[str, str]:
    """``name@lang`` → (name, lang), splitting on the LAST ``@``."""
    at = tid.rfind("@")
    return (tid, "") if at < 0 else (tid[:at], tid[at + 1:])


def classify_toponym(tid: str, src: dict) -> str | None:
    """``"lacuna"``, ``"latin"`` or ``None`` for a live toponym doc."""
    name = src.get("name") or split_tid(tid)[0]
    if is_lacuna(name):
        return "lacuna"
    if split_tid(tid)[1] == "grc" and greek_field_lang(name) == "la":
        return "latin"
    return None


def plan_toponyms(hits: dict[str, dict], existing_la: dict[str, dict]) -> dict:
    """Plan toponym-index changes.

    ``hits``: live toponym docs (``_id`` → ``{"_source", "_seq_no",
    "_primary_term"}``) that are candidates; non-candidates are ignored.
    ``existing_la``: the same shape for any ``X@la`` target that exists.

    Returns ``{toponym_id: {"action", "tm", "hit", "new_source"}}``; for
    delete/create ``new_source`` is ``None`` / the doc to create.
    """
    plan: dict[str, dict] = {}
    moves: dict[str, set[str]] = {}   # X@la -> tm place_ids moving to it
    scripts: dict[str, str] = {}      # X@la -> script of the X@grc doc
    for tid, hit in sorted(hits.items()):
        src = hit["_source"]
        kind = classify_toponym(tid, src)
        if kind is None:
            continue
        atts = list(src.get("attestations") or [])
        tm = {a for a in atts if a.startswith(NS_PREFIX)}
        if not tm:
            continue
        rest = [a for a in atts if not a.startswith(NS_PREFIX)]
        if rest:
            namespaces = [n for n in (src.get("namespaces") or []) if n != NS]
            primary = src.get("primary_namespace")
            if primary == NS:
                primary = namespaces[0] if namespaces else None
            new_src = {"attestations": rest, "namespaces": namespaces,
                       "primary_namespace": primary}
            plan[tid] = {"action": "strip", "tm": frozenset(tm), "hit": hit,
                         "new_source": new_src}
        else:
            plan[tid] = {"action": "delete", "tm": frozenset(tm), "hit": hit,
                         "new_source": None}
        if kind == "latin":
            name = src.get("name") or split_tid(tid)[0]
            moves.setdefault(f"{name}@la", set()).update(tm)
            scripts.setdefault(f"{name}@la", src.get("script") or "")
    for la_tid, pids in sorted(moves.items()):
        tm = frozenset(pids)
        script = scripts.get(la_tid)
        hit = existing_la.get(la_tid)
        if hit is None:
            name = split_tid(la_tid)[0]
            plan[la_tid] = {"action": "create", "tm": tm, "hit": None,
                            "new_source": {
                                "name": name, "lang": "la", "lang_variant": None,
                                "script": script or None, "namespaces": [NS],
                                "primary_namespace": NS,
                                "attestations": sorted(tm),
                            }}
        else:
            src = hit["_source"]
            atts = list(src.get("attestations") or [])
            atts += [a for a in sorted(tm) if a not in atts]
            namespaces = list(src.get("namespaces") or [])
            if NS not in namespaces:
                namespaces.append(NS)
            plan[la_tid] = {"action": "augment", "tm": tm, "hit": hit,
                            "new_source": {"attestations": atts,
                                           "namespaces": namespaces}}
    return plan


def _entry_name(t: dict) -> str:
    """The ORIGINAL name of a places-index toponym entry.

    The places index runs the ``extract_namespace`` pipeline, which keeps the
    source name in ``label``. The LEGACY pipeline (every generation built
    before 2026-11-29) also TRUNCATED ``toponym_id`` at the first
    ``(`` / ``[`` / ``{`` / ``,`` / `` - `` / `` / `` past position 0 (and dropped
    ids shorter than 2 chars). So ``toponym_id`` ``...@grc`` may stand for the
    real partial name ``...[..]ωνος`` — decisions must read ``label``.
    """
    return t.get("label") or split_tid(t.get("toponym_id") or "")[0]


def pipeline_normalise_ids(raw_ids: list[str]) -> list[str]:
    """Python port of the CURRENT ``schemas/places_pipeline.json`` toponym
    processor: the ``toponym_id`` list the places index stores for these raw
    ids (the raw ids, minus malformed/oversize entries and exact duplicates).
    See ``processing.toponym_forms``."""
    return places_pipeline_ids(raw_ids)


def legacy_pipeline_normalise_ids(raw_ids: list[str]) -> list[str]:
    """Python port of the LEGACY places pipeline (cut at ``(``/``[``/``{``/``,``
    /`` - ``/`` / ``, drop < 2 chars, de-dupe on the cut id): what every places
    generation built before 2026-11-29 holds, including the one this script's
    constants were measured against."""
    return legacy_places_pipeline_ids(raw_ids)


#: ``--pipeline`` choices: which port describes the live places generation.
PIPELINE_PORTS = {"legacy": legacy_pipeline_normalise_ids,
                  "current": pipeline_normalise_ids}


def plan_places(place_hits: dict[str, dict], topo_plan: dict) -> dict:
    """Plan places-index changes for the given tm place docs.

    An entry is dropped when its ORIGINAL name (``label``) is a lacuna, and
    re-tagged ``@la`` when the toponym plan moves that place's ``X@grc`` to
    ``X@la``. Pipeline-truncated ids of real partial names are left alone.

    Returns ``{place_id: {"hit", "old_ids", "new_toponyms", "new_ids"}}`` —
    only places whose toponym list actually changes.
    """
    latin_moves: dict[str, set[str]] = {}  # place_id -> {name}
    for tid, p in topo_plan.items():
        if p["action"] in ("create", "augment"):
            for pid in p["tm"]:
                latin_moves.setdefault(pid, set()).add(split_tid(tid)[0])
    out: dict[str, dict] = {}
    for pid, hit in sorted(place_hits.items()):
        tops = hit["_source"].get("toponyms") or []
        new_tops = []
        for t in tops:
            name = _entry_name(t)
            tid_name, lang = split_tid(t.get("toponym_id") or "")
            if is_lacuna(name):
                continue
            if lang == "grc" and name in latin_moves.get(pid, set()):
                t = dict(t, toponym_id=f"{tid_name}@la")
            new_tops.append(t)
        if new_tops != tops:
            out[pid] = {"hit": hit,
                        "old_ids": [t.get("toponym_id") for t in tops],
                        "new_toponyms": new_tops,
                        "new_ids": [t.get("toponym_id") for t in new_tops]}
    return out


def final_place_ids(place_hits: dict[str, dict], places_plan: dict) -> dict[str, list[str]]:
    """Each checked place's toponym ids as they will stand after the plan."""
    out = {}
    for pid, hit in place_hits.items():
        if pid in places_plan:
            out[pid] = list(places_plan[pid]["new_ids"])
        else:
            out[pid] = [t.get("toponym_id") for t in hit["_source"].get("toponyms") or []]
    return out


def check_against_expected(topo_plan: dict, places_plan: dict,
                           final_ids: dict[str, list[str]],
                           extractor_ids: dict[str, list[str]],
                           expected_toponyms=EXPECTED_TOPONYMS,
                           expected_places=EXPECTED_PLACES,
                           normalise=legacy_pipeline_normalise_ids) -> list[str]:
    """Every reason to refuse. Empty list = the plan is exactly the reviewed one.

    ``final_ids``: every CHECKED place (those the toponym plan attests plus any
    tm place found carrying a lacuna-shaped nested id) → its ids after the
    plan. ``extractor_ids``: the FIXED extractor's raw ids for those places;
    each place must end up exactly where a re-ingest would put it, i.e. equal
    to ``normalise(extractor)``. ``normalise`` must be the port of the pipeline
    that BUILT the live places generation (``legacy_pipeline_normalise_ids``
    for the one the constants were measured on); comparing a legacy-built
    index against the current port refuses on every cut id (``...@grc`` vs
    ``...[..]ωνος@grc``), which is the generations differing, not this fix.
    """
    problems: list[str] = []
    got = {tid: (p["action"], p["tm"]) for tid, p in topo_plan.items()}
    for tid in sorted(set(got) | set(expected_toponyms)):
        if got.get(tid) != expected_toponyms.get(tid):
            problems.append(f"toponym {tid!r}: live plan {_fmt(got.get(tid))} "
                            f"!= expected {_fmt(expected_toponyms.get(tid))}")
    if set(places_plan) != set(expected_places):
        problems.append(
            f"places: live plan {len(places_plan)} != expected {len(expected_places)}; "
            f"unexpected={sorted(set(places_plan) - set(expected_places))} "
            f"missing={sorted(set(expected_places) - set(places_plan))}")
    attested = {pid for p in topo_plan.values() for pid in p["tm"]}
    for pid in sorted(attested - set(final_ids)):
        problems.append(f"place {pid}: attested by a planned toponym but not in the places index")
    for pid, ids in sorted(final_ids.items()):
        raw = extractor_ids.get(pid)
        if raw is None:
            problems.append(f"place {pid}: not produced by the extractor from tm_geo.db")
            continue
        want = normalise(raw)
        if sorted(ids) != sorted(want):
            problems.append(f"place {pid}: after plan {sorted(ids)} != re-ingest "
                            f"{sorted(want)} (fixed extractor + places pipeline)")
    return problems


def _fmt(v):
    return "None" if v is None else f"({v[0]}, {sorted(v[1])})"


def extractor_toponym_ids(place_ids, db_file=DB_FILE) -> dict[str, list[str]]:
    """Toponym ids the FIXED extractor produces for these tm place_ids."""
    ids = [int(p.split(":", 1)[1]) for p in place_ids]
    out: dict[str, list[str]] = {}
    if not ids:
        return out
    conn = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        q = f"SELECT * FROM geo WHERE tm_geo_id IN ({','.join('?' * len(ids))})"
        for row in conn.execute(q, ids):
            doc = build_place_doc(dict(row), [])
            out[doc["place_id"]] = [t["toponym_id"] for t in doc["toponyms"]]
    finally:
        conn.close()
    return out


def build_actions(topo_index: str, places_index: str, topo_plan: dict,
                  places_plan: dict, indexed_at: str) -> list[dict]:
    """The ``_bulk`` actions, each guarded by the seq_no/primary_term read at plan time."""
    acts: list[dict] = []
    for tid, p in sorted(topo_plan.items()):
        hit = p["hit"]
        if p["action"] == "create":
            acts.append({"_op_type": "create", "_index": topo_index, "_id": tid,
                         "_source": dict(p["new_source"], indexed_at=indexed_at)})
            continue
        guard = {"if_seq_no": hit["_seq_no"], "if_primary_term": hit["_primary_term"]}
        if p["action"] == "delete":
            acts.append({"_op_type": "delete", "_index": topo_index, "_id": tid, **guard})
        else:  # strip / augment
            acts.append({"_op_type": "update", "_index": topo_index, "_id": tid, **guard,
                         "doc": dict(p["new_source"], indexed_at=indexed_at)})
    for pid, p in sorted(places_plan.items()):
        hit = p["hit"]
        acts.append({"_op_type": "update", "_index": places_index, "_id": pid,
                     "if_seq_no": hit["_seq_no"], "if_primary_term": hit["_primary_term"],
                     "doc": {"toponyms": p["new_toponyms"]}})
    return acts


# ---------------------------------------------------------------------------
# ES I/O (read side used by the dry run)
# ---------------------------------------------------------------------------

def _es_client(host: str):
    from elasticsearch import Elasticsearch
    from processing.index_namespace import _es_basic_auth
    auth = _es_basic_auth()
    return Elasticsearch(host, basic_auth=auth, request_timeout=60) if auth \
        else Elasticsearch(host, request_timeout=60)


def _concrete(es, alias: str) -> str:
    names = list(es.indices.get_alias(name=alias).keys())
    if len(names) != 1:
        raise SystemExit(f"alias {alias!r} resolves to {names}; refusing to guess")
    return names[0]


def _hit(h: dict) -> dict:
    return {"_source": h.get("_source") or {}, "_seq_no": h.get("_seq_no"),
            "_primary_term": h.get("_primary_term")}


def _search_all(es, index: str, query: dict, cap: int = 1000) -> dict[str, dict]:
    r = es.search(index=index, query=query, size=cap, seq_no_primary_term=True,
                  track_total_hits=True)
    total = r["hits"]["total"]["value"]
    if total > cap:
        raise SystemExit(f"{index}: {total} candidates > cap {cap}; this is not the "
                         f"reviewed handful — refusing")
    return {h["_id"]: _hit(h) for h in r["hits"]["hits"]}


def _mget(es, index: str, ids) -> dict[str, dict]:
    ids = sorted(ids)
    if not ids:
        return {}
    r = es.mget(index=index, ids=ids)
    return {d["_id"]: _hit(d) for d in r["docs"] if d.get("found")}


def read_live(es) -> dict:
    topo_index = _concrete(es, TOPONYMS_ALIAS)
    places_index = _concrete(es, PLACES_ALIAS)
    tm_filter = {"prefix": {"attestations": NS_PREFIX}}
    lacuna = _search_all(es, topo_index, {"bool": {"filter": [
        tm_filter, {"regexp": {"name.keyword": _LACUNA_REGEXP}}]}})
    # Latin in grc: grc toponyms attested by tm whose script is not Greek.
    latin_cands = _search_all(es, topo_index, {"bool": {
        "filter": [tm_filter, {"term": {"lang": "grc"}}],
        "must_not": [{"term": {"script": "GREEK"}}]}})
    hits = {**lacuna, **latin_cands}
    la_targets = {f"{(h['_source'].get('name') or split_tid(t)[0])}@la"
                  for t, h in hits.items() if classify_toponym(t, h["_source"]) == "latin"}
    existing_la = _mget(es, topo_index, la_targets)
    topo_plan = plan_toponyms(hits, existing_la)

    # Places: those the toponym plan names, PLUS any tm place whose own nested
    # toponyms look like a lacuna by label (the source name) or by toponym_id
    # (which the legacy places pipeline truncated) — so a places/toponyms index
    # disagreement is checked against the extractor rather than missed.
    pids = {pid for p in topo_plan.values() for pid in p["tm"]}
    nested = _search_all(es, places_index, {"bool": {
        "filter": [{"prefix": {"place_id": NS_PREFIX}}],
        "should": [
            {"nested": {"path": "toponyms", "query": {"regexp": {
                "toponyms.label.keyword": _LACUNA_REGEXP}}}},
            {"nested": {"path": "toponyms", "query": {"regexp": {
                # ``@`` is an operator in Lucene regexp (any string): escape it
                "toponyms.toponym_id": _LACUNA_REGEXP + "\\@.*"}}}},
        ],
        "minimum_should_match": 1}})
    pids |= set(nested)
    place_hits = _mget(es, places_index, pids)
    places_plan = plan_places(place_hits, topo_plan)
    return {"topo_index": topo_index, "places_index": places_index,
            "topo_plan": topo_plan, "places_plan": places_plan,
            "final_ids": final_place_ids(place_hits, places_plan),
            "candidates_seen": len(hits), "nested_seen": len(nested)}


def print_plan(live: dict) -> None:
    tp, pp = live["topo_plan"], live["places_plan"]
    print(f"toponyms index: {live['topo_index']}  "
          f"({live['candidates_seen']} candidate docs read)")
    for tid, p in sorted(tp.items(), key=lambda kv: (kv[1]["action"], kv[0])):
        extra = ""
        if p["action"] == "strip":
            extra = f"  keeps {len(p['new_source']['attestations'])} other attestation(s), " \
                    f"namespaces -> {p['new_source']['namespaces']}"
        if p["action"] == "create":
            extra = "  (no embedding: needs Symphonym backfill)"
        print(f"  {p['action']:<8} {tid!r:<26} tm={sorted(p['tm'])}{extra}")
    print(f"places index: {live['places_index']}  "
          f"({live['nested_seen']} tm places with a nested lacuna toponym)")
    for pid, p in pp.items():
        print(f"  update   {pid:<10} {p['old_ids']} -> {p['new_ids']}")
    for pid, ids in sorted(live["final_ids"].items()):
        if pid not in pp:
            print(f"  as-is    {pid:<10} {ids}  (checked: already what a re-ingest gives)")
    n = {a: sum(1 for p in tp.values() if p["action"] == a)
         for a in ("delete", "strip", "create", "augment")}
    print(f"summary: toponyms delete={n['delete']} strip={n['strip']} "
          f"create={n['create']} augment={n['augment']} "
          f"(of {len(EXPECTED_TOPONYMS)} expected); places update={len(pp)} "
          f"(of {len(EXPECTED_PLACES)} expected)")


# ---------------------------------------------------------------------------
# Write side (only behind --apply / --restore)
# ---------------------------------------------------------------------------

def write_backup(es, backup_dir: Path, live: dict) -> Path:
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = backup_dir / f"place315-{stamp}.jsonl"
    # Re-read FULL sources now, immediately before writing (embeddings and
    # geometries included: a deleted toponym's embedding exists nowhere else).
    topo_ids = [t for t, p in live["topo_plan"].items() if p["hit"] is not None]
    created = [t for t, p in live["topo_plan"].items() if p["action"] == "create"]
    topo_full = _mget(es, live["topo_index"], topo_ids)
    places_full = _mget(es, live["places_index"], live["places_plan"].keys())
    n = 0
    with path.open("x", encoding="utf-8") as fh:
        for kind, idx, docs in (("toponym", live["topo_index"], topo_full),
                                ("place", live["places_index"], places_full)):
            for _id, h in sorted(docs.items()):
                fh.write(json.dumps({"kind": kind, "_index": idx, "_id": _id,
                                     "_seq_no": h["_seq_no"],
                                     "_primary_term": h["_primary_term"],
                                     "_source": h["_source"]}, ensure_ascii=False) + "\n")
                n += 1
        for tid in created:
            fh.write(json.dumps({"kind": "created", "_index": live["topo_index"],
                                 "_id": tid}, ensure_ascii=False) + "\n")
            n += 1
        fh.flush()
        os.fsync(fh.fileno())
    back = sum(1 for _ in path.open(encoding="utf-8"))
    want = len(topo_ids) + len(live["places_plan"]) + len(created)
    if back != n or n != want:
        raise SystemExit(f"backup {path}: wrote {n}, read back {back}, expected {want} — refusing")
    print(f"backup: {path} ({len(topo_full)} toponym docs, {len(places_full)} place docs, "
          f"{len(created)} ids to be created)")
    return path


def _bulk(es, actions) -> int:
    from elasticsearch import helpers
    ok, errors = helpers.bulk(es, actions, raise_on_error=False, raise_on_exception=False)
    print(f"bulk: ok={ok} errors={len(errors)}")
    for e in errors[:20]:
        print("   ", json.dumps(e, ensure_ascii=False)[:300], file=sys.stderr)
    return len(errors)


def restore(es, path: Path) -> int:
    acts = []
    for line in path.open(encoding="utf-8"):
        rec = json.loads(line)
        if rec["kind"] == "created":
            acts.append({"_op_type": "delete", "_index": rec["_index"], "_id": rec["_id"]})
        elif rec["kind"] == "place":
            # partial update, NOT index: an index op runs extract_namespace
            acts.append({"_op_type": "update", "_index": rec["_index"], "_id": rec["_id"],
                         "doc": {"toponyms": rec["_source"].get("toponyms") or []}})
        else:
            acts.append({"_op_type": "index", "_index": rec["_index"], "_id": rec["_id"],
                         "_source": rec["_source"]})
    print(f"restore: {len(acts)} actions from {path}")
    n_err = _bulk(es, acts)
    for idx in sorted({a["_index"] for a in acts}):
        es.indices.refresh(index=idx)
    return 1 if n_err else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--es-host", default=os.environ.get("ES_HOST", DEFAULT_ES_HOST))
    ap.add_argument("--apply", action="store_true", help="WRITE the changes (default: dry run)")
    ap.add_argument("--backup-dir", type=Path, help="required with --apply")
    ap.add_argument("--restore", type=Path, help="restore from a backup written by --apply")
    ap.add_argument("--pipeline", choices=sorted(PIPELINE_PORTS), default="legacy",
                    help="which places-pipeline port built the LIVE places generation "
                         "(default legacy: built before 2026-11-29, ids cut at '(' ',' ...)")
    args = ap.parse_args(argv)

    es = _es_client(args.es_host)
    if args.restore:
        return restore(es, args.restore)
    if args.apply and not args.backup_dir:
        ap.error("--apply requires --backup-dir")

    live = read_live(es)
    print_plan(live)
    attested = {pid for p in live["topo_plan"].values() for pid in p["tm"]}
    extractor = extractor_toponym_ids(set(live["final_ids"]) | attested)
    problems = check_against_expected(live["topo_plan"], live["places_plan"],
                                      live["final_ids"], extractor,
                                      normalise=PIPELINE_PORTS[args.pipeline])
    if problems:
        print("\nREFUSING — the live plan is not the reviewed one:")
        for p in problems:
            print(f"  - {p}")
        return 2
    print("\nplan matches EXPECTED_TOPONYMS / EXPECTED_PLACES and the fixed extractor.")
    if not args.apply:
        print("dry run: nothing written. Re-run with --apply --backup-dir DIR to write.")
        return 0

    write_backup(es, args.backup_dir, live)
    indexed_at = datetime.now(timezone.utc).isoformat()
    acts = build_actions(live["topo_index"], live["places_index"],
                         live["topo_plan"], live["places_plan"], indexed_at)
    n_err = _bulk(es, acts)
    es.indices.refresh(index=live["topo_index"])
    es.indices.refresh(index=live["places_index"])
    after = read_live(es)
    left = len(after["topo_plan"]) + len(after["places_plan"])
    print(f"verify: {left} change(s) still planned after apply (want 0)")
    if n_err or left:
        print("APPLY INCOMPLETE — inspect the errors; --restore the backup if needed.")
        return 1
    print("done. Next: Symphonym backfill for the new @la toponyms.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
