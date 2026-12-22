"""The TGN extractor, end to end over a miniature ``explicit.zip``.

The triples copy the shapes of the 2026-01 Getty release (predicate URIs,
typed gYear literals, term URIs with and without a language suffix).
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from processing.temporal import to_astronomical
from processing.tgn_temporal import parse_gyear, parse_relation_dates

_PATH = Path(__file__).resolve().parent.parent / "authorities" / "tgn-places.py"
_spec = importlib.util.spec_from_file_location("tgn_places", str(_PATH))
tgn = importlib.util.module_from_spec(_spec)
with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
    _spec.loader.exec_module(tgn)

V = "http://vocab.getty.edu"
XL = "http://www.w3.org/2008/05/skos-xl#"
ONT = f"{V}/ontology#"
GYEAR = "http://www.w3.org/2001/XMLSchema#gYear"


def _t(s, p, o):
    return f"<{s}> <{p}> {o} .\n"


def _uri(u):
    return f"<{u}>"


def _term(tid, literal, lang=None, *, concept="1000001", pred="altLabel",
          kind=None, historic=None, start=None, end=None):
    term = f"{V}/tgn/term/{tid}"
    label = f'"{literal}"' + (f"@{lang}" if lang else "")
    ns = ONT if pred == "prefLabelGVP" else XL
    out = [_t(f"{V}/tgn/{concept}", ns + pred, _uri(term)),
           _t(term, XL + "literalForm", label)]
    if kind:
        out.append(_t(term, ONT + "termKind", _uri(f"{V}/term/kind/{kind}")))
    if historic:
        out.append(_t(term, ONT + "historicFlag", _uri(f"{V}/historic/{historic}")))
    if start:
        out.append(_t(term, ONT + "estStart", f'"{start}"^^<{GYEAR}>'))
    if end:
        out.append(_t(term, ONT + "estEnd", f'"{end}"^^<{GYEAR}>'))
    return "".join(out)


def _fixture(path):
    terms = "".join([
        _term("8-en", "Felsina", "en", historic="historic",
              start="-0146", end="0450"),
        _term("9-en", "Bologna", "en", pred="prefLabelGVP",
              kind="OfficialName"),
        # A non-English prefLabel must not displace the GVP title.
        _term("10-es", "Bolonia", "es", pred="prefLabel"),
        # One spelling, published both as a historic and as a current term.
        _term("100", "Bononia", historic="historic", end="-0001"),
        _term("101", "Bononia"),
        _term("102", "840", kind="ISOnumeric3"),
        _term("103", "US", "en", kind="ISOalpha2"),
        # A place whose only term is a code keeps it.
        _term("200", "XY", concept="1000002", pred="prefLabelGVP",
              kind="FIPSCode"),
        # `en` preferred beats both GVP and an earlier `en-GB` preferred.
        _term("300", "Wien", "de", concept="1000010", pred="prefLabelGVP"),
        _term("301", "Vienna-GB", "en-GB", concept="1000010", pred="prefLabel"),
        _term("302", "Vienna", "en", concept="1000010", pred="prefLabel"),
        _term("303", "Vindobona", "en", concept="1000010"),
        # No `en`: the first `en-*` preferred term, not the GVP one.
        _term("310", "Kobenhavn", "da", concept="1000011", pred="prefLabelGVP"),
        _term("311", "Copenhagen", "en-US", concept="1000011", pred="prefLabel"),
        _term("312", "Cheapinghaven", "en-GB", concept="1000011",
              pred="prefLabel"),
        # An English altLabel never titles; nor does a non-English prefLabel.
        _term("320", "Praha", "cs", concept="1000012", pred="prefLabelGVP"),
        _term("321", "Prague", "en", concept="1000012"),
        _term("322", "Praga", "es", concept="1000012", pred="prefLabel"),
        # An English preferred term that is a code is not emitted, so no title.
        _term("330", "Roma", "it", concept="1000013", pred="prefLabelGVP"),
        _term("331", "IT", "en", concept="1000013", pred="prefLabel",
              kind="ISOalpha2"),
    ])
    rel = f"{V}/tgn/rel/1000001-broader-1000003"
    hier = _t(rel, ONT + "estStart", f'"-0015"^^<{GYEAR}>') + \
        _t(rel, ONT + "estEnd", f'"0450"^^<{GYEAR}>')
    coords = "".join(
        _t(f"{V}/tgn/1000001-place", f"http://www.w3.org/2003/01/geo/wgs84_pos#{a}",
           f'"{v}"^^<http://www.w3.org/2001/XMLSchema#decimal>')
        for a, v in (("lat", "44.5"), ("long", "11.34")))
    members = {
        "TGNOut_PlaceMap.nt": _t(
            f"{V}/tgn/1000001", "http://xmlns.com/foaf/0.1/focus",
            _uri(f"{V}/tgn/1000001-place")),
        "TGNOut_Coordinates.nt": coords,
        "TGNOut_2Terms.nt": terms,
        "TGNOut_PlaceTypes.nt": "",
        "TGNOut_HierarchicalRels.nt": hier,
        "TGNOut_AssociativeRels.nt": "",
    }
    with zipfile.ZipFile(path, "w") as z:
        for name, body in members.items():
            z.writestr(name, body)


class BceNumberingTests(unittest.TestCase):

    def test_to_astronomical(self):
        self.assertEqual(
            [to_astronomical(y) for y in (-500, -1, 1, 450, None)],
            [-499, 0, 1, 450, None])

    def test_getty_gyear_is_historical(self):
        self.assertEqual(parse_gyear("-0146"), -145)
        self.assertEqual(parse_gyear("-0001"), 0)
        self.assertEqual(parse_gyear("0046"), 46)
        self.assertIsNone(parse_gyear(""))


class TgnExtractTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tmp:
            zip_path = Path(tmp) / "explicit.zip"
            _fixture(zip_path)
            docs = []
            out = io.StringIO()
            with mock.patch.object(
                    tgn, "write_staged_place_doc",
                    lambda namespace, doc: docs.append(doc)), \
                    contextlib.redirect_stdout(out):
                tgn.index_tgn(str(zip_path))
            cls.relations = parse_relation_dates(zip_path)
        cls.output = out.getvalue()
        cls.docs = {d["place_id"]: d for d in docs}
        cls.toponyms = {t["toponym_id"]: t
                        for t in cls.docs["tgn:1000001"]["toponyms"]}

    def test_code_terms_are_not_names(self):
        self.assertEqual(set(self.toponyms),
                         {"Felsina@en", "Bologna@en", "Bolonia@es", "Bononia@und"})
        self.assertEqual(self.docs["tgn:1000001"]["title"], "Bologna")

    def test_place_with_only_a_code_is_not_lost(self):
        self.assertEqual(
            [t["toponym_id"] for t in self.docs["tgn:1000002"]["toponyms"]],
            ["XY@und"])

    def test_title_prefers_the_english_preferred_term(self):
        self.assertEqual(
            {i: self.docs[f"tgn:{i}"]["title"]
             for i in ("1000010", "1000011", "1000012", "1000013")},
            {"1000010": "Vienna", "1000011": "Copenhagen",
             "1000012": "Praha", "1000013": "Roma"})

    def test_title_sources_are_counted(self):
        # GVP: 1000001, 1000002, 1000012, 1000013; English: 1000010, 1000011.
        self.assertIn("Titles: 2 English preferred term, 4 prefLabelGVP "
                      "fallback, 0 first-toponym fallback (of 6)", self.output)

    def test_historic_flag(self):
        self.assertEqual(self.toponyms["Felsina@en"]["historic_flag"], "historic")
        self.assertNotIn("historic_flag", self.toponyms["Bologna@en"])
        self.assertEqual(self.toponyms["Bononia@und"]["historic_flag"],
                         "currentAndHistoric")

    def test_merged_spelling_keeps_both_terms_dates(self):
        spans = self.toponyms["Bononia@und"]["timespans"]
        self.assertEqual(len(spans), 2)
        self.assertIn({"start": {"latest": 0}, "end": {"in": 0}}, spans)

    def test_term_and_relation_bce_years_are_astronomical(self):
        self.assertEqual(self.toponyms["Felsina@en"]["timespans"],
                         [{"start": {"in": -145}, "end": {"in": 450}}])
        self.assertEqual(self.relations["1000001"][:2], (-14, 450))
        self.assertEqual(
            self.docs["tgn:1000001"]["geometries"][0]["timespans"],
            [{"start": {"in": -14}, "end": {"in": 450}}])


if __name__ == "__main__":
    unittest.main()
