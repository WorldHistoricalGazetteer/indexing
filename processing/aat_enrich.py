#!/usr/bin/env python3
"""Augment staged docs' ``types[]`` with AAT id+path from the data files.

Post-chain stage. Runs between ``ccode_merge`` and ``gazetteer_temporal_extent``.

Reads ``staged/{ns}/final/places.{parquet|jsonl}``, walks each ``types[]``
entry, and overlays:

* ``aat_ids``   — ``[<aat_id>, …]`` from ``typesystem/data/<vocab>.json``.
* ``aat_paths`` — ``["/300000000/.../<aat_id>", …]`` looked up in
  ``typesystem/data/aat_hierarchy.json``. Stored as keyword for prefix
  hierarchy filters at search time.

Both arrays are parallel: ``len(aat_paths) <= len(aat_ids)`` (an aat_id
without a hierarchy entry contributes only the id; the path slot is omitted
to keep `aat_paths` sane for prefix queries).

It also adds each entry's vocabulary (``scheme``, ``uri``, ``conceptLabel``;
place#305) through :mod:`processing.type_schemes`, for every namespace.

Writes back to ``staged/{ns}/final/places.{jsonl,parquet}`` in place — the
``final/`` snapshot remains the authoritative pre-index dataset, now with
AAT enrichment included. Downstream stages (``temporal_extent``, tile gen,
``index_from_stage``) pick it up automatically.

Why file-based (vs the ES ``processing.aat_lookup`` path): Slurm compute
nodes are firewalled from the production gateway, so ingestion-time
augmentation must read from the shared ``/ix1`` mount. The data files are
refreshed by ``scripts/types.sh --build-vocabs`` on the Pitt VM during the
mass-rebuild prep phase. See ``processing/aat_data_lookup`` for loaders.
"""

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path
from typing import Any, Iterable

import pyarrow.parquet as pq

from processing.aat_data_lookup import (
    load_aat_hierarchy,
    load_all_aat_mappings,
    lookup_key_for_type_entry,
    vocab_for_type_entry,
)
from processing.manual_aat_maps import resolve_manual_aat
from processing.derived_names import add_derived_names
from processing.index_freshness import record_aat_enrich
from processing.type_schemes import (
    add_type_schemes,
    load_concept_labels,
    native_identifier,
)
from processing.settings import (
    STAGED_BASE_DIR,
    STAGED_RUN_MANIFEST_FILE_TEMPLATE,
    STAGED_RUNS_DIR,
)
from processing.staged_parquet import normalize_for_parquet, write_parquet_from_jsonl
from processing.stage_writers import write_runtime_history_event, write_stage_event
from processing.staging_orchestrator import update_namespace_stage_status

# Default location of the typesystem data files. Overridable via
# ``--data-dir`` for tests / dated-snapshot runs.
DEFAULT_DATA_DIR = Path(__file__).resolve().parent.parent / "typesystem" / "data"

# Source-snapshot priority — same cascade as ``gazetteer_temporal_extent``.
# Namespaces that bypass ccode (po — temporal-only; un — supplies ccodes
# itself) never produce ``final/``, so we read from the most-enriched
# upstream snapshot instead. Output always lands in ``final/`` so
# downstream stages (temporal_extent, tile gen, index_from_stage) have a
# single canonical input dir.
_STAGED_SOURCE_PRIORITY = (
    "final",
    "h3_merged",
    "boundary_merged",
    "update_merged",
    "extract",
)


#: Progress cadence for the augmentation loop. aat_enrich streams a whole
#: namespace and then converts JSONL to Parquet, and printed nothing until it
#: finished — so osm and wd ran for half an hour looking identical to a hang,
#: the same ambiguity that nearly cost a healthy H3 job its life. The Parquet
#: step is announced separately because that is where the OOMs land.
_PROGRESS_EVERY = 1_000_000


def _resolve_source_path(namespace: str) -> Path:
    base = Path(STAGED_BASE_DIR) / namespace
    for stage in _STAGED_SOURCE_PRIORITY:
        for filename in ("places.parquet", "places.jsonl"):
            candidate = base / stage / filename
            if candidate.exists():
                return candidate
    raise FileNotFoundError(
        f"No staged snapshot found for namespace '{namespace}' — "
        f"checked {_STAGED_SOURCE_PRIORITY} under {base}"
    )


def _iter_source_docs(namespace: str) -> Iterable[dict[str, Any]]:
    """Stream the namespace's most-enriched snapshot."""
    src = _resolve_source_path(namespace)
    if src.suffix == ".parquet":
        parquet = pq.ParquetFile(src)
        for batch in parquet.iter_batches(batch_size=2000):
            for row in batch.to_pylist():
                if isinstance(row, dict):
                    yield row
        return
    with src.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            yield json.loads(line)


def keep_resolvable_aat_ids(aat_ids, hierarchy) -> list[int]:
    """Filter aat_ids down to those RESOLVABLE in the loaded AAT hierarchy (present in
    the ``types`` index with a preferred term/path).

    This is the guard against crosswalk curation errors: an aat_id that isn't in the
    hierarchy either doesn't exist in Getty AAT (a bad id — e.g. the hand-typed static
    maps that rendered as numeric facet labels) or is a real concept not yet loaded
    into ``types`` (so it couldn't be labelled/filtered anyway). Either way it must not
    reach place docs. Order-preserving + deduped; returns int ids.
    """
    kept: list[int] = []
    seen: set[int] = set()
    for a in aat_ids or ():
        try:
            ai = int(a)
        except (TypeError, ValueError):
            continue
        if ai in hierarchy and ai not in seen:
            kept.append(ai)
            seen.add(ai)
    return kept


def augment_doc(
    doc: dict[str, Any],
    mappings: dict[str, dict[str, list[int]]],
    hierarchy: dict[int, dict[str, Any]],
    namespace: str | None = None,
) -> tuple[dict[str, Any], int, int]:
    """Augment a single doc's ``types[]`` entries.

    Returns ``(new_doc, types_seen, types_augmented)``. The doc is shallow-copied
    only when augmentation actually applies; otherwise the original is returned
    so the JSONL stream stays cheap on docs that contribute no AAT mapping.

    ``namespace`` (for the curated manual map) is taken from the argument if
    given, else derived from the doc's ``namespace`` / ``place_id`` — callers
    that fetch a trimmed ``_source`` (e.g. ``apply_aat_enrich`` requests only
    ``types``) must pass it explicitly.
    """
    types = doc.get("types") or []
    if not isinstance(types, list) or not types:
        return doc, 0, 0

    namespace = (namespace or doc.get("namespace")
                 or (doc.get("place_id", "").split(":", 1)[0] or None))

    new_types: list[dict[str, Any]] = []
    types_seen = 0
    augmented = 0
    changed = False

    for entry in types:
        if not isinstance(entry, dict):
            new_types.append(entry)
            continue
        types_seen += 1
        # Curated manual resolution (see processing.manual_aat_maps): an
        # `aat:<id>` identifier (any ns; LPF contributors supply these), the
        # curated {namespace+identifier} table (ukhc/clio/tm/dgsd/nl/dp/…), or the
        # whg free-text `sourceLabel` map. Injects aat_ids + paths without a
        # generated vocab file and without per-authority-script changes.
        manual = resolve_manual_aat(namespace, native_identifier(entry),
                                    entry.get("sourceLabel"))
        if manual and not entry.get("aat_ids"):
            valid = keep_resolvable_aat_ids(manual, hierarchy)
            if valid:
                new_entry = dict(entry)
                new_entry["aat_ids"] = valid
                paths = [hierarchy[a]["path"] for a in valid
                         if hierarchy.get(a) and hierarchy[a].get("path")]
                if paths:
                    new_entry["aat_paths"] = paths
                new_types.append(new_entry)
                augmented += 1
                changed = True
                continue
        # Path-fill: a type that already carries aat_ids but no aat_paths gets its
        # hierarchy paths here. Covers direct-AAT authorities (ofs/og) whose label
        # ('ottnfs'/'ottgaz') isn't a mapped vocab — their aat_ids are intrinsic, set
        # by the authority script — so they'd otherwise never become hierarchy-
        # searchable. Idempotent for vocab-mapped entries (they already carry paths).
        existing_ids = entry.get("aat_ids")
        if existing_ids and not entry.get("aat_paths"):
            paths = []
            for a in existing_ids:
                try:
                    h = hierarchy.get(int(a))
                except (TypeError, ValueError):
                    h = None
                if h and h.get("path"):
                    paths.append(h["path"])
            if paths:
                new_entry = dict(entry)
                new_entry["aat_paths"] = paths
                new_types.append(new_entry)
                augmented += 1
                changed = True
                continue
        vocab = vocab_for_type_entry(entry.get("label"), namespace)
        if vocab is None:
            new_types.append(entry)
            continue
        key = lookup_key_for_type_entry(vocab, entry)
        if key is None:
            new_types.append(entry)
            continue

        aat_ids = keep_resolvable_aat_ids(mappings.get(vocab, {}).get(key), hierarchy)
        if not aat_ids:
            new_types.append(entry)
            continue

        # Parallel arrays; every id here is hierarchy-resolvable (validated above),
        # so it carries a real term/path and never renders as a numeric facet label.
        aat_paths: list[str] = []
        for aid in aat_ids:
            entry_h = hierarchy.get(aid)
            if entry_h and entry_h.get("path"):
                aat_paths.append(entry_h["path"])

        new_entry = dict(entry)
        new_entry["aat_ids"] = aat_ids
        if aat_paths:
            new_entry["aat_paths"] = aat_paths
        new_types.append(new_entry)
        augmented += 1
        changed = True

    if not changed:
        return doc, types_seen, 0
    new_doc = dict(doc)
    new_doc["types"] = new_types
    return new_doc, types_seen, augmented


#: namespace → the vocab key its ``types[]`` entries resolve through, for
#: namespaces where an empty vocab map means the enrichment silently does
#: nothing. Namespaces absent here either carry no native vocabulary or are
#: enriched from their own ``aat_ids`` at extract time.
_NAMESPACE_VOCAB = {
    "osm": "osm",
    "ohm": "ohm",
    "gn": "gn",
    "wd": "wd",
    "pl": "pleiades",
    "un": "un",
    "chgis": "chgis",
}

#: vocab key → the file that populates it, for the error message.
_VOCAB_FILE = {
    "osm": "osm.json",
    "ohm": "ohm.json",
    "gn": "geonames.json",
    "wd": "wikidata.json",
    "pleiades": "pleiades.json",
    "un": "un.json",
    "chgis": "chgis.json",
}


def _require_vocab_for(namespace: str, mappings: dict, data_dir: Path) -> None:
    """Fail when the vocab this namespace needs loaded empty.

    ``load_all_aat_mappings`` deliberately tolerates a missing vocab file so a
    partial refresh still enriches the vocabs that did refresh — but its
    "logged-by-omission" is not logged anywhere, it just returns ``{}``. For a
    namespace whose types resolve *through* that vocab the result is an
    enrichment pass that reports success, writes every document, and augments
    nothing.

    This is not hypothetical. On 2026-08-02 ``geonames.json``,
    ``wikidata.json`` and ``pleiades.json`` were all absent from
    ``typesystem/data/`` — the pre-rebuild prep phase had never produced them,
    because ``scripts/types.sh`` had been dying on a stale ``REPO_DIR`` since
    the /vast move. ``aat_enrich`` would have run clean over ``gn`` (13.4 M),
    ``wd`` (11.5 M) and ``pl`` and emitted zero AAT ids for any of them.

    A missing vocab for a namespace that needs it is a prep-phase failure, not
    a partial refresh, so it raises.
    """
    vocab = _NAMESPACE_VOCAB.get(namespace)
    if vocab is None:
        return
    if mappings.get(vocab):
        return
    filename = _VOCAB_FILE.get(vocab, f"{vocab}.json")
    raise FileNotFoundError(
        f"AAT vocabulary '{vocab}' is empty for namespace '{namespace}' — "
        f"{data_dir / filename} is missing or has no mappings. Enriching now "
        f"would silently emit zero aat_ids for the whole namespace. Run the "
        f"prep phase first: bash scripts/types.sh --build-vocabs (on the VM, "
        f"which is where ES is reachable)."
    )


def run_aat_enrich(
    *,
    run_id: str,
    namespace: str,
    manifest_path: Path | None = None,
    data_dir: Path = DEFAULT_DATA_DIR,
) -> dict[str, Any]:
    if manifest_path and manifest_path.exists():
        update_namespace_stage_status(manifest_path, namespace, "aat_enrich", "running")

    write_stage_event(
        run_id=run_id,
        namespace=namespace,
        script_id="aat-enrich",
        status="running",
        stage="aat_enrich",
    )
    write_runtime_history_event(
        run_id=run_id,
        event="aat_enrich",
        status="running",
        namespace=namespace,
        stage="aat_enrich",
        slurm_job_id=os.environ.get("SLURM_JOB_ID"),
    )

    started = time.time()

    # Load the lookup tables once. Total memory ~30 MB across the five
    # vocab maps + the hierarchy file; trivial vs the per-doc cost.
    mappings = load_all_aat_mappings(data_dir)
    hierarchy = load_aat_hierarchy(data_dir)
    _require_vocab_for(namespace, mappings, data_dir)
    concept_labels = load_concept_labels(data_dir)

    out_dir = Path(STAGED_BASE_DIR) / namespace / "final"
    out_dir.mkdir(parents=True, exist_ok=True)
    parquet_path = out_dir / "places.parquet"
    jsonl_path = out_dir / "places.jsonl"

    # Write to a sibling temp first so a crash doesn't leave the
    # ``final/places.jsonl`` half-rewritten and lose the prior pipeline output.
    tmp_jsonl = out_dir / "places.jsonl.aat_enrich_tmp"

    docs_seen = 0
    docs_augmented = 0
    types_seen = 0
    types_augmented = 0

    with tmp_jsonl.open("w", encoding="utf-8") as fh:
        for doc in _iter_source_docs(namespace):
            docs_seen += 1
            new_doc, n_seen, n_aug = augment_doc(doc, mappings, hierarchy)
            new_doc = add_type_schemes(new_doc, concept_labels, hierarchy)
            new_doc = add_derived_names(new_doc, namespace)
            if n_aug:
                docs_augmented += 1
            types_seen += n_seen
            types_augmented += n_aug
            fh.write(json.dumps(normalize_for_parquet(new_doc), ensure_ascii=True) + "\n")
            if docs_seen % _PROGRESS_EVERY == 0:
                print(f"  aat_enrich[{namespace}]: {docs_seen:,} docs, "
                      f"{types_augmented:,} types augmented", flush=True)

    tmp_jsonl.replace(jsonl_path)
    print(f"  aat_enrich[{namespace}]: {docs_seen:,} docs, {types_augmented:,} types augmented; converting to Parquet ...", flush=True)
    parquet_written = write_parquet_from_jsonl(jsonl_path, parquet_path)
    print(f"  aat_enrich[{namespace}]: Parquet written", flush=True)

    if not parquet_written:
        # A leftover parquet would outrank the enriched JSONL at every reader.
        parquet_path.unlink(missing_ok=True)
    record_aat_enrich(namespace)

    metrics = {
        "docs_seen": docs_seen,
        "docs_augmented": docs_augmented,
        "types_seen": types_seen,
        "types_augmented": types_augmented,
        "parquet_written": parquet_written,
        "data_dir": str(data_dir),
        "jsonl_path": str(jsonl_path),
        "parquet_path": str(parquet_path),
        "wall_seconds": round(time.time() - started, 1),
    }

    if manifest_path and manifest_path.exists():
        update_namespace_stage_status(
            manifest_path, namespace, "aat_enrich", "completed", metrics=metrics
        )

    write_stage_event(
        run_id=run_id,
        namespace=namespace,
        script_id="aat-enrich",
        status="completed",
        stage="aat_enrich",
        metrics=metrics,
    )
    write_runtime_history_event(
        run_id=run_id,
        event="aat_enrich",
        status="completed",
        namespace=namespace,
        stage="aat_enrich",
        slurm_job_id=os.environ.get("SLURM_JOB_ID"),
        details=metrics,
    )

    return metrics


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Augment staged final/places.jsonl with AAT id + path"
    )
    parser.add_argument("--run-id", required=True, help="Run ID")
    parser.add_argument("--namespace", required=True, help="Namespace")
    parser.add_argument("--manifest-path", help="Explicit run manifest path")
    parser.add_argument(
        "--data-dir",
        help=f"Override typesystem/data directory (default: {DEFAULT_DATA_DIR})",
    )
    args = parser.parse_args()

    manifest_path = Path(args.manifest_path) if args.manifest_path else Path(
        STAGED_RUN_MANIFEST_FILE_TEMPLATE.format(
            runs_dir=STAGED_RUNS_DIR, run_id=args.run_id
        )
    )

    metrics = run_aat_enrich(
        run_id=args.run_id,
        namespace=args.namespace,
        manifest_path=manifest_path if manifest_path.exists() else None,
        data_dir=Path(args.data_dir) if args.data_dir else DEFAULT_DATA_DIR,
    )
    print(json.dumps(metrics, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
