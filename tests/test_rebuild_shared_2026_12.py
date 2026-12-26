"""Code landed before the batched rebuild: place#305, #369, #246, #249, #256, #288."""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from processing.osm_boundary_geometry import build_timespans
from processing.temporal import (attested_window, dated_or_attested, lifespan,
                                 to_astronomical)
from processing.type_schemes import add_type_schemes, load_concept_labels

ROOT = Path(__file__).resolve().parent.parent


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _types(*entries):
    return {"place_id": "x:1", "types": [dict(e) for e in entries]}


class TypeSchemeTests(unittest.TestCase):
    labels = load_concept_labels(ROOT / "typesystem" / "data")
    hierarchy = {300008347: {"path": "300008347", "label_en": "inhabited places"},
                 300008791: {"path": "300008791", "label_en": "islands (landforms)"}}

    def one(self, identifier, label, source_label):
        doc = _types({"identifier": identifier, "label": label, "sourceLabel": source_label})
        entry = add_type_schemes(doc, self.labels, self.hierarchy)["types"][0]
        # identifier takes the URI and label stops naming the source (place#305).
        self.assertEqual((entry["identifier"], entry["sourceLabel"]),
                         (entry.get("uri", identifier), source_label))
        return entry.get("scheme"), entry.get("uri"), entry.get("conceptLabel")

    def test_osm_keeps_the_tag_key(self):
        _, uri, concept = self.one("stream", "osm", "waterway=stream")
        self.assertEqual(uri, "https://wiki.openstreetmap.org/wiki/Tag:waterway=stream")
        self.assertEqual(concept, "stream")
        _, uri, concept = self.one("yes", "ohm", "historic=yes")
        self.assertEqual(uri, "https://wiki.openstreetmap.org/wiki/Tag:historic=yes")
        self.assertIsNone(concept)

    def test_geonames_wikidata_pleiades(self):
        _, uri, concept = self.one("PPL", "P", "P.PPL")
        self.assertEqual(uri, "https://www.geonames.org/ontology#P.PPL")
        self.assertEqual(concept, "populated place")
        _, uri, concept = self.one("Q8502", "wikidata", "Q8502")
        self.assertEqual(uri, "http://www.wikidata.org/entity/Q8502")
        self.assertEqual(concept, "mountain")
        _, uri, concept = self.one("settlement", "pleiades", "settlement")
        self.assertEqual(uri, "https://pleiades.stoa.org/vocabularies/place-types/settlement")
        self.assertEqual(concept, "settlement")

    def test_aat_from_tgn_and_curie_and_uri(self):
        want = ("http://vocab.getty.edu/aat/", "http://vocab.getty.edu/aat/300008791",
                "islands (landforms)")
        self.assertEqual(self.one("300008791", "tgn", "getty-tgn:300008791"), want)
        self.assertEqual(self.one("aat:300008791", "ottnfs", "island"), want)
        self.assertEqual(self.one("http://vocab.getty.edu/aat/300008791", "island", "x"), want)

    def test_local_categories_move_to_label_and_have_no_identifier(self):
        doc = _types({"identifier": "named-place", "label": "gb1900", "sourceLabel": "map-label"},
                     {"identifier": "villages and small towns", "label": "chgis", "sourceLabel": "村镇"},
                     {"identifier": "place", "label": "tgn", "sourceLabel": "getty-tgn"})
        once = add_type_schemes(doc, self.labels, self.hierarchy)
        self.assertEqual([(t.get("identifier"), t["label"]) for t in once["types"]],
                         [(None, "named-place"), (None, "villages and small towns"),
                          (None, "place")])
        self.assertIs(add_type_schemes(once, self.labels, self.hierarchy), once)

    def test_schema_maps_every_field_written(self):
        props = json.loads((ROOT / "schemas/places.json").read_text())
        props = props["mappings"]["properties"]["types"]["properties"]
        for field in ("scheme", "schemeVersion", "uri", "conceptLabel"):
            self.assertEqual(props[field]["type"], "keyword")


class YearNumberingTests(unittest.TestCase):
    def test_rule(self):
        self.assertEqual([to_astronomical(y) for y in (-500, -1, 0, 30, None, -575000000)],
                         [-499, 0, 0, 30, None, -575000000])

    def test_pleiades_bce_years(self):
        pl = _load("pleiades_places", "authorities/pleiades-places.py")
        record = {"id": "1", "names": [{"romanized": "Roma", "language": "la",
                                        "start": -30, "end": 300}],
                  "locations": [{"geometry": {"type": "Point", "coordinates": [12.5, 41.9]},
                                 "start": -30, "end": 300}]}
        self.assertEqual(pl.extract_toponyms(record)[0]["timespans"],
                         [{"start": {"in": -29}, "end": {"in": 300}}])
        self.assertEqual(pl.extract_geometries(record)[0]["timespans"],
                         attested_window(-29, 300))

    def test_trismegistos_bce_years(self):
        tm = _load("tm_places", "authorities/trismegistos/places.py")
        row = {k: "" for k in ("full_name", "latin_name", "greek_unicode", "coptic_unicode",
                               "egyptian_unicode", "ethnicon", "country", "status")}
        row.update(tm_geo_id=1, standard_name="Aegae", coordinates="39.0,22.0",
                   begin_date=-228, end_date=-227)
        doc = tm.build_place_doc(row, [])
        self.assertEqual(doc["toponyms"][0]["timespans"], attested_window(-227, -226))


class BoundaryDateTests(unittest.TestCase):
    def test_osm_relation_without_dates_stays_attested(self):
        self.assertEqual(build_timespans({}, 2026), dated_or_attested(None, None, 2026))
        self.assertEqual(build_timespans({"start_date": "1650"}, 2026),
                         dated_or_attested(1650, None, 2026))

    def test_ohm_relation_uses_the_closure_rule(self):
        self.assertEqual(build_timespans({"end_date": "1932-01-01"}), lifespan(end=1932))
        self.assertEqual(build_timespans({}), [])


class ChgisTests(unittest.TestCase):
    chgis = _load("chgis_places", "authorities/chgis/places.py")

    def test_zero_coordinates_are_unknown(self):
        # hvd_1789 (0, 0) and hvd_1790 (0, 38.36) in the 2018 dump.
        self.assertIsNone(self.chgis.build_point("0.00000", "0.00000"))
        self.assertIsNone(self.chgis.build_point("0.00000", "38.359300"))
        self.assertEqual(self.chgis.build_point("119.3", "26.07")["coordinates"], [119.3, 26.07])

    def test_zero_years_are_unknown(self):
        self.assertEqual(self.chgis.build_timespans(0, 0), [])
        self.assertEqual(self.chgis.build_timespans(742, 0), [{"start": {"in": 742}}])
        self.assertEqual(self.chgis.build_timespans(0, 538), lifespan(end=538))
        self.assertEqual(self.chgis.build_timespans(-222, 9999), [{"start": {"in": -221}}])  # astronomical, place#369


class GeonamesNameTests(unittest.TestCase):
    gnt = _load("geonames_toponyms_2026_12", "authorities/geonames-toponyms.py")

    def parse(self, lang, value):
        return self.gnt.parse_alternatename_line(f"1\t669084\t{lang}\t{value}\t\t\t\t\t\t")

    def test_identifier_codes_are_not_names(self):
        for lang, value in (("lauc", "32884"), ("uicn", "87574848"),
                            ("geoid", "49620"), ("nuts", "DE25B")):
            self.assertEqual(self.parse(lang, value), (None,))
        self.assertEqual(self.parse("piny", "Jiāngxī")[1], "Jiāngxī@piny")

    def test_at_sign_in_a_name_is_not_a_language_tag(self):
        self.assertEqual(self.parse("en", "Ali @ I")[1], "Ali @ I@en")


class AreaResumeTests(unittest.TestCase):
    """A resumed run must not append a LineString for an area staged before."""

    def test_skipped_area_still_records_its_way(self):
        for script in ("osm-places.py", "ohm-places.py"):
            mod = _load(script[:-3].replace("-", "_") + "_resume", f"authorities/{script}")
            tracker = types.SimpleNamespace(should_skip=lambda t: True, increment=lambda t: None)
            handler = mod.__dict__["OSMHandler" if script.startswith("osm") else "OHMHandler"](
                tracker, lambda doc: self.fail("skipped area was staged again"))
            tags = _TagList(name="Lake", natural="water")
            area = types.SimpleNamespace(tags=tags, orig_id=lambda: 42)
            with mock.patch.object(handler, "wkbfab"):
                handler.area(area)
            self.assertEqual(handler.area_way_ids, {42}, script)


class _Tag:
    def __init__(self, k, v):
        self.k, self.v = k, v


class _TagList(list):
    def __init__(self, **tags):
        super().__init__(_Tag(k, v) for k, v in tags.items())

    def __contains__(self, key):
        return any(t.k == key for t in self)

    def __getitem__(self, key):
        return next(t.v for t in self if t.k == key)


class SourceYearTests(unittest.TestCase):
    def test_compilation_year_is_published_beside_coverage(self):
        from processing import push_gazetteer_inventory as push

        with mock.patch.object(push, "_read_temporal_extent", return_value=(1851, 1851)):
            self.assertEqual(push._source_year("kain_par"), 1851)
            self.assertEqual(push._published_temporal_extent("kain_par"), [None, 1851])
            self.assertIsNone(push._source_year("gb"))


if __name__ == "__main__":
    unittest.main()
