"""wd extractor: external identifiers (place#270) and BCE years (place#369).

Fixtures are shaped as the Wikidata JSON dump writes statements: ``rank``,
``mainsnak.datavalue``, ``qualifiers``, and times as
``-0399-00-00T00:00:00Z`` with a ``precision`` code.
"""

from __future__ import annotations

import gzip
import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import orjson

from clustering.config import KNOWN_ES_NAMESPACES
from processing.temporal import astronomical_year, wikibase_bounds

_spec = importlib.util.spec_from_file_location(
    "wikidata_places_ids",
    str(Path(__file__).resolve().parent.parent / "authorities" / "wikidata-places.py"),
)
wd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wd)


def _claim(value, rank="normal", p4390=None):
    claim = {
        "mainsnak": {"snaktype": "value",
                     "datavalue": {"value": value, "type": "string"}},
        "type": "statement",
        "rank": rank,
    }
    if p4390:
        claim["qualifiers"] = {"P4390": [{"datavalue": {
            "value": {"entity-type": "item", "id": p4390}}}]}
    return claim


def _time(time, precision=9, rank="normal"):
    return _claim({"time": time, "precision": precision, "timezone": 0,
                   "calendarmodel": "http://www.wikidata.org/entity/Q1985727"}, rank)


def _coords(lon, lat, globe="http://www.wikidata.org/entity/Q2", rank="normal"):
    return _claim({"latitude": lat, "longitude": lon, "precision": 0.0001,
                   "globe": globe}, rank)


def _entity(**claims):
    claims.setdefault("P625", [_coords(12.4833, 41.8933)])
    return {"id": "Q220", "type": "item",
            "labels": {"en": {"language": "en", "value": "Rome"}},
            "claims": claims}


def _doc(entity):
    doc, _ = wd.create_place_doc_fast(entity, orjson.dumps(entity))
    return doc


def _targets(doc):
    return [(r["relation_type"], r["related_place_id"])
            for r in doc.get("relations", [])]


class IdentifierRelations(unittest.TestCase):
    def test_every_indexed_namespace_identifier_becomes_a_relation(self):
        doc = _doc(_entity(
            P1566=[_claim("3169070")], P1584=[_claim("423025")],
            P1958=[_claim("2058")], P4711=[_claim("32180")]))
        self.assertEqual(_targets(doc), [
            ("sameAs", "gn:3169070"), ("sameAs", "pl:423025"),
            ("sameAs", "tm:2058"), ("sameAs", "chgis:hvd_32180")])
        for _, target in _targets(doc):
            self.assertIn(target.split(":")[0], KNOWN_ES_NAMESPACES,
                          "the harvest drops targets in unknown namespaces")

    def test_all_values_but_no_deprecated_or_malformed_ones(self):
        doc = _doc(_entity(P1584=[
            _claim("1", rank="deprecated"), _claim("423025"),
            _claim("423025"), _claim("579885", rank="preferred"),
            _claim("places/9"),
            {"mainsnak": {"snaktype": "somevalue"}, "rank": "normal"}]))
        self.assertEqual(_targets(doc), [
            ("sameAs", "pl:423025"), ("sameAs", "pl:579885")])

    def test_mapping_relation_type_qualifier(self):
        doc = _doc(_entity(P1584=[
            _claim("1", p4390="Q39893449"),    # exact
            _claim("2", p4390="Q39893184"),    # close
            _claim("3", p4390="Q39894595")]))  # broad: not identity
        self.assertEqual(_targets(doc), [
            ("sameAs", "pl:1"), ("closeMatch", "pl:2")])

    def test_tgn_is_recorded_beside_the_document_not_asserted(self):
        """place#259: TGN only as exactMatch where Getty and Wikidata agree."""
        claims = {"P1667": [_claim("7000874"), _claim("1", rank="deprecated")]}
        self.assertNotIn("relations", _doc(_entity(**claims)))
        self.assertEqual(wd.extract_tgn_rows("Q220", claims), [
            {"qid": "Q220", "tgn_id": "7000874", "mapping_type": None}])


class BceYears(unittest.TestCase):
    def test_astronomical(self):
        self.assertEqual(astronomical_year(-399), -398)   # Q913, per place#369
        self.assertEqual(astronomical_year(-1), 0)
        self.assertEqual(astronomical_year(1), 1)
        self.assertEqual(astronomical_year(-4_567_000_000), -4_567_000_000)

    def test_bounds_follow_wikibase_display(self):
        # Each pair was checked against wbformatvalue.
        self.assertEqual(wikibase_bounds(1200, 7), (1101, 1200))    # 12th c.
        self.assertEqual(wikibase_bounds(1150, 7), (1101, 1200))    # 12th c.
        self.assertEqual(wikibase_bounds(-500, 7), (-500, -401))    # 5th c. BCE
        self.assertEqual(wikibase_bounds(-400, 7), (-400, -301))    # 4th c. BCE
        self.assertEqual(wikibase_bounds(-500, 8), (-509, -500))    # 500s BCE
        self.assertEqual(wikibase_bounds(-495, 8), (-499, -490))    # 490s BCE
        self.assertEqual(wikibase_bounds(1200, 8), (1200, 1209))    # 1200s
        self.assertEqual(wikibase_bounds(2000, 6), (1001, 2000))    # 2nd mill.
        self.assertEqual(wikibase_bounds(-3000, 6), (-3000, -2001))
        self.assertEqual(wikibase_bounds(-100000, 3), (None, None))

    def test_exact_bce_inception_and_dissolution(self):
        spans = wd.build_wikidata_timespans({
            "P571": [_time("-0753-04-21T00:00:00Z", 11)],
            "P576": [_time("-0146-00-00T00:00:00Z")]})
        self.assertEqual(spans, [{"start": {"in": -752}, "end": {"in": -145}}])

    def test_coarse_bce_bounds_are_converted_after_widening(self):
        spans = wd.build_wikidata_timespans(
            {"P571": [_time("-0500-00-00T00:00:00Z", 7)]})   # 500-401 BCE
        self.assertEqual(spans, [{"start": {"earliest": -499, "latest": -400}}])

    def test_ce_years_are_unchanged_and_deprecated_dates_ignored(self):
        spans = wd.build_wikidata_timespans({"P571": [
            _time("-0900-00-00T00:00:00Z", rank="deprecated"),
            _time("+1066-00-00T00:00:00Z")]})
        self.assertEqual(spans, [{"start": {"in": 1066}}])

    def test_point_in_time_is_converted_too(self):
        spans = wd.build_wikidata_timespans(
            {"P585": [_time("-0044-03-15T00:00:00Z", 11)]})
        self.assertEqual(spans, [{"start": {"latest": -43}, "end": {"earliest": -43}}])


class CoordinatesAndRank(unittest.TestCase):
    MARS = "http://www.wikidata.org/entity/Q111"

    def test_off_earth_places_are_not_staged(self):
        entity = _entity(P625=[_coords(-133.8, 18.65, globe=self.MARS)])
        self.assertIsNone(_doc(entity))

    def test_the_best_ranked_earth_coordinate_wins(self):
        entity = _entity(P625=[
            _coords(1.0, 1.0, rank="deprecated"),
            _coords(2.0, 2.0, globe=self.MARS),
            _coords(3.0, 3.0),
            _coords(4.0, 4.0, rank="preferred")])
        point = _doc(entity)["geometries"][0]["repr_point"]
        self.assertEqual((point["lon"], point["lat"]), (4.0, 4.0))


class DumpPathAndRun(unittest.TestCase):
    def test_extractor_reads_the_file_the_fetcher_writes(self):
        from processing import fetch_authorities, settings
        conf = next(a for a in settings.AUTHORITIES if a["namespace"] == "wd")
        entry = conf["files"][0]
        self.assertEqual(
            str(fetch_authorities._target_filename(entry, "wd")),
            settings.WIKIDATA_DUMP_FILE)

    def test_stage_run_writes_places_and_tgn_side_output(self):
        entity = _entity(P1667=[_claim("7000874")], P1584=[_claim("423025")])
        with tempfile.TemporaryDirectory() as tmp:
            dump = Path(tmp) / "latest-all.json.gz"
            with gzip.open(dump, "wb") as f:
                f.write(b"[\n" + orjson.dumps(entity) + b",\n]\n")
            staged = []
            with mock.patch.object(wd, "write_staged_place_doc",
                                   lambda ns, doc: staged.append(doc)):
                wd.stage_wikidata(str(dump), f"{tmp}/refs.jsonl",
                                  f"{tmp}/p1014.jsonl", f"{tmp}/tgn.jsonl")
            self.assertEqual(_targets(staged[0]), [("sameAs", "pl:423025")])
            self.assertEqual(
                orjson.loads(Path(f"{tmp}/tgn.jsonl").read_bytes())["tgn_id"],
                "7000874")

    def test_a_broken_extractor_aborts_instead_of_skipping_everything(self):
        with tempfile.TemporaryDirectory() as tmp:
            dump = Path(tmp) / "latest-all.json.gz"
            with gzip.open(dump, "wb") as f:
                f.write((orjson.dumps(_entity()) + b",\n") * 3)
            boom = mock.Mock(side_effect=ValueError("boom"))
            with mock.patch.object(wd, "create_place_doc_fast", boom), \
                    mock.patch.object(wd, "MAX_ENTITY_ERRORS", 2), \
                    self.assertRaisesRegex(RuntimeError, "aborting"):
                wd.stage_wikidata(str(dump), f"{tmp}/refs.jsonl",
                                  f"{tmp}/p1014.jsonl", f"{tmp}/tgn.jsonl")


if __name__ == "__main__":
    unittest.main()
