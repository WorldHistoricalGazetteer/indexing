"""Plain forms added beside names that carry editorial notation (place#249)."""

from __future__ import annotations

import unittest

from processing.derived_names import add_derived_names, plain_forms


class PlainForms(unittest.TestCase):
    def test_forms(self):
        for name, want in (
            ("k(a)stel(l)u(m) Vartanị(---?)", ["kastellum Vartanị"]),
            ("WATLING STREET [ROMAN ROAD]", ["WATLING STREET"]),
            ("Abbasid Caliphate/Buyid Dynasty", ["Abbasid Caliphate", "Buyid Dynasty"]),
            ("伦敦;倫敦", ["伦敦", "倫敦"]),
            ("Springfield, Illinois", ["Springfield"]),
            ("1 / أسماء", ["أسماء"]),
        ):
            self.assertEqual(plain_forms(name), want, name)

    def test_nothing_is_invented_from_fragments_or_clean_names(self):
        for name in (".[...]ari", "[艹汾]川县", "London", "'bras spungs dgon", "(?)", "Á,LEṈENEȻ"):
            self.assertEqual(plain_forms(name), [], name)


class Docs(unittest.TestCase):
    doc = {"place_id": "pl:1", "toponyms": [
        {"toponym_id": "Roma (colonia)@la", "timespans": [{"start": {"in": 1}}]},
        {"toponym_id": "Roma@it"},
    ]}

    def test_original_is_kept_and_the_addition_is_marked(self):
        out = add_derived_names(self.doc)
        self.assertEqual(out["toponyms"][:2], self.doc["toponyms"])
        self.assertEqual(out["toponyms"][2:], [
            {"timespans": [{"start": {"in": 1}}], "toponym_id": "Roma@la", "derived": True}])
        self.assertIs(add_derived_names(out), out)

    def test_gb_is_left_alone(self):
        doc = {"place_id": "gb:1", "toponyms": [{"toponym_id": "Cross (Remains of)@en"}]}
        self.assertIs(add_derived_names(doc), doc)


if __name__ == "__main__":
    unittest.main()
