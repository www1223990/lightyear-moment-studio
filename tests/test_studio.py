"""Tests for the separate local Web UI server (lightyear-moment-studio)."""
from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from lightyear_moment_studio.app import create_server


class TestStudioServer(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.out = Path(self.td.name) / "out"
        self.cache = Path(self.td.name) / "cache"
        self.srv = create_server("127.0.0.1", 0, default_output_dir=str(self.out),
                                 default_cache_dir=str(self.cache))
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.srv.server_address[:2]
        self.base = f"http://{host}:{port}"

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.thread.join(timeout=5)
        self.td.cleanup()

    def _get(self, path):
        try:
            with urllib.request.urlopen(self.base + path, timeout=10) as r:
                return r.status, r.read(), r.headers
        except urllib.error.HTTPError as e:
            return e.code, e.read(), e.headers

    def _post(self, path, payload):
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data, method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    def test_default_cache_dir_is_resolved_when_not_overridden(self):
        # Regression: constructor parameter must not shadow the registry helper.
        srv = create_server("127.0.0.1", 0)
        try:
            self.assertTrue(srv.manager.default_output_dir)
            self.assertTrue(srv.manager.default_cache_dir)
            self.assertNotEqual(srv.manager.default_cache_dir, "None")
        finally:
            srv.server_close()

    def test_health_catalog_defaults_and_index(self):
        code, body, hdr = self._get("/")
        self.assertEqual(code, 200)
        self.assertIn("text/html", hdr.get("Content-Type", ""))
        self.assertIn("Lightyear Moment Studio", body.decode("utf-8"))
        self.assertIn("anchorLat", body.decode("utf-8"))
        self.assertIn("anchorLon", body.decode("utf-8"))
        code, body, _ = self._get("/api/health")
        self.assertEqual(code, 200)
        d = json.loads(body)
        self.assertTrue(d["ok"])
        self.assertTrue(d["online_primary"])
        code, body, _ = self._get("/api/catalog")
        self.assertEqual(code, 200)
        cat = json.loads(body)
        self.assertGreaterEqual(len(cat["entries"]), 10)
        self.assertTrue(cat["online_primary"])
        names = {e["name"] for e in cat["entries"]}
        self.assertIn("J0437-4715", names)
        self.assertIn("J0835-4510", names)
        code, body, _ = self._get("/api/defaults")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body)["output_dir"], str(self.out))

    def test_invalid_requests_are_rejected(self):
        code, d = self._post("/api/jobs", {"mode": "anniversary", "count": 8})
        self.assertEqual(code, 400)
        self.assertIn("时间", d["error"])
        code, d = self._post("/api/jobs", {"mode": "anniversary", "count": 8,
                                           "anchor_time": "2024-10-17T16:08:40Z",
                                           "format": "dice"})
        self.assertEqual(code, 400)
        code, d = self._post("/api/jobs", {"mode": "generate", "format": "range",
                                           "range_min": 10, "range_max": 1})
        self.assertEqual(code, 400)
        code, _, _ = self._get("/api/jobs/does-not-exist")
        self.assertEqual(code, 404)
        # anniversary auto selection requires both coordinates
        code, d = self._post("/api/jobs", {
            "mode": "anniversary", "pulsar": "auto", "anchor_time": "2024-10-17T16:08:40Z",
            "count": 8, "format": "decimal", "offline": True,
        })
        self.assertEqual(code, 400)
        self.assertIn("纬度", d["error"])
        code, d = self._post("/api/jobs", {
            "mode": "anniversary", "pulsar": "auto", "anchor_time": "2024-10-17T16:08:40Z",
            "count": 8, "format": "decimal", "lat": 23.4,
        })
        self.assertEqual(code, 400)
        code, d = self._post("/api/jobs", {
            "mode": "anniversary", "pulsar": "auto", "anchor_time": "2024-10-17T16:08:40Z",
            "count": 8, "format": "decimal", "lat": 123.0, "lon": 113.0,
        })
        self.assertEqual(code, 400)
        self.assertIn("纬度", d["error"])

    def test_end_to_end_generate_job_and_file_endpoints(self):
        # offline=True so the test exercises the auto job flow without network.
        code, d = self._post("/api/jobs", {"mode": "generate", "pulsar": "auto",
                                           "count": 16, "format": "decimal",
                                           "offline": True})
        self.assertEqual(code, 202, d)
        job_id = d["job_id"]
        rec = None
        deadline = time.time() + 30
        while time.time() < deadline:
            code, body, _ = self._get(f"/api/jobs/{job_id}")
            self.assertEqual(code, 200)
            rec = json.loads(body)
            if rec["status"] in ("completed", "error"):
                break
            time.sleep(0.15)
        self.assertIsNotNone(rec)
        self.assertEqual(rec["status"], "completed", rec.get("error"))
        res = rec["result"]
        job_dir = Path(res["job_dir"])
        self.assertTrue(job_dir.is_dir())
        self.assertTrue((job_dir / "result.txt").is_file())
        self.assertTrue((job_dir / "report.json").is_file())
        self.assertTrue((job_dir / "provenance.json").is_file())
        self.assertEqual(res["source"]["source_status"], "local_repository_fallback")
        self.assertFalse(res["honesty"]["salt_persisted"])
        # result file endpoint
        code, body, hdr = self._get(f"/api/jobs/{job_id}/file?name=result.txt")
        self.assertEqual(code, 200)
        self.assertEqual(len(body.decode("utf-8").strip()), 16)
        # provenance endpoint has no signed/presigned URL markers
        code, body, _ = self._get(f"/api/jobs/{job_id}/file?name=provenance.json")
        self.assertEqual(code, 200)
        prov = json.loads(body)
        self.assertEqual(prov["job"]["mode"], "generate")
        self.assertNotIn("X-Amz-Signature", body.decode("utf-8"))
        # file whitelist blocks arbitrary names
        code, _, _ = self._get(f"/api/jobs/{job_id}/file?name=../secret.txt")
        self.assertEqual(code, 404)
        # job list contains this job
        code, body, _ = self._get("/api/jobs")
        self.assertEqual(code, 200)
        jobs = json.loads(body)["jobs"]
        self.assertTrue(any(j["job_id"] == job_id for j in jobs))

    def test_end_to_end_anniversary_observed_window(self):
        code, d = self._post("/api/jobs", {
            "mode": "anniversary", "pulsar": "J0437-4715",
            "anchor_time": "2024-10-17T16:08:40Z", "count": 8,
            "format": "decimal", "offline": True,
        })
        self.assertEqual(code, 202, d)
        job_id = d["job_id"]
        rec = None
        deadline = time.time() + 30
        while time.time() < deadline:
            _, body, _ = self._get(f"/api/jobs/{job_id}")
            rec = json.loads(body)
            if rec["status"] in ("completed", "error"):
                break
            time.sleep(0.15)
        self.assertEqual(rec["status"], "completed", rec.get("error"))
        self.assertEqual(rec["result"]["honesty"]["anchor_mode"], "observed_window")
        self.assertFalse(rec["result"]["honesty"]["phase_extrapolated"])

    def test_anniversary_auto_selection_uses_observer_coordinates(self):
        # At this anchor and Guangzhou coordinates, J0437-4715 is highest among
        # the registered real sources; the job must use the supplied coordinates.
        code, d = self._post("/api/jobs", {
            "mode": "anniversary", "pulsar": "auto",
            "anchor_time": "2024-10-17T16:08:40Z", "count": 8,
            "format": "decimal", "offline": True,
            "lat": 23.417, "lon": 113.089,
        })
        self.assertEqual(code, 202, d)
        job_id = d["job_id"]
        rec = None
        deadline = time.time() + 30
        while time.time() < deadline:
            _, body, _ = self._get(f"/api/jobs/{job_id}")
            rec = json.loads(body)
            if rec["status"] in ("completed", "error"):
                break
            time.sleep(0.15)
        self.assertEqual(rec["status"], "completed", rec.get("error"))
        self.assertEqual(rec["result"]["pulsar"]["selected"], "J0437-4715")
        self.assertEqual(rec["result"]["pulsar"]["selection_note"],
                         "auto_highest_altitude_among_registered_real_sources")
        self.assertEqual(rec["result"]["honesty"]["anchor_mode"], "observed_window")
        self.assertEqual(rec["params"]["lat"], 23.417)
        self.assertEqual(rec["params"]["lon"], 113.089)

        # A different anchor where J1022+1001 is highest must switch selection.
        code, d = self._post("/api/jobs", {
            "mode": "anniversary", "pulsar": "auto",
            "anchor_time": "2024-10-13T23:33:30Z", "count": 8,
            "format": "decimal", "offline": True,
            "lat": 23.417, "lon": 113.089,
        })
        self.assertEqual(code, 202, d)
        job_id = d["job_id"]
        rec = None
        deadline = time.time() + 30
        while time.time() < deadline:
            _, body, _ = self._get(f"/api/jobs/{job_id}")
            rec = json.loads(body)
            if rec["status"] in ("completed", "error"):
                break
            time.sleep(0.15)
        self.assertEqual(rec["status"], "completed", rec.get("error"))
        self.assertEqual(rec["result"]["pulsar"]["selected"], "J1022+1001")


if __name__ == "__main__":
    unittest.main()