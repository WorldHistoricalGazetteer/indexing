"""A non-redistributable source's outlines never reach a tileset.

The rule is read from ``processing.settings.AUTHORITIES``
(``redistributable: False``), applied in both streaming paths and checked again
on the built file before any push. Points, label anchors (points) and, while
``RESTRICTED_EXTENT_FOOTPRINT`` is on, the dissolved z0-7 footprint remain.

Run package-qualified (``python -m unittest tests.test_tiles_restricted_sources``).
The end-to-end class needs tippecanoe on PATH and is skipped without it.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from shapely.geometry import Point, mapping, shape

from gateway import geometry as gateway_geometry
from processing import generate_tiles as gt
from processing import verify_tileset_channels as gt_verify
from processing.settings import (
    AUTHORITIES,
    RESTRICTED_FOOTPRINT_H3_RES,
    RESTRICTED_FOOTPRINT_H3_RES_MAX,
    non_redistributable_namespaces,
    restricted_footprint_resolution,
)
from processing.tilegen_bands import Band
from tests._sandbox import assert_sandboxed
from tests.test_tile_channels import _FakeReader, _hybrid_docs, _write_docs

try:
    import mapbox_vector_tile
    _HAVE_MVT = True
except ImportError:
    _HAVE_MVT = False
_HAVE_TIPPECANOE = bool(shutil.which("tippecanoe") and shutil.which("tile-join"))

# Chosen from the determination itself, so the tests follow a relicensing.
RESTRICTED = "kain_par"
OPEN = "hgis"
_SQUARE = [[[10.0, 50.0], [10.2, 50.0], [10.2, 50.2], [10.0, 50.2], [10.0, 50.0]]]


def _lines(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(ln) for ln in path.read_text().splitlines() if ln]


class Determination(unittest.TestCase):
    def test_only_an_explicit_false_restricts(self):
        got = non_redistributable_namespaces([
            {"namespace": "a", "redistributable": False},
            {"namespace": "b", "redistributable": True},
            {"namespace": "c"},
            {"namespace": "d", "redistributable": None},
        ])
        self.assertEqual(got, {"a"})

    def test_fixtures_match_the_real_determination(self):
        self.assertIn(RESTRICTED, non_redistributable_namespaces())
        self.assertNotIn(OPEN, non_redistributable_namespaces())

    def test_tiles_and_geometry_endpoint_agree(self):
        self.assertEqual(non_redistributable_namespaces(),
                         gateway_geometry.non_redistributable_namespaces())

    def test_the_rule_follows_settings_not_a_list(self):
        doc = {"place_id": f"{OPEN}:1", "geometries": [{}]}
        self.assertFalse(gt._outline_restricted(doc, OPEN))
        flipped = [dict(a, redistributable=False) if a["namespace"] == OPEN else a
                   for a in AUTHORITIES]
        with mock.patch("processing.settings.AUTHORITIES", flipped):
            self.assertTrue(gt._outline_restricted(doc, OPEN))

    def test_a_lent_geometry_carries_its_lenders_terms(self):
        doc = {"place_id": f"{OPEN}:1", "geometries": [{"source": RESTRICTED}]}
        self.assertTrue(gt._outline_restricted(doc, OPEN))


class Streaming(unittest.TestCase):
    def _stream(self, ns, tmp, *, footprint=True):
        docs, store = _hybrid_docs(ns)
        _write_docs(tmp, ns, docs)
        out = tmp / "tiles"
        out.mkdir(exist_ok=True)
        with mock.patch.object(gt, "STAGED_BASE_DIR", str(tmp)), \
             mock.patch.object(gt, "RESTRICTED_EXTENT_FOOTPRINT", footprint):
            return gt._stream_bucket(ns, _FakeReader(store), out_dir=out), out

    def setUp(self):
        assert_sandboxed()

    def test_restricted_writes_no_shapes_but_keeps_points_and_anchors(self):
        with TemporaryDirectory() as tmp:
            stream, out = self._stream(RESTRICTED, Path(tmp))
            self.assertNotIn(gt.CHANNEL_SHAPES, stream.paths)
            self.assertFalse((out / f"{RESTRICTED}.shapes.geojsonl").exists())
            self.assertEqual(stream.counts, {"point": 43, "polygon": 0, "line": 0})
            self.assertEqual(stream.withheld, 3)
            self.assertEqual(stream.labels, 3)
            for ch in (gt.CHANNEL_POINTS, gt.CHANNEL_LABELS):
                types = {f["geometry"]["type"] for f in _lines(stream.paths[ch])}
                self.assertEqual(types, {"Point"}, ch)
            (extent,) = _lines(stream.paths[gt.CHANNEL_EXTENT])
            self.assertNotIn("place_id", extent["properties"])
            self.assertEqual(stream.as_ledger()["footprint_h3_res"],
                             [restricted_footprint_resolution(RESTRICTED)])
            self.assertEqual(stream.as_ledger()["withheld_shapes"], 3)

    def test_footprint_switch_drops_the_extent(self):
        with TemporaryDirectory() as tmp:
            stream, _ = self._stream(RESTRICTED, Path(tmp), footprint=False)
            self.assertNotIn(gt.CHANNEL_EXTENT, stream.paths)
            self.assertFalse(stream.extent)
            self.assertEqual(stream.labels, 3)

    def test_open_source_is_unaffected(self):
        with TemporaryDirectory() as tmp:
            stream, _ = self._stream(OPEN, Path(tmp))
            self.assertIn(gt.CHANNEL_SHAPES, stream.paths)
            self.assertEqual(stream.counts, {"point": 43, "polygon": 2, "line": 1})
            self.assertEqual(stream.withheld, 0)

    def test_banded_path_withholds_too(self):
        bands = [Band("low", 0, 5), Band("high", 6, 10)]
        with TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            docs, store = _hybrid_docs(RESTRICTED)
            _write_docs(tmp, RESTRICTED, docs)
            with mock.patch.object(gt, "STAGED_BASE_DIR", str(tmp)):
                band_paths, _, label_paths = gt._stream_bucket_banded(
                    RESTRICTED, _FakeReader(store), bands, out_dir=tmp)
            feats = [f for p in band_paths.values() for f in _lines(p)]
            self.assertEqual({f["geometry"]["type"] for f in feats}, {"Point"})
            self.assertEqual(sum(len(_lines(p)) for p in label_paths.values()), 3)

    def test_anchors_are_required_when_they_are_all_that_is_left(self):
        with TemporaryDirectory() as tmp:
            stream, _ = self._stream(RESTRICTED, Path(tmp))
            plan = {p["channel"]: p for p in gt._channel_plan(stream)}
            self.assertNotIn(gt.CHANNEL_SHAPES, plan)
            self.assertTrue(plan[gt.CHANNEL_LABELS]["required"])


def _gj_polygon(*rings) -> dict:
    return {"type": "Polygon", "coordinates": [list(map(list, r)) for r in rings]}


def _ring(x0, y0, x1, y1) -> list:
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]


def _polys(geom) -> list:
    return list(getattr(geom, "geoms", [geom]))


class CoarseFootprint(unittest.TestCase):
    def _cover(self, geometries, res=RESTRICTED_FOOTPRINT_H3_RES):
        cells: set = set()
        for g in geometries:
            self.assertTrue(gt._accumulate_coarse_cover(g, res, cells))
        feature = gt._coverage_feature([], RESTRICTED, cells)
        return shape(feature["geometry"]), cells

    def test_resolution_comes_from_settings_and_is_capped(self):
        rows = [{"namespace": "a"}, {"namespace": "b", "footprint_h3_res": 2},
                {"namespace": "c", "footprint_h3_res": 9}]
        self.assertEqual(restricted_footprint_resolution("a", rows),
                         RESTRICTED_FOOTPRINT_H3_RES)
        self.assertEqual(restricted_footprint_resolution("b", rows), 2)
        self.assertEqual(restricted_footprint_resolution("c", rows),
                         RESTRICTED_FOOTPRINT_H3_RES_MAX)

    def test_parcels_with_gaps_leave_no_ring_or_slivers(self):
        # A grid of 0.1 degree parcels separated by gaps, with one parcel missing.
        parcels = [_gj_polygon(_ring(-3 + i * 0.11, 51 + j * 0.11,
                                     -2.9 + i * 0.11, 51.1 + j * 0.11))
                   for i in range(20) for j in range(20) if (i, j) != (10, 10)]
        geom, _ = self._cover(parcels)
        self.assertEqual(sum(len(p.interiors) for p in _polys(geom)), 0)
        self.assertLess(sum(len(p.exterior.coords) for p in _polys(geom)), 60)

    def test_a_hole_in_a_large_shape_is_filled(self):
        ring_shaped = _gj_polygon(_ring(0, 40, 8, 48), _ring(2, 42, 6, 46)[::-1])
        geom, _ = self._cover([ring_shaped])
        self.assertEqual(sum(len(p.interiors) for p in _polys(geom)), 0)
        self.assertTrue(geom.contains(Point(4, 44)))

    def test_the_edge_covers_but_does_not_follow_the_source(self):
        source = shape(_gj_polygon(_ring(-3.0, 51.0, -1.0, 53.0)))
        geom, _ = self._cover([mapping(source)])
        self.assertTrue(geom.buffer(1e-6).contains(source))
        # Under 10% of the source's outline lies within 0.02 degrees of the cover's.
        near = source.boundary.intersection(geom.boundary.buffer(0.02))
        self.assertLess(near.length / source.boundary.length, 0.1)

    def test_a_tiny_shape_becomes_a_whole_cell(self):
        geom, cells = self._cover([_gj_polygon(_ring(10, 50, 10.001, 50.001))])
        self.assertGreaterEqual(len(cells), 1)
        self.assertGreater(geom.area, 0.2)

    def test_antimeridian_cells_stay_in_range_and_do_not_wrap_the_world(self):
        geom, _ = self._cover([_gj_polygon(_ring(179.5, 51, 180, 52)),
                               _gj_polygon(_ring(-180, 51, -179.5, 52))])
        minx, _, maxx, _ = geom.bounds
        self.assertGreaterEqual(minx, -180.001)
        self.assertLessEqual(maxx, 180.001)
        self.assertTrue(all(p.bounds[2] - p.bounds[0] < 10 for p in _polys(geom)))

    def test_open_polygons_keep_their_detail_beside_the_cover(self):
        sink: list = []
        detailed = _gj_polygon(_ring(40, 10, 40.5, 10.5))
        gt._accumulate_coverage(detailed, sink)
        cells: set = set()
        gt._accumulate_coarse_cover(_gj_polygon(_ring(0, 40, 1, 41)), 3, cells)
        geom = shape(gt._coverage_feature(sink, OPEN, cells)["geometry"])
        self.assertTrue(any(p.equals_exact(shape(detailed), 1e-6)
                            or p.equals(shape(detailed)) for p in _polys(geom)))


def _mbtiles(path: Path, z: int, features: list[dict]) -> Path:
    blob = mapbox_vector_tile.encode([{"name": path.stem, "features": features}])
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE tiles (zoom_level INT, tile_column INT, "
                "tile_row INT, tile_data BLOB)")
    con.execute("INSERT INTO tiles VALUES (?,0,0,?)", (z, blob))
    con.commit()
    con.close()
    return path


def _feature(wkt: str, **props) -> dict:
    return {"geometry": wkt, "properties": props}


_POLY = "POLYGON ((1 1, 100 1, 100 100, 1 100, 1 1))"
_HOLED = ("POLYGON ((1 1, 1000 1, 1000 1000, 1 1000, 1 1), "
          "(100 100, 100 200, 200 200, 200 100, 100 100))")


@unittest.skipUnless(_HAVE_MVT, "needs mapbox_vector_tile")
class BuiltFileCheck(unittest.TestCase):
    def _check(self, z, features, bucket=RESTRICTED):
        with TemporaryDirectory() as tmp:
            path = _mbtiles(Path(tmp) / f"{bucket}.mbtiles", z, features)
            return gt.restricted_outline_violations(path, bucket)

    def test_a_shape_is_refused(self):
        out = self._check(9, [_feature(_POLY, place_id=f"{RESTRICTED}:1",
                                       namespace=RESTRICTED)])
        self.assertTrue(out and "polygon/line" in out[0], out)

    def test_a_line_is_refused(self):
        self.assertTrue(self._check(9, [_feature("LINESTRING (1 1, 50 50)",
                                                 namespace=RESTRICTED)]))

    def test_points_anchors_and_footprint_pass(self):
        self.assertEqual(self._check(7, [
            _feature("POINT (5 5)", place_id=f"{RESTRICTED}:1", namespace=RESTRICTED),
            _feature("POINT (6 6)", label=1, namespace=RESTRICTED),
            _feature(_POLY, coverage=1, namespace=RESTRICTED),
        ]), [])

    def test_footprint_above_its_zoom_or_switched_off_is_refused(self):
        cov = [_feature(_POLY, coverage=1, namespace=RESTRICTED)]
        self.assertTrue(self._check(gt._COVERAGE_MAXZOOM + 1, cov))
        with mock.patch.object(gt, "RESTRICTED_EXTENT_FOOTPRINT", False):
            self.assertTrue(self._check(3, cov))

    def test_a_detailed_footprint_with_rings_is_refused(self):
        out = self._check(5, [_feature(_HOLED, coverage=1, namespace=RESTRICTED)])
        self.assertTrue(out and "interior ring" in out[0], out)

    def test_open_bucket_is_not_decoded(self):
        self.assertEqual(self._check(9, [_feature(_POLY, namespace=OPEN)], OPEN), [])

    def test_unreadable_file_fails_closed(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / f"{RESTRICTED}.mbtiles"
            path.write_bytes(b"not a database")
            self.assertTrue(gt.restricted_outline_violations(path, RESTRICTED))

    def test_push_refuses_an_old_file(self):
        with TemporaryDirectory() as tmp:
            path = _mbtiles(Path(tmp) / f"{RESTRICTED}.mbtiles", 9,
                            [_feature(_POLY, namespace=RESTRICTED)])
            with mock.patch.object(gt.subprocess, "run") as run:
                self.assertFalse(gt.push_mbtiles_to_tileserver(path))
            run.assert_not_called()

    def test_publish_gate_refuses(self):
        with TemporaryDirectory() as tmp:
            path = _mbtiles(Path(tmp) / f"{RESTRICTED}.mbtiles", 9,
                            [_feature(_POLY, namespace=RESTRICTED)])
            ok, reasons = gt.publish_gate(RESTRICTED, {}, path)
            self.assertFalse(ok, reasons)


@unittest.skipUnless(_HAVE_TIPPECANOE and _HAVE_MVT,
                     "needs tippecanoe + tile-join on PATH and mapbox_vector_tile")
class EndToEndRestrictedBucket(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        assert_sandboxed()
        cls._tmp = TemporaryDirectory()
        tmp = Path(cls._tmp.name)
        docs, store = _hybrid_docs(RESTRICTED)
        _write_docs(tmp, RESTRICTED, docs)
        cls.out = tmp / "tiles"
        cls.out.mkdir()
        with mock.patch.object(gt, "STAGED_BASE_DIR", str(tmp)), \
             mock.patch.object(gt, "GeomStoreReader", lambda _dir: _FakeReader(store)), \
             mock.patch("processing.tilegen_bands.load_bands", return_value={}):
            cls.produced, cls.refusals, _ = gt.generate_tiles_from_staged(
                buckets=[RESTRICTED], output_dir=cls.out, deploy=False)
        cls.mbtiles = cls.out / f"{RESTRICTED}.mbtiles"

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_built_passes_the_gate_and_the_ledger_check(self):
        self.assertEqual(self.produced, [self.mbtiles])
        self.assertEqual(self.refusals, {})
        self.assertEqual(gt.restricted_outline_violations(self.mbtiles, RESTRICTED), [])
        ledger = gt_verify.read_ledger(self.mbtiles)
        failures, report = gt_verify.verify(self.mbtiles, ledger, require_shapes=True)
        self.assertEqual(failures, [], report)
        self.assertIn("withheld", "\n".join(report))


class CoarseFootprintMarkTests(unittest.TestCase):
    def test_only_a_footprint_with_a_withheld_cover_is_marked_coarse(self):
        import h3
        cells = {h3.latlng_to_cell(10.0, 20.0, 3)}
        open_shape = Point(0, 0).buffer(1)
        self.assertEqual(gt._coverage_feature([], "whg", cells)["properties"]["coarse"], 1)
        self.assertEqual(gt._coverage_feature([open_shape], "whg", cells)["properties"]["coarse"], 1)
        self.assertNotIn("coarse", gt._coverage_feature([open_shape], "whg")["properties"])

    def test_buffer_reaches_tippecanoe_only_when_asked(self):
        def argv(**kw):
            seen = {}

            def fake_run(cmd, **_):
                seen["cmd"] = [str(c) for c in cmd]
                return mock.Mock(returncode=1)

            with TemporaryDirectory() as tmp, \
                    mock.patch.object(gt.shutil, "which", return_value="tippecanoe"), \
                    mock.patch.object(gt.subprocess, "run", fake_run):
                src = Path(tmp) / "x.geojsonl"
                src.write_text("{}\n")
                gt.generate_tileset(src, Path(tmp) / "x.mbtiles", "x", "x", **kw)
            return seen["cmd"]

        tight = argv(buffer=0)
        self.assertEqual(tight[tight.index("--buffer") + 1], "0")
        self.assertNotIn("--buffer", argv())


if __name__ == "__main__":
    unittest.main()
