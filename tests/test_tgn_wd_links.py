"""TGN ↔ Wikidata harvester (place#259) over miniature staged snapshots."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from clustering.harvest import tgn_wd_links as links
from processing.staged_parquet import write_parquet_from_jsonl
from processing.submit_hardlinks_slurm import _build_sbatch

EXACT, CLOSE = links.EXACT_MATCH_QID, links.CLOSE_MATCH_QID


def _point(lon, lat):
    return {"geom_class": "point", "repr_point": {"lon": lon, "lat": lat}}


def _area(*bounds):
    return {"geom_class": "area", "bounds": list(bounds),
            "repr_point": {"lon": bounds[0], "lat": bounds[1]}}


def _doc(place_id, name, *geometries):
    return {"place_id": place_id,
            "toponyms": [{"toponym_id": f"{name}@en"}],
            "geometries": list(geometries) or None}


# (qid, tgn_id, mapping, wd doc, tgn doc); a None doc is not written.
CASES = [
    # exact: accents, case and punctuation differ; 1 km apart
    ("Q1", "1", None, _doc("wd:Q1", "Saint-Étienne", _point(4.39, 45.43)),
     _doc("tgn:1", "saint etienne", _point(4.40, 45.435))),
    # wrong homonym: same name, far away
    ("Q2", "2", EXACT, _doc("wd:Q2", "Newcastle", _point(151.78, -32.93)),
     _doc("tgn:2", "Newcastle", _point(-1.61, 54.97))),
    # inside a wd area (far from its repr_point)
    ("Q3", "3", None, _doc("wd:Q3", "Kent", _area(0.0, 51.0, 1.4, 51.5)),
     _doc("tgn:3", "Kent", _point(1.5, 51.3))),
    # outside the padded area, and a different name: rejected
    ("Q4", "4", None, _doc("wd:Q4", "Essex", _area(0.0, 51.5, 1.3, 52.1)),
     _doc("tgn:4", "Surrey", _point(1.5, 51.8))),
    # P4390 close: both tests pass, still closeMatch
    ("Q5", "5", CLOSE, _doc("wd:Q5", "Ely", _point(0.26, 52.4)),
     _doc("tgn:5", "Ely", _point(0.26, 52.4))),
    # not 1:1
    ("Q6", "6", None, _doc("wd:Q6", "York", _point(-1.08, 53.96)),
     _doc("tgn:6", "York", _point(-1.08, 53.96))),
    ("Q6", "7", None, None, _doc("tgn:7", "York", _point(-1.08, 53.96))),
    # coordinates only; no coordinate with name only
    ("Q8", "8", None, _doc("wd:Q8", "Aaa", _point(10, 10)),
     _doc("tgn:8", "Bbb", _point(10, 10))),
    ("Q9", "9", None, _doc("wd:Q9", "Ccc"), _doc("tgn:9", "Ccc", _point(1, 1))),
    # dropped rows
    ("Q10", "10", "Q999", _doc("wd:Q10", "D", _point(0, 0)),
     _doc("tgn:10", "D", _point(0, 0))),
    ("Q11", "11", None, None, _doc("tgn:11", "E")),
    ("Q12", "12", None, _doc("wd:Q12", "F"), None),
]


class TgnWdLinkTests(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.side = self.tmp / "p1667.jsonl"
        self.side.write_text("".join(
            json.dumps({"qid": q, "tgn_id": t, "mapping_type": m}) + "\n"
            for q, t, m, _, _ in CASES))

    def _stage(self, wd_docs=None, parquet=True):
        for ns, index in (("wd", 3), ("tgn", 4)):
            docs = [c[index] for c in CASES if c[index]]
            if ns == "wd" and wd_docs is not None:
                docs = wd_docs
            out = self.tmp / ns / "final"
            out.mkdir(parents=True, exist_ok=True)
            jsonl = out / "places.jsonl"
            jsonl.write_text("".join(json.dumps(d) + "\n" for d in docs))
            if parquet:
                self.assertTrue(write_parquet_from_jsonl(
                    jsonl, out / "places.parquet"))
                jsonl.unlink()

    def _harvest(self):
        db = self.tmp / "hl.sqlite"
        report = links.harvest(db_path=db, side_file=self.side,
                               staged_dir=self.tmp)
        conn = sqlite3.connect(db)
        rows = conn.execute(
            "SELECT place_a, place_b, relation_type, source_id "
            "FROM hard_link_assertions").fetchall()
        conn.close()
        self.assertEqual({r[3] for r in rows}, {"wd"})
        return report, {(a, b): rel for a, b, rel, _ in rows}

    def _check(self, parquet):
        self._stage(parquet=parquet)
        report, edges = self._harvest()
        self.assertEqual(edges, {
            ("tgn:1", "wd:Q1"): "exactMatch",
            ("tgn:2", "wd:Q2"): "closeMatch",
            ("tgn:3", "wd:Q3"): "exactMatch",
            ("tgn:5", "wd:Q5"): "closeMatch",
            ("tgn:6", "wd:Q6"): "closeMatch",
            ("tgn:7", "wd:Q6"): "closeMatch",
            ("tgn:8", "wd:Q8"): "closeMatch",
            ("tgn:9", "wd:Q9"): "closeMatch",
        })
        self.assertEqual(report["rows_read"], 12)
        self.assertEqual(report["dropped"], {
            "mapping_type": 1, "wd_absent": 1, "tgn_absent": 1})
        self.assertEqual(
            [report[k] for k in ("rejected", "closeMatch", "exactMatch",
                                 "exactMatch_wd_area")], [1, 6, 2, 1])
        rejects = [json.loads(line) for line in
                   Path(report["rejects_path"]).read_text().splitlines()]
        self.assertEqual([(r["qid"], r["reason"]) for r in rejects],
                         [("Q4", "name_and_coordinate_failed")])

    def test_parquet_final(self):
        self._check(parquet=True)

    def test_jsonl_final(self):
        self._check(parquet=False)

    def test_refuses_wd_without_area_geometry(self):
        self._stage(wd_docs=[_doc("wd:Q1", "x", _point(0, 0))])
        with self.assertRaisesRegex(links.MissingInput, "no area geometry"):
            self._harvest()

    def test_refuses_missing_inputs(self):
        with self.assertRaisesRegex(links.MissingInput, "final"):
            self._harvest()
        self.side.unlink()
        with self.assertRaisesRegex(links.MissingInput, "side file"):
            self._harvest()

    def test_bounds_padding_and_antimeridian(self):
        inside = links.point_in_padded_bounds
        box = [0.0, 0.0, 10.0, 0.1]           # pads: 1 deg lon, 0.05 deg lat
        self.assertTrue(inside((10.9, 0.14), box))
        self.assertFalse(inside((11.1, 0.05), box))
        self.assertFalse(inside((5.0, 0.16), box))
        self.assertTrue(inside((-179.0, 0.0), [178.0, -1.0, -178.0, 1.0]))
        self.assertFalse(inside((0.0, 0.0), [178.0, -1.0, -178.0, 1.0]))
        self.assertTrue(inside((-179.99, 0.0), [170.0, -1.0, 180.0, 1.0]))
        self.assertIsNone(inside((0.0, 0.0), [-180.0, -1.0, 180.0, 1.0]))

    def test_normalise_name(self):
        self.assertEqual(links.normalise_name("  Ｓt. JOHN'S—Wood "),
                         "st john s wood")
        self.assertNotEqual(links.normalise_name("Newport"),
                            links.normalise_name("New Port"))

    def test_overlay_rebuild_runs_it(self):
        def script(**kw):
            args = dict(
                run_id="r", manifest_path=Path("m"), db_path=self.tmp / "d",
                marker_path=Path("k"), depend_on=None, pitt_user=None,
                pitt_host=None, pitt_dir=None, pitt_filename="f",
                pitt_live_db="l", skip_loc=True, skip_contributors=True,
                skip_prune=True, loc_source=None)
            return _build_sbatch(**{**args, **kw})
        self.assertIn("clustering.harvest.tgn_wd_links", script())
        self.assertNotIn("tgn_wd_links", script(skip_tgn=True))


if __name__ == "__main__":
    unittest.main()
