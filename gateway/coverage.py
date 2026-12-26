# gateway/coverage.py
"""
``GET /api/coverage`` — records per dataset, country and period (place#179).

Answers "where is coverage thin, geographically and in time?" for the website's
staff analytics panel. Country names, land areas and the M49 region rollup stay
on the website; this returns counts keyed by ``dataset_id`` and ISO-2 code.

Why it is computed in the background. The table is one composite aggregation per
period over the whole ``places`` index: seconds each, a few minutes in all. That
is too slow for a request and cheap enough to do occasionally, so the result is
written to disk, served from there, and refreshed when it is older than
``COVERAGE_TTL_S`` or the ``places`` alias has moved. A request never waits: with
nothing on disk yet it gets 202, and with a stale table it gets the stale table
(``stale: true``) while a fresh one is built. One build at a time across workers.

Two temporal modes, and the default is deliberately not the search default:

* ``evidence`` — the record has a date (on a name, on a geometry or on the place
  itself) whose stated years overlap the period.
* ``possibly`` — the same filter ``/api/search`` applies: absent outer bounds
  are unbounded. About 25 M records are snapshots with no lower bound (OSM's
  planet dump above all), so this counts them in every earlier period, which
  hides the gaps the table exists to show.

A record counts once in every period and every country it touches, so neither
periods nor countries add up to ``total``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

import httpx
from fastapi import APIRouter, HTTPException, Query
from starlette.responses import JSONResponse

from .bounded_io import IoGuard
from .config import ES_BACKEND, IX3_BASE, PLACES_INDEX
from .es_helpers import ES_HEADERS, _temporal_filter, es_auth

logger = logging.getLogger("gateway.coverage")

router = APIRouter(prefix="/api", tags=["Coverage"])

COVERAGE_DIR = Path(os.getenv("COVERAGE_CACHE_DIR", f"{IX3_BASE}/coverage"))
COVERAGE_TTL_S = float(os.getenv("COVERAGE_TTL_S", str(6 * 3600)))
# A build touches its lock before every query; one that has not for this long is
# dead (worker restarted) and may be taken over.
LOCK_STALE_S = 600.0
# After a failed build, do not start another one for this long.
FAILURE_COOLDOWN_S = 300.0
PAGE_SIZE = 5000

MODES = ("evidence", "possibly")
MODE_DEFINITIONS = {
    "evidence": "a stated year on a name, geometry or the place overlaps the period",
    "possibly": "possibly alive: start.earliest..end.latest, absent bounds unbounded "
                "(the /api/search date filter)",
}

#: (key, first year, last year); None is open-ended. Years as stored in the index.
PERIODS: list[tuple[str, Optional[int], Optional[int]]] = (
    [("pre-1000BCE", None, -1001), ("1000-501BCE", -1000, -501),
     ("500-1BCE", -500, -1)]
    + [(f"{a}-{a + 99}", a, a + 99) for a in range(1, 2000, 100)]
    + [("2001-", 2001, None)]
)

_BOUNDS = ("start.in", "start.earliest", "start.latest",
           "end.in", "end.earliest", "end.latest")
#: Where a date can sit, with the nested chain leading to it.
_DATED_PATHS = (("toponyms", "toponyms.timespans"),
                ("geometries", "geometries.timespans"),
                ("timespans",))

_read_guard = IoGuard("coverage cache")


def _nested(chain: tuple, query: dict) -> dict:
    for path in reversed(chain):
        query = {"nested": {"path": path, "query": query}}
    return query


def _any_bound(path: str, clause: Callable[[str], dict]) -> dict:
    return {"bool": {"should": [clause(f"{path}.{b}") for b in _BOUNDS],
                     "minimum_should_match": 1}}


def _evidence_clause(first: Optional[int], last: Optional[int]) -> dict:
    """Records with one timespan whose stated years overlap ``first..last``."""
    should = []
    for chain in _DATED_PATHS:
        path = chain[-1]
        conditions = []
        if last is not None:
            conditions.append(_any_bound(path, lambda f: {"range": {f: {"lte": last}}}))
        if first is not None:
            conditions.append(_any_bound(path, lambda f: {"range": {f: {"gte": first}}}))
        should.append(_nested(chain, {"bool": {"filter": conditions}}))
    return {"bool": {"should": should, "minimum_should_match": 1}}


def _dated_clause(mode: str) -> dict:
    # `possibly` mirrors the search filter, which reads name-level dates only.
    chains = _DATED_PATHS[:1] if mode == "possibly" else _DATED_PATHS
    return {"bool": {"should": [
        _nested(c, _any_bound(c[-1], lambda f: {"exists": {"field": f}})) for c in chains
    ], "minimum_should_match": 1}}


def _period_clause(mode: str, first: Optional[int], last: Optional[int]) -> dict:
    if mode == "evidence":
        return _evidence_clause(first, last)
    # The search filter admits a record with no dates at all only when asked to.
    return {"bool": {"filter": [
        _temporal_filter(first, last, "possibly", False), _dated_clause(mode)]}}


def _composite(search: Callable[[dict], dict], query: Optional[dict],
               by_country: bool):
    """Yield ``(dataset_id, country or None, count)`` for every bucket."""
    sources = [{"ds": {"terms": {"field": "dataset_id", "missing_bucket": True}}}]
    if by_country:
        sources.append({"cc": {"terms": {"field": "ccodes", "missing_bucket": True}}})
    after = None
    while True:
        composite = {"size": PAGE_SIZE, "sources": sources}
        if after:
            composite["after"] = after
        body = {"size": 0, "track_total_hits": False,
                "aggs": {"c": {"composite": composite}}}
        if query:
            body["query"] = query
        result = search(body)
        # A partial answer would be an undercount that looks like a gap.
        if result.get("timed_out") or result.get("_shards", {}).get("failed"):
            raise RuntimeError("Elasticsearch returned a partial aggregation")
        agg = result["aggregations"]["c"]
        for bucket in agg["buckets"]:
            key = bucket["key"]
            yield key.get("ds") or "unknown", key.get("cc"), bucket["doc_count"]
        after = agg.get("after_key")
        if not agg["buckets"] or not after:
            return


def build_table(search: Callable[[dict], dict], mode: str) -> list[dict]:
    """One row per dataset: distinct totals, then the same figures per country."""
    rows: dict[str, dict] = {}

    def cell(dataset: str, by_country: bool, cc: Optional[str]) -> dict:
        row = rows.get(dataset)
        if row is None:
            row = rows[dataset] = {
                "dataset_id": dataset, "namespace": dataset.split(":")[0],
                "total": 0, "undated": 0, "periods": {}, "countries": {},
                "uncoded": {"total": 0, "undated": 0, "periods": {}},
            }
        if not by_country:
            return row
        if cc is None:
            return row["uncoded"]
        return row["countries"].setdefault(
            cc, {"total": 0, "undated": 0, "periods": {}})

    passes = [("total", None, None),
              ("undated", {"bool": {"must_not": [_dated_clause(mode)]}}, None)]
    passes += [("period", _period_clause(mode, a, b), key) for key, a, b in PERIODS]

    for kind, query, period in passes:
        for by_country in (False, True):
            for dataset, cc, n in _composite(search, query, by_country):
                target = cell(dataset, by_country, cc)
                if kind == "period":
                    target["periods"][period] = n
                else:
                    target[kind] = n
    return [rows[k] for k in sorted(rows)]


# ---------------------------------------------------------------------------
# Disk cache and background build
# ---------------------------------------------------------------------------

def _paths(mode: str) -> tuple[Path, Path, Path]:
    return (COVERAGE_DIR / f"coverage_{mode}.json",
            COVERAGE_DIR / f"coverage_{mode}.lock",
            COVERAGE_DIR / f"coverage_{mode}.error")


def _claim(lock: Path) -> bool:
    """Take the build lock. O_EXCL, not flock: flock is unreliable on /vast."""
    COVERAGE_DIR.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o664))
            return True
        except FileExistsError:
            try:
                if time.time() - lock.stat().st_mtime < LOCK_STALE_S:
                    return False
                lock.unlink()
            except FileNotFoundError:
                pass
    return False


def _places_index(client: httpx.Client) -> str:
    response = client.get(f"{ES_BACKEND}/_alias/{PLACES_INDEX}")
    response.raise_for_status()
    return ",".join(sorted(response.json()))


def _build(mode: str) -> None:
    path, lock, error = _paths(mode)
    try:
        started = time.time()
        with httpx.Client(auth=es_auth(), headers=ES_HEADERS, timeout=110.0) as client:
            def search(body: dict) -> dict:
                os.utime(lock)
                response = client.post(
                    f"{ES_BACKEND}/{PLACES_INDEX}/_search", json=body)
                response.raise_for_status()
                return response.json()

            index = _places_index(client)
            datasets = build_table(search, mode)
        payload = {
            "status": "ready",
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "build_seconds": round(time.time() - started, 1),
            "index": index,
            "mode": mode,
            "mode_definition": MODE_DEFINITIONS[mode],
            "periods": [{"key": k, "from": a, "to": b} for k, a, b in PERIODS],
            "datasets": datasets,
        }
        temporary = path.with_suffix(f".tmp{os.getpid()}")
        temporary.write_text(json.dumps(payload, separators=(",", ":")))
        os.replace(temporary, path)
        error.unlink(missing_ok=True)
        logger.info("coverage (%s) built in %.0fs: %d datasets",
                    mode, time.time() - started, len(datasets))
    except Exception:
        logger.exception("coverage (%s) build failed", mode)
        try:
            error.touch()
        except OSError:
            pass
    finally:
        lock.unlink(missing_ok=True)


def _start_build(mode: str) -> None:
    """Start a build unless one is running or one has just failed."""
    _, lock, error = _paths(mode)
    try:
        if time.time() - error.stat().st_mtime < FAILURE_COOLDOWN_S:
            return
    except FileNotFoundError:
        pass
    if _claim(lock):
        threading.Thread(target=_build, args=(mode,), daemon=True,
                         name=f"coverage-{mode}").start()


def _load(mode: str) -> Optional[tuple[float, dict]]:
    path = _paths(mode)[0]
    try:
        return path.stat().st_mtime, json.loads(path.read_text())
    except FileNotFoundError:
        return None


def _serve(mode: str, dataset: list[str], current_index: Optional[str]):
    outcome = _read_guard.run(_load, mode)
    if not outcome.ok:
        raise HTTPException(503, detail="coverage cache is not readable")
    if outcome.value is None:
        _start_build(mode)
        if _paths(mode)[2].exists() and not _paths(mode)[1].exists():
            raise HTTPException(503, detail="the last coverage build failed")
        return JSONResponse({"status": "computing", "mode": mode, "retry_after": 60},
                            status_code=202, headers={"Retry-After": "60"})
    written, payload = outcome.value
    stale = (time.time() - written > COVERAGE_TTL_S
             or bool(current_index) and payload.get("index") != current_index)
    if stale:
        _start_build(mode)
    if dataset:
        payload["datasets"] = [
            row for row in payload["datasets"]
            if any(row["dataset_id"] == d or row["dataset_id"].startswith(f"{d}:")
                   for d in dataset)]
    payload["stale"] = stale
    return JSONResponse(payload)


@router.get("/coverage")
async def coverage(
    mode: str = Query("evidence", description="evidence | possibly"),
    dataset: Optional[list[str]] = Query(
        None, description="dataset id or namespace, e.g. whg, whg:1052, gn; repeatable"),
):
    """Records per dataset, country and period. 202 while the first build runs."""
    if mode not in MODES:
        raise HTTPException(422, detail=f"mode must be one of {', '.join(MODES)}")
    try:
        async with httpx.AsyncClient(auth=es_auth(), headers=ES_HEADERS,
                                     timeout=5.0) as client:
            response = await client.get(f"{ES_BACKEND}/_alias/{PLACES_INDEX}")
            response.raise_for_status()
            current = ",".join(sorted(response.json()))
    except Exception:  # the cached table is still worth serving
        current = None
    return await asyncio.to_thread(_serve, mode, dataset or [], current)
