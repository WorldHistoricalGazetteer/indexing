"""The steps of a per-dataset job after search indexing: embeddings, tiles,
registry row; the licence and withdrawal rules they rely on; tileset removal.

All steps are off unless switched on, and none may fail an indexed job or be
reported as done when it did not happen. No module is run, nothing is contacted.

Run package-qualified (``python -m unittest tests.test_dataset_job_stages``).
"""

from __future__ import annotations

import json
import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from gateway import dataset_jobs as dj
from gateway.reingest import ReingestStatusResponse
from processing import generate_tiles as gt
from processing import local_dataset_job as ldj
from processing import push_gazetteer_inventory as push
from processing import update_tileserver_config as utc
from processing import whg_dataset_sidecar as side
from tests import test_local_dataset_job as base
from tests._sandbox import assert_sandboxed

DS = base.DS


class _Stages(base._RunnerSandbox):
    def setUp(self):
        super().setUp()
        for k in (ldj.EMBED_ENV, ldj.TILES_ENV, ldj.REGISTRY_ENV):
            os.environ.pop(k, None)
        os.environ[ldj.TILES_DIR_ENV] = str(self.tmp / "tiles")
        self.records[DS] = dict(base.PUBLISHED, license_spdx="CC-BY-4.0", redistributable=True)
        self.features[DS] = [base._lpf(1, "a", "A", base._point(-0.1, 51.5))]
        self.modules: list[tuple[str, list[str]]] = []
        self.fail_module = None
        self.bare = [["x"], []]            # toponyms without a vector: before, after
        self.push_output = '{\n "upserted": 1,\n "errors": []\n}'
        self.steps.run_module = self._run_module
        self.steps.which = lambda tool: "/usr/bin/" + tool

    def _run_module(self, module, argv):
        name = module.rsplit(".", 1)[-1]
        self.modules.append((name, argv))
        if self.fail_module == name:
            return 1, "boom\nthe last line"
        if name == "backfill_embeddings" and argv[0] == "export":
            rows = self.bare.pop(0)
            Path(argv[argv.index("--out") + 1]).write_text(
                "".join(json.dumps({"id": r}) + "\n" for r in rows))
        if name == "generate_tiles" and "--no-deploy" in argv:
            out = Path(argv[argv.index("--output-dir") + 1])
            out.mkdir(parents=True, exist_ok=True)
            (out / f"whg-{DS}.mbtiles").write_bytes(b"x")
        return 0, self.push_output if name == "push_gazetteer_inventory" else ""

    def switch_on(self, tiles="publish"):
        os.environ.update({ldj.EMBED_ENV: "1", ldj.TILES_ENV: tiles, ldj.REGISTRY_ENV: "1"})

    def stages(self):
        _, rc = self.run_job()
        state = dj.read_state(base.JOB)
        self.assertEqual((rc, state["status"]), (0, "completed"), state)
        return state["stages"]


class TestStages(_Stages):
    def test_all_off_runs_nothing_and_says_so(self):
        got = self.stages()
        self.assertEqual(self.modules, [])
        self.assertTrue(all(v.startswith("disabled") for v in got.values()), got)
        self.assertEqual(sorted(got), ["embeddings", "registry", "tiles"])

    def test_all_on(self):
        self.switch_on()
        got = self.stages()
        self.assertEqual(got, {"embeddings": "ok: 1 toponyms embedded",
                               "tiles": f"ok: whg-{DS} published", "registry": "ok"})
        self.assertEqual([m for m, _ in self.modules],
                         ["backfill_embeddings"] * 4 + ["generate_tiles", "generate_tiles",
                          "update_tileserver_config", "push_gazetteer_inventory"])
        self.assertIn(f"whg:{DS}:", self.modules[0][1])
        self.assertNotIn("--skip-tileserver-check", self.modules[-1][1])
        entry = json.loads((self.staged / "whg" / "datasets" / DS / "dataset.json").read_text())
        self.assertEqual((entry["license_spdx"], entry["redistributable"]), ("CC-BY-4.0", True))

    def test_a_failing_step_is_recorded_and_does_not_fail_the_job(self):
        self.switch_on()
        self.fail_module = "generate_tiles"
        got = self.stages()
        self.assertEqual(got["tiles"], "failed: generate_tiles exited 1: the last line")
        self.assertEqual(got["registry"], "ok")  # its own tileserver check decides

    def test_vectors_still_missing_is_a_failure(self):
        self.switch_on()
        self.bare = [["x", "y"], ["y"]]
        self.assertEqual(self.stages()["embeddings"],
                         "failed: 1 of 2 toponyms still have no vector")

    def test_missing_tippecanoe_is_blocked_and_nothing_is_built(self):
        self.switch_on()
        self.steps.which = lambda tool: None
        self.assertTrue(self.stages()["tiles"].startswith("blocked: tippecanoe, tile-join"))
        self.assertNotIn("generate_tiles", [m for m, _ in self.modules])

    def test_build_only_deploys_nothing(self):
        self.switch_on(tiles="build")
        self.assertTrue(self.stages()["tiles"].startswith("built, not published"))
        calls = [a for m, a in self.modules if m in ("generate_tiles", "update_tileserver_config")]
        self.assertEqual(len(calls), 1)
        self.assertIn("--no-deploy", calls[0])

    def test_registry_needs_a_confirmed_upsert(self):
        self.switch_on()
        self.push_output = '{"upserted": 0, "errors": ["bad row"]}'
        self.assertTrue(self.stages()["registry"].startswith("failed"))

    def test_registry_is_skipped_when_withdrawn_during_the_job(self):
        self.switch_on()
        records = [self.records[DS], None]
        self.steps.discover = lambda ds: records.pop(0)
        self.assertTrue(self.stages()["registry"].startswith("skipped"))

    def test_timeout_in_a_later_step_leaves_the_job_completed(self):
        runner = ldj.Runner(base.JOB, DS, "index", es_host="http://fake:1", steps=self.steps)
        runner.phase = "tiles"
        runner.on_alarm()
        state = dj.read_state(base.JOB)
        self.assertEqual(state["status"], "completed")
        self.assertTrue(state["stages"]["tiles"].startswith("failed: timeout"))

    def test_retract_takes_the_tileset_out_and_drops_the_local_build(self):
        self.records.clear()
        local = self.tmp / "tiles" / f"whg-{DS}.mbtiles"
        local.parent.mkdir(parents=True)
        local.write_bytes(b"x")
        os.environ[ldj.TILES_ENV] = "publish"
        dj.create_state("1700000000001", DS, "retract")
        _, rc = self.run_job("retract", job="1700000000001")
        self.assertEqual(rc, 0, dj.read_state("1700000000001"))
        self.assertFalse(local.exists())
        self.assertEqual(self.modules, [("update_tileserver_config",
                                         ["--bucket", f"whg-{DS}", "--remove", "--execute"])])

    def test_a_second_retraction_also_succeeds(self):
        # A v4 withdrawal can ask twice (its own task and the ingestion record).
        self.records.clear()
        for job in ("1700000000001", "1700000000002"):
            dj.create_state(job, DS, "retract")
            _, rc = self.run_job("retract", job=job)
            self.assertEqual(rc, 0, dj.read_state(job))

    def test_stages_reach_the_api_only_when_recorded(self):
        state = {"job_id": "1", "status": "completed"}
        self.assertNotIn("stages", ReingestStatusResponse(**dj.status_payload(state)).model_dump())
        state["stages"] = {"tiles": "ok"}
        self.assertEqual(ReingestStatusResponse(**dj.status_payload(state)).model_dump()["stages"],
                         {"tiles": "ok"})


class _Tree(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        assert_sandboxed()

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for target in (mock.patch.object(gt, "STAGED_BASE_DIR", str(self.root)),
                       mock.patch.object(push, "STAGED_BASE_DIR", str(self.root))):
            target.start()
            self.addCleanup(target.stop)
        gt._whg_outlines_withheld.cache_clear()

    def write(self, rel, obj, lines=False):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(o) + "\n" for o in obj) if lines else json.dumps(obj))
        return path


class TestSidecarRules(_Tree):
    def aggregate(self, *entries):
        self.write("_aggregates/whg.datasets.json", {"datasets": list(entries)})

    def test_retracted_dataset_is_not_rebuilt_and_its_own_sidecar_wins(self):
        self.aggregate({"id": "whg:1", "dataset_status": "published"},
                       {"id": "whg:2"}, {"id": "whg:3", "dataset_status": "pending"})
        self.write("whg/datasets/1/dataset.json", {"id": "whg:1", "dataset_status": "retracted"})
        self.assertEqual(gt._load_whg_dataset_sub_ids(), ["2"])
        self.write("whg/datasets/1/final/places.jsonl", [{"place_id": "whg:1:a"}], lines=True)
        self.assertEqual(list(gt._iter_bucket_docs("whg-1", "whg")), [])

    def test_bucket_reads_the_per_dataset_documents(self):
        self.write("whg/datasets/5/final/places.jsonl", [{"place_id": "whg:5:a"}], lines=True)
        self.assertEqual([d["place_id"] for d in gt._iter_bucket_docs("whg-5", "whg")],
                         ["whg:5:a"])

    def test_outlines_withheld_unless_redistribution_is_stated(self):
        doc = {"place_id": "whg:5:a", "geometries": [{"has_geom": True}]}
        for entry, withheld in (({"id": "whg:5"}, False),                          # not reported
                                ({"id": "whg:5", "redistributable": True}, False),
                                ({"id": "whg:5", "redistributable": None}, True)):
            self.write("whg/datasets/5/dataset.json", entry)
            gt._whg_outlines_withheld.cache_clear()
            self.assertIs(side.outlines_withheld(self.root, "5"), withheld, entry)
            self.assertEqual(gt._restricted_source(doc, "whg") == "whg", withheld, entry)


class TestRegistryRow(_Tree):
    def test_measured_from_this_dataset_alone(self):
        meta = {"id": "whg:5", "title": "Five", "dataset_status": "published",
                "license_spdx": "CC-BY-4.0", "record_count": 99}
        self.write("whg/datasets/5/dataset.json", meta)
        self.write("whg/datasets/5/final/places.jsonl", [{
            "place_id": "whg:5:a",
            "geometries": [{"h3_centroid": "851fb467fffffff", "h3_cover": ["851fb467fffffff"],
                            "timespans": [{"start": 1200, "end": 1300}]}]}], lines=True)
        with mock.patch.object(push, "build_single_authority_entry",
                               side_effect=AssertionError("whole whg namespace consulted")):
            row = push.build_single_dataset_entry("5")
        self.assertEqual((row["id"], row["record_count"], row["license_spdx"]),
                         ("whg:5", 1, "CC-BY-4.0"), row)
        self.assertIn("1200", json.dumps(row))
        self.assertIn("1300", json.dumps(row))
        self.write("whg/datasets/5/dataset.json", dict(meta, dataset_status="retracted"))
        with self.assertRaises(RuntimeError):
            push.build_single_dataset_entry("5")


class TestRemoveTilesets(unittest.TestCase):
    def run_remove(self, buckets, http="404", up=True):
        self.written, self.commands = [], []

        def ssh(cmd, **kw):
            self.commands.append(cmd)
            return subprocess.CompletedProcess([], 0, http if "curl" in cmd else "", "")

        with mock.patch.multiple(
                utc, _ssh=ssh, restart_tileserver=lambda: up,
                read_remote_config=lambda: {"data": {"whg-5": {}, "gn": {}}},
                write_remote_config=lambda cfg: self.written.append(cfg) or "backup",
                rollback_config=mock.DEFAULT, snapshot_config_to_repo=mock.DEFAULT) as m:
            self.rollback = m["rollback_config"]
            return utc.remove_tilesets(buckets, execute=True)

    def test_removes_verifies_and_renames(self):
        self.assertTrue(self.run_remove(["whg-5"]))
        self.assertEqual(self.written, [{"data": {"gn": {}}}])
        self.assertIn("whg-5.mbtiles.retracted", self.commands[-1])

    def test_only_contributed_datasets(self):
        self.assertFalse(self.run_remove(["gn"]))
        self.assertEqual((self.written, self.commands), ([], []))

    def test_still_served_or_no_restart_is_a_failure(self):
        self.assertFalse(self.run_remove(["whg-5"], http="200"))
        self.assertFalse(self.run_remove(["whg-5"], up=False))
        self.rollback.assert_called_once_with("backup")


if __name__ == "__main__":
    unittest.main()
