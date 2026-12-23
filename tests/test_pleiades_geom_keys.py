"""A skipped Pleiades location must not shift the geom-store key away from geometry_index."""
import importlib
import unittest
from unittest import mock

pl = importlib.import_module("authorities.pleiades-places")


class GeomKeys(unittest.TestCase):
    def test_keys_follow_kept_geometries(self):
        line = {"type": "LineString", "coordinates": [[0, 0], [1, 1]]}
        record = {"id": "1", "locations": [
            {},
            {"geometry": {"type": "Polygon", "coordinates": []}},
            {"geometry": line},
            {"geometry": line},
        ]}
        keys = []

        def fake(geom, timespans=None, geom_key=None):
            keys.append(geom_key)
            return {"has_geom": True}

        with mock.patch.object(pl, "enrich_geometry", fake):
            pl.extract_geometries(record)
        self.assertEqual([k.rsplit("_", 1)[1] for k in keys], ["0", "1"])


if __name__ == "__main__":
    unittest.main()
