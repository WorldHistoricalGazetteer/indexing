"""What the staged tree says about one contributed WHG dataset (stdlib only).

``staged/whg/datasets/<id>/dataset.json`` is written by every per-dataset job
(index or retract) and is the newest word on that dataset; the namespace-wide
``staged/_aggregates/whg.datasets.json`` covers the rest.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

PUBLISHED = "published"


def _read(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def per_dataset_dir(staged_base, sub_id) -> Path:
    return Path(staged_base) / "whg" / "datasets" / str(sub_id)


def entries(staged_base, sub_id) -> list[dict]:
    """The sidecar entries naming this dataset, per-dataset tree first."""
    out: list[dict] = []
    own = _read(per_dataset_dir(staged_base, sub_id) / "dataset.json")
    if isinstance(own, dict):
        out.append(own)
    shared = _read(Path(staged_base) / "_aggregates" / "whg.datasets.json")
    if isinstance(shared, dict):
        out.extend(e for e in shared.get("datasets") or ()
                   if isinstance(e, dict) and str(e.get("id")) == f"whg:{sub_id}")
    return out


def withdrawn(staged_base, sub_id) -> bool:
    """True when the newest entry carries a status other than ``published``
    (retracted, pending). No entry, or no status, says nothing: False."""
    found = entries(staged_base, sub_id)
    if not found:
        return False
    status = found[0].get("dataset_status")
    return status is not None and status != PUBLISHED


def outlines_withheld(staged_base, sub_id) -> bool:
    """True when the dataset's licence was reported and does not state that it
    may be redistributed. Entries written before the licence was reported have
    no ``redistributable`` key and restrict nothing."""
    for entry in entries(staged_base, sub_id):
        if "redistributable" in entry:
            return entry["redistributable"] is not True
    return False
