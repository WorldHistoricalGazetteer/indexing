"""place#315: Trismegistos lacunae are not names; Latin in the Greek field is ``la``.

Run: ``python -m unittest tests.test_tm_lacuna_latin_315`` (package-qualified;
never ``discover -s tests``).

The ``BuildPlaceDoc`` tests fail on the pre-fix extractor: it emitted
``[ ]@grc`` / ``.[ ]@grc`` / ``templum Mercurii@grc`` / ``mons Arueri@grc``.
"""

from __future__ import annotations

import sqlite3
import unittest
import unicodedata

from authorities.trismegistos import places as tm
from processing import fix_tm_lacuna_latin_toponyms as fix


def _row(tm_id, **kw) -> dict:
    row = {k: "" for k in ("country", "region", "nomos_code", "latin_name",
                           "standard_name", "full_name", "status", "ethnicon",
                           "location", "greek_unicode", "egyptian_unicode",
                           "coptic_unicode", "province", "coordinates",
                           "begin_date_fmt", "end_date_fmt")}
    row.update(tm_geo_id=tm_id, begin_date=100, end_date=399)
    row.update(kw)
    return row


# The real TM rows (tm_geo.db), trimmed to their name fields.
ROW_8783 = _row(8783, standard_name="[ ]", full_name="Egypt, 00b - [ ]",
                greek_unicode="[ ]", country="Egypt", status="village: kome")
ROW_11654 = _row(11654, standard_name=".[ ]", full_name="Egypt, .[ ]",
                 greek_unicode=".[ ]", country="Egypt", status="village?")
ROW_42654 = _row(42654, standard_name="[ ]", latin_name="[ ]",
                 full_name="unknown, [ ]", status="water")
ROW_42522 = _row(42522, standard_name="Kynoura", latin_name="[ ]",
                 full_name="Greece, Kynoura", country="Greece")
ROW_10792 = _row(10792, standard_name="...", full_name="Egypt, L13? - ...",
                 egyptian_unicode="...", country="Egypt")
ROW_66146 = _row(66146, standard_name="Templum Mercurii",
                 full_name="United Kingdom, Britannia - Templum Mercurii",
                 greek_unicode="templum Mercurii", country="United Kingdom",
                 status="sanctuary, building: templum")
ROW_66147 = _row(66147, standard_name="Mons Arueri",
                 full_name="United Kingdom, Britannia - Mons Arueri (West Hill)",
                 greek_unicode="mons Arueri", country="United Kingdom",
                 status="mountain: mons")


def _ids(row) -> list[str]:
    return [t["toponym_id"] for t in tm.build_place_doc(row, [])["toponyms"]]


class IsLacuna(unittest.TestCase):
    def test_lacunae(self):
        for v in ("[ ]", ".[ ]", "...", "[ ]...", " [  ] ", "…", "[...]", "[ ]?"):
            self.assertTrue(tm.is_lacuna(v), v)

    def test_names_with_a_lacuna_inside_are_kept(self):
        for v in ("Ker[ ]is", "[ ]polis", "Psen[...]", "Kynoura", "a", "1"):
            self.assertFalse(tm.is_lacuna(v), v)

    def test_empty_is_not_a_lacuna(self):
        self.assertFalse(tm.is_lacuna(""))
        self.assertFalse(tm.is_lacuna("   "))


class GreekFieldLang(unittest.TestCase):
    def test_the_two_latin_names(self):
        self.assertEqual(tm.greek_field_lang("templum Mercurii"), "la")
        self.assertEqual(tm.greek_field_lang("mons Arueri"), "la")

    def test_real_greek_is_never_retagged(self):
        for v in ("Ἀλεξάνδρεια", "Ἱερὰ Νῆσος", "Πτολεμαΐς Ἑρμείου",
                  "Ἀφροδίτης πόλις", "templum Ἑρμοῦ"):  # any Greek char -> grc
            self.assertEqual(tm.greek_field_lang(v), "grc", v)

    def test_transliterated_greek_stays_grc(self):
        for v in ("Kome Ibion", "Nesos Ptolemaiou", "Psenarpsenesis topos",
                  "Hermou polis", "Oros Thebon", "Philadelpheia"):
            self.assertEqual(tm.greek_field_lang(v), "grc", v)

    def test_latin_without_a_listed_word_is_a_miss_not_a_mistag(self):
        # documented limit: stays grc
        self.assertEqual(tm.greek_field_lang("Londinium"), "grc")

    def test_other_scripts_stay_grc(self):
        self.assertEqual(tm.greek_field_lang("ⲡⲁⲛⲟⲥ mons"), "grc")  # Coptic letters


class BuildPlaceDoc(unittest.TestCase):
    """Fail on the pre-fix extractor."""

    def test_issue_lacunae_are_gone_from_every_field(self):
        self.assertEqual(_ids(ROW_8783), [])        # was [ ]@und, [ ]@grc
        self.assertEqual(_ids(ROW_11654), [])       # was .[ ]@und, .[ ]@grc
        self.assertEqual(_ids(ROW_42654), [])       # was [ ]@und, [ ]@la
        self.assertEqual(_ids(ROW_10792), [])       # was ...@und, ...@egy

    def test_title_fallback_does_not_reintroduce_a_lacuna(self):
        doc = tm.build_place_doc(ROW_8783, [])
        self.assertEqual(doc["title"], "[ ]")       # display title untouched
        self.assertEqual(doc["toponyms"], [])

    def test_real_names_survive_beside_a_lacuna(self):
        self.assertEqual(_ids(ROW_42522), ["Kynoura@und"])   # [ ]@la dropped

    def test_latin_in_greek_field_is_la(self):
        self.assertEqual(_ids(ROW_66146), ["Templum Mercurii@und", "templum Mercurii@la"])
        self.assertEqual(_ids(ROW_66147), ["Mons Arueri@und", "mons Arueri@la"])

    def test_greek_still_grc(self):
        row = _row(1, standard_name="Alexandria", greek_unicode="Ἀλεξάνδρεια")
        self.assertIn("Ἀλεξάνδρεια@grc", _ids(row))


@unittest.skipUnless(tm.DB_FILE.exists(), "tm_geo.db not present")
class WholeDatabase(unittest.TestCase):
    """Positive control first: the sweep must actually see TM's Greek names."""

    @classmethod
    def setUpClass(cls):
        conn = sqlite3.connect(f"file:{tm.DB_FILE}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        cls.docs = [tm.build_place_doc(dict(r), [])
                    for r in conn.execute("SELECT * FROM geo WHERE country != 'ghost name'")]
        conn.close()

    def test_sweep(self):
        grc = la_from_greek = 0
        for d in self.docs:
            for t in d["toponyms"]:
                name, lang = t["toponym_id"].rsplit("@", 1)
                self.assertFalse(tm.is_lacuna(name), (d["place_id"], name))
                if lang == "grc":
                    grc += 1
                    self.assertTrue(any(tm._is_greek_char(c) for c in name),
                                    (d["place_id"], name))
        la_from_greek = sum(1 for d in self.docs for t in d["toponyms"]
                            if t["toponym_id"] in ("templum Mercurii@la", "mons Arueri@la"))
        self.assertGreater(len(self.docs), 60_000)
        self.assertGreater(grc, 10_000)            # the presence the absences need
        self.assertEqual(la_from_greek, 2)


# ---------------------------------------------------------------------------
# The live-index fix script: pure planning, fed the live state of 2026-11-29
# ---------------------------------------------------------------------------

def _h(src, seq=1):
    return {"_source": src, "_seq_no": seq, "_primary_term": 1}


DOTS = sorted(fix._TM_10_DOTS)
LIVE_TOPONYMS = {
    "[ ]@grc": _h({"name": "[ ]", "lang": "grc", "namespaces": ["tm"],
                   "primary_namespace": "tm", "attestations": ["tm:8783"]}),
    ".[ ]@grc": _h({"name": ".[ ]", "lang": "grc", "namespaces": ["tm"],
                    "primary_namespace": "tm", "attestations": ["tm:11654"]}),
    "templum Mercurii@grc": _h({"name": "templum Mercurii", "lang": "grc", "script": "LATIN",
                                "namespaces": ["tm"], "primary_namespace": "tm",
                                "attestations": ["tm:66146"]}),
    "mons Arueri@grc": _h({"name": "mons Arueri", "lang": "grc", "script": "LATIN",
                           "namespaces": ["tm"], "primary_namespace": "tm",
                           "attestations": ["tm:66147"]}),
    "[ ]@": _h({"name": "[ ]", "namespaces": ["tm"], "primary_namespace": "tm",
                "attestations": ["tm:42654", "tm:8783"]}),
    ".[ ]@": _h({"name": ".[ ]", "namespaces": ["tm"], "primary_namespace": "tm",
                 "attestations": ["tm:11654"]}),
    "[ ]@la": _h({"name": "[ ]", "lang": "la", "namespaces": ["tm"],
                  "primary_namespace": "tm", "attestations": ["tm:42654", "tm:42522"]}),
    "[ ]...@": _h({"name": "[ ]...", "namespaces": ["tm"], "primary_namespace": "tm",
                   "attestations": ["tm:10623"]}),
    "[ ]...@egy": _h({"name": "[ ]...", "lang": "egy", "namespaces": ["tm"],
                      "primary_namespace": "tm", "attestations": ["tm:10623"]}),
    "...@egy": _h({"name": "...", "lang": "egy", "namespaces": ["tm"],
                   "primary_namespace": "tm", "attestations": DOTS}),
    "...@": _h({"name": "...", "namespaces": ["tm", "osm"], "primary_namespace": "tm",
                "attestations": ["osm:w251169652", DOTS[0], "osm:n8507558837"] + DOTS[1:]}),
    # a real Greek toponym attested by tm: must be ignored
    "Ἀλεξάνδρεια@grc": _h({"name": "Ἀλεξάνδρεια", "lang": "grc", "script": "GREEK",
                           "namespaces": ["tm"], "attestations": ["tm:1"]}),
}

_ROWS = {r["tm_geo_id"]: r for r in (ROW_8783, ROW_11654, ROW_42654, ROW_42522, ROW_10792,
                                      ROW_66146, ROW_66147)}


def _old_ids(row) -> list[str]:
    """What the pre-fix extractor wrote for these rows (the live state)."""
    out = []
    for f, lang in (("standard_name", "und"), ("latin_name", "la"), ("greek_unicode", "grc"),
                    ("egyptian_unicode", "egy")):
        if row[f]:
            tid = f"{row[f]}@{lang}"
            if tid not in out:
                out.append(tid)
    return out


def _live_places():
    rows = dict(_ROWS)
    for pid in ("tm:10623", "tm:10802", "tm:11384", "tm:11385", "tm:11433", "tm:11547"):
        n = int(pid[3:])
        if n == 10623:
            rows[n] = _row(n, standard_name="[ ]...", egyptian_unicode="[ ]...")
        else:
            rows[n] = _row(n, standard_name="...", egyptian_unicode="...")
    rows[58595] = _row(58595, standard_name="...[..]onos", greek_unicode="...[..]ωνος")
    return {f"tm:{n}": _h({"place_id": f"tm:{n}", "toponyms": _as_indexed(_old_ids(r))})
            for n, r in rows.items()}, rows


def _as_indexed(raw_ids):
    """What the LEGACY places pipeline stored (the live generation measured
    2026-11-29): label = source name, id cut."""
    out = []
    for raw in raw_ids:
        norm = fix.legacy_pipeline_normalise_ids([raw])
        if norm and norm[0] not in [t["toponym_id"] for t in out]:
            out.append({"toponym_id": norm[0], "label": raw.rsplit("@", 1)[0]})
    return out


class PipelineNormalise(unittest.TestCase):
    """The LEGACY port must agree with what the live places index holds
    (2026-11-29, built before the pipeline stopped cutting names)."""

    def test_legacy_matches_live_examples(self):
        f = fix.legacy_pipeline_normalise_ids
        self.assertEqual(f(["...[..]ωνος@grc"]), ["...@grc"])
        self.assertEqual(f(["..[ ] ἐποίκιον@grc"]), ["..@grc"])
        self.assertEqual(f([".[ ]@grc"]), [])     # "." < 2 chars
        self.assertEqual(f(["[ ]@grc"]), ["[ ]@grc"])  # '[' at 0 kept
        self.assertEqual(f(["Kynoura@und", "Kynoura@und"]), ["Kynoura@und"])

    def test_current_port_keeps_raw_ids(self):
        """``pipeline_normalise_ids`` mirrors the CURRENT schemas/places_pipeline.json."""
        f = fix.pipeline_normalise_ids
        self.assertEqual(f(["...[..]ωνος@grc"]), ["...[..]ωνος@grc"])
        self.assertEqual(f([".[ ]@grc"]), [".[ ]@grc"])
        self.assertEqual(f(["Kynoura@und", "Kynoura@und"]), ["Kynoura@und"])
        self.assertEqual(f(["Kynoura@", "@grc"]), [])


class FixScriptPlan(unittest.TestCase):
    def setUp(self):
        self.places, self.rows = _live_places()
        self.extractor = {f"tm:{n}": _ids(r) for n, r in self.rows.items()}

    def _plan(self, topo=LIVE_TOPONYMS, existing_la=None, extra=("tm:58595",)):
        tp = fix.plan_toponyms(topo, existing_la or {})
        hits = {pid: self.places[pid] for pid in
                {p for v in tp.values() for p in v["tm"]} | set(extra)
                if pid in self.places}
        pp = fix.plan_places(hits, tp)
        self.final = fix.final_place_ids(hits, pp)
        return tp, pp

    def _check(self, tp, pp, extractor=None):
        return fix.check_against_expected(tp, pp, self.final, extractor or self.extractor)

    def test_live_state_yields_exactly_the_reviewed_plan(self):
        tp, pp = self._plan()
        self.assertEqual(self._check(tp, pp), [])

    def test_wrong_pipeline_port_refuses(self):
        """The live (legacy-built) generation checked against the CURRENT port
        refuses on the cut id of tm:58595 — so ``--pipeline`` is load-bearing."""
        tp, pp = self._plan()
        problems = fix.check_against_expected(tp, pp, self.final, self.extractor,
                                              normalise=fix.pipeline_normalise_ids)
        self.assertTrue(any("tm:58595" in p for p in problems), problems)
        self.assertIs(fix.PIPELINE_PORTS["legacy"], fix.legacy_pipeline_normalise_ids)
        self.assertNotIn("tm:11654", pp)            # pipeline already dropped ".[ ]"
        self.assertEqual(self.places["tm:11654"]["_source"]["toponyms"], [])
        self.assertNotIn("tm:58595", pp)            # "...@grc" is a truncated real name
        self.assertEqual(self.final["tm:58595"], ["...@und", "...@grc"])
        self.assertNotIn("Ἀλεξάνδρεια@grc", tp)
        strip = tp["...@"]["new_source"]
        self.assertEqual(strip["attestations"], ["osm:w251169652", "osm:n8507558837"])
        self.assertEqual(strip["namespaces"], ["osm"])
        self.assertEqual(strip["primary_namespace"], "osm")
        self.assertEqual(tp["templum Mercurii@la"]["new_source"]["lang"], "la")
        self.assertNotIn("embedding", tp["templum Mercurii@la"]["new_source"])
        self.assertEqual(pp["tm:66146"]["new_ids"],
                         ["Templum Mercurii@und", "templum Mercurii@la"])
        self.assertEqual(pp["tm:66146"]["new_toponyms"][1]["label"], "templum Mercurii")
        self.assertEqual(pp["tm:8783"]["new_ids"], [])
        self.assertEqual(pp["tm:42522"]["new_ids"], ["Kynoura@und"])

    def test_refuses_an_extra_attestation(self):
        topo = dict(LIVE_TOPONYMS)
        src = dict(topo["[ ]@grc"]["_source"], attestations=["tm:8783", "tm:99999"])
        topo["[ ]@grc"] = _h(src)
        self.places["tm:99999"] = _h({"place_id": "tm:99999",
                                      "toponyms": [{"toponym_id": "[ ]@grc"}]})
        tp, pp = self._plan(topo)
        problems = self._check(tp, pp)
        self.assertTrue(any("[ ]@grc" in p for p in problems), problems)
        self.assertTrue(any("tm:99999" in p for p in problems), problems)

    def test_refuses_a_missing_toponym(self):
        topo = {k: v for k, v in LIVE_TOPONYMS.items() if k != "mons Arueri@grc"}
        tp, pp = self._plan(topo)
        self.assertTrue(self._check(tp, pp))

    def test_refuses_when_extractor_disagrees(self):
        tp, pp = self._plan()
        bad = dict(self.extractor, **{"tm:66146": ["Templum Mercurii@und"]})
        self.assertTrue(self._check(tp, pp, bad))

    def test_existing_la_target_is_augmented_not_created(self):
        existing = {"templum Mercurii@la": _h({"name": "templum Mercurii", "lang": "la",
                                               "namespaces": ["pl"],
                                               "attestations": ["pl:1"]}, seq=7)}
        tp = fix.plan_toponyms(LIVE_TOPONYMS, existing)
        self.assertEqual(tp["templum Mercurii@la"]["action"], "augment")
        self.assertEqual(tp["templum Mercurii@la"]["new_source"]["attestations"],
                         ["pl:1", "tm:66146"])

    def test_actions_are_guarded_and_places_are_partial_updates(self):
        tp, pp = self._plan()
        acts = fix.build_actions("toponyms_x", "places_x", tp, pp, "now")
        for a in acts:
            if a["_op_type"] == "create":
                continue
            self.assertIn("if_seq_no", a)
            self.assertIn("if_primary_term", a)
        place_acts = [a for a in acts if a["_index"] == "places_x"]
        self.assertEqual(len(place_acts), len(fix.EXPECTED_PLACES))
        self.assertTrue(all(a["_op_type"] == "update" and set(a["doc"]) == {"toponyms"}
                            for a in place_acts))
        ops = sorted(a["_op_type"] for a in acts if a["_index"] == "toponyms_x")
        self.assertEqual(ops.count("delete"), 10)
        self.assertEqual(ops.count("create"), 2)
        self.assertEqual(ops.count("update"), 1)

    def test_after_apply_nothing_is_planned(self):
        tp, pp = self._plan()
        after = {}
        for tid, h in LIVE_TOPONYMS.items():
            p = tp.get(tid)
            if p is None:
                after[tid] = h
            elif p["action"] == "strip":
                after[tid] = _h(dict(h["_source"], **p["new_source"]))
        for tid, p in tp.items():
            if p["action"] == "create":
                after[tid] = _h(p["new_source"])
        tp2 = fix.plan_toponyms(after, {})
        self.assertEqual(tp2, {})
        new_places = {pid: _h(dict(self.places[pid]["_source"], toponyms=p["new_toponyms"]))
                      for pid, p in pp.items()}
        self.assertEqual(fix.plan_places(new_places, tp2), {})


if __name__ == "__main__":
    unittest.main()
