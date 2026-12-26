"""Batch 12 — SQLite hard-link overlay (build, atomic ship-to-Pitt).

Centralises:

* Schema initialisation using the constants in
  ``processing.staging_contract`` (``HARD_LINK_SQLITE_SCHEMA``,
  ``HARD_LINK_RELATION_TYPES``, ``HARD_LINK_SOURCE_CATEGORIES``).
* A ``HardLinkBuilder`` context manager that opens the file with the
  pragmas required for fast bulk insert (WAL, large cache, deferred sync)
  and flushes/commits on exit.
* ``insert_rows`` — bulk ``INSERT OR IGNORE`` driven by validated rows.
* ``ship_to_pitt`` — rsync to a Pitt staging path then a remote
  ``mv`` over the live file. The atomic-rename keeps the gateway's open
  descriptor valid; the next ``open()`` picks up the new file.

This module deliberately has no Slurm or harvester knowledge — it is just
the database surface used by ``clustering/harvest/*.py`` and the Slurm
submitter (``processing/submit_hardlinks_slurm.py``).
"""

from __future__ import annotations

import os
import shlex
import shutil
import sqlite3
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator

from processing.staging_contract import (
    HARD_LINK_REQUIRED_FIELDS,
    HARD_LINK_SOURCE_CATEGORIES,
    HARD_LINK_SQLITE_SCHEMA,
    validate_hard_link_row,
)


class OverlaySchemaMismatch(RuntimeError):
    """An existing overlay file's DDL does not admit every category the current
    contract declares. Raised at open time rather than discovered at insert
    time, because ``INSERT OR IGNORE`` treats a CHECK violation like a UNIQUE
    collision — the row is skipped, no error — so an old-DDL file would absorb
    a harvest of a new category and report nothing worse than a dedup."""


# Pragmas applied at open time. WAL + large cache + relaxed sync gives the
# fastest bulk insert. The shipping step performs a checkpoint before
# closing so the file is consistent on disk.
_BULK_PRAGMAS = (
    "PRAGMA journal_mode=WAL;",
    "PRAGMA synchronous=NORMAL;",
    "PRAGMA cache_size=-200000;",   # ~200 MB page cache
    "PRAGMA temp_store=MEMORY;",
    "PRAGMA mmap_size=268435456;",  # 256 MB mmap window
)

_INSERT_SQL = (
    "INSERT OR IGNORE INTO hard_link_assertions "
    "(place_a, place_b, relation_type, source_category, source_id, "
    " asserted_at, justification) "
    "VALUES (?, ?, ?, ?, ?, ?, ?)"
)


# ---------------------------------------------------------------------------
# Schema + open helpers
# ---------------------------------------------------------------------------


def initialise_schema(conn: sqlite3.Connection) -> None:
    """Apply ``HARD_LINK_SQLITE_SCHEMA`` (idempotent — ``CREATE … IF NOT EXISTS``
    isn't used in the canonical DDL, so we wrap each statement).

    When the table already exists its DDL is the FILE's, not this module's, and
    the ``source_category`` CHECK is baked into it. This function does NOT
    check that DDL against the contract: ``gateway/links.py::_connect`` calls
    it on the live-delta at every request, and that file (built under the
    two-category DDL) only ever receives ``contributor`` rows, for which the
    old CHECK is correct. The batch-build path, ``open_for_bulk``, is where a
    stale CHECK would silently lose rows and is where the check lives."""
    for stmt in _split_statements(HARD_LINK_SQLITE_SCHEMA):
        # Tolerate "table already exists" when the schema has been applied
        # to this file before (resumes / partial runs).
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError as exc:
            if "already exists" not in str(exc):
                raise


def assert_schema_admits_categories(conn: sqlite3.Connection) -> None:
    """Raise :class:`OverlaySchemaMismatch` unless the file's own
    ``hard_link_assertions`` DDL names every ``HARD_LINK_SOURCE_CATEGORIES``
    entry in its ``source_category`` CHECK."""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' "
        "AND name='hard_link_assertions'").fetchone()
    if row is None or not row[0]:
        raise OverlaySchemaMismatch("overlay has no hard_link_assertions table")
    ddl = row[0]
    missing = [c for c in HARD_LINK_SOURCE_CATEGORIES if f"'{c}'" not in ddl]
    if missing:
        raise OverlaySchemaMismatch(
            f"overlay DDL does not admit source_category {missing}: it was "
            f"built under an older contract and INSERT OR IGNORE would drop "
            f"those rows silently. Build a fresh run-scoped overlay instead "
            f"of harvesting into this file.")


def _split_statements(ddl: str) -> Iterator[str]:
    for stmt in ddl.split(";"):
        s = stmt.strip()
        if s:
            yield s


def open_for_bulk(db_path: Path) -> sqlite3.Connection:
    """Open the SQLite at ``db_path`` for bulk insert.

    Creates the file (and parent directory) if missing, applies the bulk
    pragmas, and ensures the schema exists. Caller owns the connection.

    Refuses an EXISTING file whose ``source_category`` CHECK does not admit
    every category in ``HARD_LINK_SOURCE_CATEGORIES``: ``INSERT OR IGNORE``
    skips a CHECK violation silently (measured 30 Oct 2026 — no
    ``IntegrityError``, just ``inserted`` one short, indistinguishable from a
    dedup), so harvesting a new category into an old-DDL file would lose every
    row of it and report success. Raises :class:`OverlaySchemaMismatch`.
    """
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), isolation_level=None)
    for pragma in _BULK_PRAGMAS:
        conn.execute(pragma)
    initialise_schema(conn)
    try:
        assert_schema_admits_categories(conn)
    except OverlaySchemaMismatch:
        conn.close()
        raise
    return conn


@contextmanager
def builder(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Context manager wrapping ``open_for_bulk`` with a final WAL checkpoint."""
    conn = open_for_bulk(db_path)
    try:
        yield conn
    finally:
        try:
            # Flush the WAL into the main database file so a single mv at
            # ship time captures the full state.
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        except Exception:
            pass
        conn.close()


# ---------------------------------------------------------------------------
# Bulk insert
# ---------------------------------------------------------------------------


def _row_tuple(row: dict) -> tuple:
    return (
        row["place_a"],
        row["place_b"],
        row["relation_type"],
        row["source_category"],
        row["source_id"],
        row.get("asserted_at"),
        row.get("justification"),
    )


def insert_rows(
    conn: sqlite3.Connection,
    rows: Iterable[dict],
    *,
    batch_size: int = 5_000,
    validate: bool = True,
) -> dict[str, int]:
    """Insert validated rows in batched transactions.

    Returns ``{"attempted": N, "inserted": M, "rejected": R}``. ``inserted``
    counts only rows that were actually written (de-duped via the unique
    constraint); ``rejected`` counts validation failures.
    """
    attempted = 0
    inserted = 0
    rejected = 0

    batch: list[tuple] = []
    cursor = conn.cursor()

    def _flush():
        nonlocal inserted
        if not batch:
            return
        # ``conn.total_changes`` is the absolute count of row changes since
        # the connection opened — diffing before/after the batch gives the
        # correct insert count even when ``cursor.rowcount`` and
        # ``SELECT changes()`` misbehave (which they do on
        # ``executemany`` + ``INSERT OR IGNORE``: ``changes()`` reads the
        # most recent statement, which after ``COMMIT`` is the COMMIT
        # itself = 0; ``rowcount`` returns -1 on several SQLite versions).
        before = conn.total_changes
        conn.execute("BEGIN")
        try:
            cursor.executemany(_INSERT_SQL, batch)
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        inserted += conn.total_changes - before
        batch.clear()

    for row in rows:
        attempted += 1
        if validate:
            try:
                validate_hard_link_row(row)
            except Exception:
                rejected += 1
                continue
        batch.append(_row_tuple(row))
        if len(batch) >= batch_size:
            _flush()
    _flush()

    return {"attempted": attempted, "inserted": inserted, "rejected": rejected}


# ---------------------------------------------------------------------------
# Ship-to-Pitt (atomic swap)
# ---------------------------------------------------------------------------


def _run(cmd: list[str]) -> None:
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        sys.stderr.write(result.stderr)
        raise RuntimeError(
            f"Command failed (rc={result.returncode}): {' '.join(cmd)}"
        )


def ship_to_pitt(
    *,
    local_db: Path,
    remote_user: str,
    remote_host: str,
    remote_dir: str,
    remote_filename: str = "hard_links.sqlite",
    ssh_options: str | None = None,
) -> dict[str, str]:
    """Rsync ``local_db`` to ``<remote_dir>/.<filename>.incoming`` then ``mv``
    it over the live ``<remote_dir>/<filename>`` atomically.

    The remote ``mv`` is a single rename within the same filesystem, so the
    gateway's open descriptors against the previous file remain valid (the
    inode is preserved until the last fd closes). Subsequent ``open()`` calls
    pick up the new file. The gateway is responsible for periodic re-open
    (tracked separately).

    Returns ``{"remote_path": ..., "incoming_path": ...}``.
    """
    if not local_db.exists():
        raise FileNotFoundError(f"local_db not found: {local_db}")

    remote_target = f"{remote_user}@{remote_host}:{remote_dir.rstrip('/')}/{remote_filename}"
    remote_incoming = f"{remote_user}@{remote_host}:{remote_dir.rstrip('/')}/.{remote_filename}.incoming"

    rsync_ssh = ["-e", f"ssh {ssh_options}"] if ssh_options else []

    # 1. rsync to a hidden incoming path so partial transfers never replace
    #    the live file.
    _run([
        "rsync", "-az", "--inplace", "--partial",
        *rsync_ssh,
        str(local_db),
        remote_incoming,
    ])

    # 2. Single atomic rename within the remote filesystem.
    ssh_cmd = ["ssh"]
    if ssh_options:
        ssh_cmd.extend(ssh_options.split())
    ssh_cmd.extend([
        f"{remote_user}@{remote_host}",
        f"mv {remote_dir.rstrip('/')}/.{remote_filename}.incoming "
        f"{remote_dir.rstrip('/')}/{remote_filename}",
    ])
    _run(ssh_cmd)

    return {
        "remote_path": f"{remote_dir.rstrip('/')}/{remote_filename}",
        "incoming_path": f"{remote_dir.rstrip('/')}/.{remote_filename}.incoming",
    }


# ---------------------------------------------------------------------------
# Live-delta prune (post-build, on Pitt)
# ---------------------------------------------------------------------------

# Remote snippet: open the gateway's live-delta read-write (WAL-aware, with a
# busy timeout so it coexists with the running gateway's writer) and delete
# every row that the freshly published batch overlay also holds and whose ``asserted_at`` is at or before the batch harvest start.
# Rows with ``asserted_at > cutoff`` OR ``asserted_at IS NULL`` are left in
# place — they may have been created *during* this build and are not guaranteed
# to be in the freshly shipped batch overlay, so pruning them would risk a
# lost write. The overlay test is what makes the delete safe: a harvest can
# leave a forwarded row out (25 Dec 2026: 150 of 170 attestations named places
# its id map did not know), and the date alone would then destroy the only copy
# the gateway has. Prints a one-line JSON result on stdout.
_PRUNE_SQL = (
    "DELETE FROM hard_link_assertions "
    "WHERE asserted_at IS NOT NULL AND asserted_at <= ? AND EXISTS ("
    "SELECT 1 FROM batch.hard_link_assertions AS b "
    "WHERE b.place_a = hard_link_assertions.place_a "
    "AND b.place_b = hard_link_assertions.place_b "
    "AND b.relation_type = hard_link_assertions.relation_type "
    "AND b.source_id = hard_link_assertions.source_id)"
)
_PRUNE_REMOTE_PY = (
    "import json,sqlite3,sys;"
    "db,cutoff,batch=sys.argv[1],sys.argv[2],sys.argv[3];"
    "c=sqlite3.connect(db,timeout=30,isolation_level=None,uri=True);"
    "c.execute('PRAGMA busy_timeout=30000');"
    "c.execute('ATTACH DATABASE ? AS batch',('file:'+batch+'?mode=ro',));"
    f"n=c.execute({_PRUNE_SQL!r},(cutoff,)).rowcount;"
    "c.close();"
    "print(json.dumps({'deleted':n,'cutoff':cutoff,'db':db}))"
)


def prune_live_delta(
    *,
    remote_user: str,
    remote_host: str,
    live_db_path: str,
    cutoff_iso: str,
    batch_db_path: str,
    ssh_options: str | None = None,
) -> dict[str, str]:
    """Prune the gateway live-delta on Pitt after a successful batch ship.

    Runs remotely (over SSH, as ``remote_user``) so the DELETE happens on the
    same host as the gateway that owns the WAL. Deletes every live-delta row
    with ``asserted_at <= cutoff_iso`` — i.e. every contributor assertion the
    batch harvest already folded into the freshly shipped overlay. ``cutoff_iso``
    MUST be captured *before* the batch's ``contributor_replay`` fetch so any
    row asserted after it (in-flight during the build) survives the prune.

    ``cutoff_iso`` is compared as a string against the stored ISO-8601
    ``asserted_at`` (both UTC ``+00:00`` — the gateway stores exactly what
    Django's ``asserted_at.isoformat()`` sends; generate the cutoff the same
    way, e.g. ``datetime.now(timezone.utc).isoformat()``).

    File permissions: the gateway creates the live-delta group-writable (group
    ``ishi``; see ``gateway/links.py::_connect``), so an ``ishi``-group
    ``remote_user`` can DELETE from it. If the live-delta is instead owned such
    that ``remote_user`` cannot write it, run this step as the gateway user.

    Returns ``{"deleted": <n>, "cutoff": ..., "db": ...}``.
    """
    remote_cmd = (
        "python3 -c "
        + shlex.quote(_PRUNE_REMOTE_PY)
        + " "
        + shlex.quote(str(live_db_path))
        + " "
        + shlex.quote(cutoff_iso)
        + " "
        + shlex.quote(str(batch_db_path))
    )
    ssh_cmd = ["ssh"]
    if ssh_options:
        ssh_cmd.extend(ssh_options.split())
    ssh_cmd.extend([f"{remote_user}@{remote_host}", remote_cmd])

    result = subprocess.run(ssh_cmd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        sys.stderr.write(result.stderr)
        raise RuntimeError(
            f"Live-delta prune failed (rc={result.returncode}) on "
            f"{remote_user}@{remote_host}:{live_db_path}"
        )
    import json as _json
    try:
        return _json.loads(result.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"deleted": "?", "cutoff": cutoff_iso, "db": str(live_db_path),
                "raw": result.stdout.strip()}


# ---------------------------------------------------------------------------
# Local-only finalisation (for runs that build a file-on-CRC then publish via
# a separate mechanism).
# ---------------------------------------------------------------------------


def finalise_local(local_db: Path, *, optimize: bool = True) -> int:
    """Close out a build by checkpointing and (optionally) running OPTIMIZE.

    Returns the row count for sanity-check logging.
    """
    conn = sqlite3.connect(str(local_db))
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        if optimize:
            conn.execute("PRAGMA optimize;")
        count = conn.execute("SELECT COUNT(*) FROM hard_link_assertions").fetchone()[0]
        return int(count)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Local publish — shared filesystem instead of ssh (place#164 Phase 7)
# ---------------------------------------------------------------------------


def publish_local(
    *,
    local_db: Path,
    target_dir: str | Path,
    target_filename: str = "hard_links.sqlite",
    keep_backup: bool = True,
) -> dict[str, str]:
    """Publish a freshly built overlay by renaming it on a shared filesystem.

    ``ship_to_pitt`` rsyncs over ssh, which cannot work from a CRC compute
    node: the Pitt VM is firewalled from them on **both** 9200 and 22 (verified
    6 Aug 2026 — ``curl`` exit 28, ``ssh`` connect timeout). It is also
    unnecessary. The shared volume is mounted on the compute nodes *and* on the
    VM, and ``PITT_HARDLINK_DIR`` is where the gateway reads its batch overlay
    from. The "ship" is therefore a copy into that directory followed by a
    rename within it, which is exactly what the remote ``mv`` was doing anyway.

    ⚠️ That directory is ``/vast/ishi/hardlinks``, not ``/ix1/ishi/hardlinks``,
    since place#241 — ``/ix1`` is a hard NFS mount and its wedge hung every
    gateway request that opened the overlay. Both mounts are visible from the
    compute nodes and the VM, so only the default moved.

    Preserves ship_to_pitt's atomicity guarantee: the copy lands on a hidden
    ``.incoming`` path first, so a partial write can never replace the live
    file, and the final ``os.replace`` is a single rename within the same
    filesystem. The gateway's open descriptors against the previous inode stay
    valid until it re-opens.

    Returns ``{"published_path", "incoming_path", "backup_path"}``.
    """
    local_db = Path(local_db)
    if not local_db.exists():
        raise FileNotFoundError(f"local_db not found: {local_db}")

    target_dir = Path(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / target_filename
    incoming = target_dir / f".{target_filename}.incoming"

    # Copy rather than rename the source: the run-scoped build is worth keeping
    # so a bad publish can be re-done without re-harvesting.
    shutil.copyfile(local_db, incoming)

    backup = ""
    if keep_backup and target.exists():
        backup_path = target_dir / f"{target_filename}.previous"
        os.replace(target, backup_path)
        backup = str(backup_path)

    os.replace(incoming, target)

    return {
        "published_path": str(target),
        "incoming_path": str(incoming),
        "backup_path": backup,
    }


def prune_live_delta_local(
    *,
    live_db_path: str | Path,
    cutoff_iso: str,
    batch_db_path: str | Path,
) -> dict[str, Any]:
    """Prune the gateway live-delta on a locally-mounted path.

    Same semantics as ``prune_live_delta``, without the ssh hop: the live delta
    lives under ``IX3_BASE`` (``/vast/ishi/hardlinks``), which compute nodes
    mount. Rows with ``asserted_at > cutoff`` or NULL are left alone — they may
    have been created *during* this build and are not guaranteed to be in the
    freshly published overlay, so pruning them would risk a lost write.
    """
    live = Path(live_db_path)
    if not live.exists():
        return {"deleted": 0, "cutoff": cutoff_iso, "db": str(live),
                "skipped": "live delta not present"}

    conn = sqlite3.connect(str(live), timeout=30, isolation_level=None,
                           uri=True)
    try:
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("ATTACH DATABASE ? AS batch",
                     (f"{Path(batch_db_path).resolve().as_uri()}?mode=ro",))
        deleted = conn.execute(_PRUNE_SQL, (cutoff_iso,)).rowcount
    finally:
        conn.close()
    return {"deleted": deleted, "cutoff": cutoff_iso, "db": str(live)}
