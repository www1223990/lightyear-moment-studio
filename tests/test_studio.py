"""Tests for the separate local Web UI server (lightyear-moment-studio)."""
from __future__ import annotations

import hashlib
import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from lightyear_moment.multisource.sources import resolve_data_root
from lightyear_moment_studio.app import create_server


class TestStudioServer(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.out = Path(self.td.name) / "out"
        self.cache = Path(self.td.name) / "cache"
        self.state = Path(self.td.name) / "state"
        self.srv = create_server("127.0.0.1", 0, default_output_dir=str(self.out),
                                 default_cache_dir=str(self.cache),
                                 default_state_dir=str(self.state))
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.srv.server_address[:2]
        self.base = f"http://{host}:{port}"

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.thread.join(timeout=5)
        self.td.cleanup()

    def _wait_job(self, job_id, timeout=60):
        rec = None
        deadline = time.time() + timeout
        while time.time() < deadline:
            code, body, _ = self._get(f"/api/jobs/{job_id}")
            self.assertEqual(code, 200)
            rec = json.loads(body)
            if rec["status"] in ("completed", "error"):
                return rec
            time.sleep(0.15)
        self.fail(f"job {job_id} did not finish in {timeout}s: {rec}")

    def _multisource_catalog(self):
        code, body, _ = self._get("/api/multisource/sources")
        self.assertEqual(code, 200, body[:300])
        return json.loads(body)

    def _start_wait_multisource(self, payload):
        code, d = self._post("/api/jobs", {"mode": "multisource", **payload})
        self.assertEqual(code, 202, d)
        return self._wait_job(d["job_id"])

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
        self.assertIn("pulsarSource", body.decode("utf-8"))
        self.assertIn("CTPA", body.decode("utf-8"))
        self.assertIn("FAST", body.decode("utf-8"))
        code, body, _ = self._get("/api/health")
        self.assertEqual(code, 200)
        d = json.loads(body)
        self.assertTrue(d["ok"])
        self.assertTrue(d["online_primary"])
        code, body, _ = self._get("/api/catalog")
        self.assertEqual(code, 200)
        cat = json.loads(body)
        self.assertGreaterEqual(len(cat["entries"]), 137)
        self.assertEqual(cat["entry_count"], len(cat["entries"]))
        self.assertTrue(cat["online_primary"])
        self.assertEqual([o["key"] for o in cat["source_options"]],
                         ["auto", "csiro", "nanshan", "ctpa", "fast"])
        names = {e["name"] for e in cat["entries"]}
        self.assertIn("J0437-4715", names)
        self.assertIn("J0835-4510", names)
        by_name = {e["name"]: e for e in cat["entries"]}
        for name in ("J2145-0750", "J2124-3358", "J0534+2200"):
            self.assertIn(name, by_name)
            self.assertTrue(by_name[name]["online_sources"])
        self.assertIn("nanshan", by_name["J0534+2200"]["online_sources"])
        self.assertIn("ctpa", by_name["J1946+3417"]["online_sources"])
        self.assertFalse(by_name["J1946+3417"]["primary_has_time_axis"])
        self.assertEqual(by_name["J1946+3417"]["primary_source"], "ctpa")
        self.assertIn("CTPA", by_name["J1946+3417"]["acquisition_note"])
        self.assertIn("J1922+3745", by_name)
        self.assertEqual(by_name["J1922+3745"]["online_sources"], ["fast", "csiro"])
        self.assertEqual(by_name["J1922+3745"]["primary_source"], "fast")
        self.assertTrue(by_name["J1922+3745"]["primary_has_time_axis"])
        self.assertIn("FAST", by_name["J1922+3745"]["acquisition_note"])
        self.assertEqual(by_name["J1922+3745"]["fast_dataset_id"],
                         "d2e2ae5b66574223b8e7d70cdc4b0bc8")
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
        code, d = self._post("/api/jobs", {"mode": "generate", "pulsar": "J0437-4715",
                                           "source": "nasa", "count": 8, "offline": True})
        self.assertEqual(code, 400)
        self.assertIn("来源", d["error"])
        code, d = self._post("/api/jobs", {
            "mode": "anniversary", "pulsar": "J1946+3417", "source": "ctpa",
            "anchor_time": "2024-10-17T16:08:40Z", "count": 8, "format": "decimal",
        })
        self.assertEqual(code, 400)
        self.assertIn("CTPA", d["error"])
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

    def test_pulsar_source_is_passed_through_and_ctpa_offline_requires_cache(self):
        code, d = self._post("/api/jobs", {
            "mode": "generate", "pulsar": "J1946+3417", "source": "ctpa",
            "count": 8, "format": "decimal", "offline": True,
        })
        self.assertEqual(code, 202, d)
        rec = self._wait_job(d["job_id"])
        self.assertEqual(rec["params"]["source"], "ctpa")
        self.assertEqual(rec["status"], "error")
        self.assertIn("CTPA", rec["error"])
        # Default source remains auto for existing clients.
        code, d = self._post("/api/jobs", {
            "mode": "generate", "pulsar": "J0437-4715",
            "count": 8, "format": "decimal", "offline": True,
        })
        self.assertEqual(code, 202, d)
        rec2 = self._wait_job(d["job_id"])
        self.assertEqual(rec2["status"], "completed", rec2.get("error"))
        self.assertEqual(rec2["params"]["source"], "auto")
        self.assertEqual(rec2["result"]["source"]["source_status"], "local_repository_fallback")

    def test_end_to_end_generate_job_and_file_endpoints(self):
        # offline=True so the test exercises the auto job flow without network.
        code, d = self._post("/api/jobs", {"mode": "generate", "pulsar": "auto",
                                           "count": 16, "format": "decimal",
                                           "offline": True})
        self.assertEqual(code, 202, d)
        job_id = d["job_id"]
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

    def test_multisource_catalog_state_preview_and_validation(self):
        cat = self._multisource_catalog()
        names = [s["name"] for s in cat["sources"]]
        self.assertEqual(names, [
            "NMDB_OULU", "NMDB_APTY", "GOES18_XRSB", "PARKES_J0437_PSRFITS",
            "PARKES_J1022_PSRFITS", "ICECUBE_ODF_QT", "ICECUBE_ODF_IC59_RUN115150",
            "ICECUBE_ODF_RUN121585", "NMDB_NAIN", "GOES19_XRSB",
        ])
        self.assertEqual(cat["format"], "dice")
        self.assertEqual([o["key"] for o in cat["format_options"]],
                         ["decimal", "dice", "range"])
        self.assertEqual(cat["default_format"], "dice")
        self.assertEqual(cat["state_dir"], str(self.state.resolve()))
        oulu = next(s for s in cat["sources"] if s["name"] == "NMDB_OULU")
        self.assertTrue(oulu["available"])
        self.assertEqual(oulu["tier"], "A")
        self.assertGreater(oulu["observations"], 1000)
        self.assertFalse(oulu["state"]["state_exists"])

        # Lightweight state endpoint
        code, body, _ = self._get("/api/multisource/state?source=GOES19_XRSB")
        self.assertEqual(code, 200)
        st = json.loads(body)
        self.assertFalse(st["state_exists"])
        self.assertEqual(st["tier"], "C")
        self.assertEqual(st["source_label"], "GOES-19 XRS-B 0.1–0.8 nm")

        # Read-only preview of a real window (no state file created)
        q = urllib.parse.urlencode({
            "source": "NMDB_OULU",
            "start_time": oulu["coverage_start_utc"],
            "end_time": oulu["coverage_end_utc"],
        })
        code, body, _ = self._get("/api/multisource/preview?" + q)
        self.assertEqual(code, 200, body[:300])
        prev = json.loads(body)
        self.assertGreater(prev["new_observations"], 1000)
        self.assertEqual(prev["duplicates_skipped"], 0)
        self.assertGreater(prev["projected_new_blocks"], 0)
        self.assertTrue(prev["estimate_only"])
        self.assertEqual(prev["out_format"], "dice")
        # Preview is format-aware for the globally selectable output formats.
        q_dec = urllib.parse.urlencode({
            "source": "NMDB_OULU",
            "start_time": oulu["coverage_start_utc"],
            "end_time": oulu["coverage_end_utc"],
            "format": "decimal",
        })
        code, body, _ = self._get("/api/multisource/preview?" + q_dec)
        self.assertEqual(code, 200, body[:300])
        prev_dec = json.loads(body)
        self.assertEqual(prev_dec["out_format"], "decimal")
        self.assertIn("estimated_max_output_values_after", prev_dec)
        self.assertFalse((self.state / "NMDB_OULU.json").exists())

        # Validation failures
        code, d = self._post("/api/jobs", {"mode": "multisource", "source": "NOT_A_SOURCE",
                                           "start_time": "2026-01-01T00:00:00Z",
                                           "end_time": "2026-01-02T00:00:00Z", "count": 8})
        self.assertEqual(code, 400)
        self.assertIn("source", d["error"])
        code, d = self._post("/api/jobs", {"mode": "multisource", "source": "NMDB_OULU",
                                           "count": 8})
        self.assertEqual(code, 400)
        self.assertIn("起始时间", d["error"])
        code, d = self._post("/api/jobs", {"mode": "multisource", "source": "NMDB_OULU",
                                           "start_time": "2026-01-01T00:00:00Z",
                                           "end_time": "2026-01-02T00:00:00Z",
                                           "count": 8, "format": "binary"})
        self.assertEqual(code, 400)
        self.assertIn("format", d["error"])
        code, d = self._post("/api/jobs", {"mode": "multisource", "source": "NMDB_OULU",
                                           "start_time": "2026-01-01T00:00:00Z",
                                           "end_time": "2026-01-02T00:00:00Z",
                                           "count": 8, "format": "range"})
        self.assertEqual(code, 400)
        self.assertIn("区间", d["error"])
        # Historical phase4 snapshot must never be used as writable state dir.
        forbidden = resolve_data_root() / "phase4" / "state"
        code, d = self._post("/api/jobs", {"mode": "multisource", "source": "NMDB_OULU",
                                           "start_time": "2026-01-01T00:00:00Z",
                                           "end_time": "2026-01-02T00:00:00Z",
                                           "count": 8, "state_dir": str(forbidden)})
        self.assertEqual(code, 400)
        self.assertIn("phase4", d["error"])
        code, body, _ = self._get("/api/multisource/sources?state_dir="
                                  + urllib.parse.quote(str(forbidden)))
        self.assertEqual(code, 400)
        self.assertIn("phase4", json.loads(body)["error"])

        # UI exposes unified normal-mode source selector, pulsar submenu, and global format controls.
        code, body, _ = self._get("/")
        html = body.decode("utf-8")
        for marker in ("normalSource", "pulsarSubmenu", "二级选择", "msStartLocal",
                       "stateDir", "其他物理观测来源", "formatField", "输出格式"):
            self.assertIn(marker, html)
        self.assertNotIn('<option value="multisource">', html)

    def test_multisource_generate_restart_no_duplicate_and_insufficient_guard(self):
        cat = self._multisource_catalog()
        oulu = next(s for s in cat["sources"] if s["name"] == "NMDB_OULU")
        window = {"start_time": oulu["coverage_start_utc"],
                  "end_time": oulu["coverage_end_utc"]}

        rec1 = self._start_wait_multisource({**window, "source": "NMDB_OULU", "count": 32})
        self.assertEqual(rec1["status"], "completed", rec1.get("error"))
        res1 = rec1["result"]
        self.assertEqual(res1["mode"], "multisource")
        ms1 = res1["multisource"]
        self.assertEqual(ms1["digits_generated"], 32)
        self.assertEqual(len(res1["text_preview"].strip()), 32)
        self.assertEqual(ms1["text_length"], len(res1["text_preview"]))
        self.assertGreater(ms1["raw_values_ingested_this_call"], 1000)
        self.assertGreater(ms1["blocks_hashed_this_call"], 0)
        self.assertFalse(ms1["state_existed_before"])
        self.assertTrue(ms1["state_committed"])
        job_dir = Path(res1["job_dir"])
        self.assertTrue((job_dir / "result.txt").is_file())
        self.assertTrue((job_dir / "report.json").is_file())
        self.assertTrue((job_dir / "provenance.json").is_file())
        self.assertEqual((job_dir / "result.txt").read_text(encoding="utf-8"), res1["text_preview"])
        self.assertEqual(len((job_dir / "result.txt").read_text(encoding="utf-8").strip()), 32)
        prov = json.loads((job_dir / "provenance.json").read_text(encoding="utf-8"))
        self.assertEqual(prov["schema"], "lightyear-moment.multisource-provenance/v1")
        self.assertEqual(prov["job"]["source"], "NMDB_OULU")
        self.assertFalse(prov["raw_observation_content_present"])
        self.assertFalse(prov["honesty"]["physical_entropy_proven"])
        report = json.loads((job_dir / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["result"]["input_batch"]["new_observations"],
                         ms1["raw_values_ingested_this_call"])
        # result.txt SHA-256 matches file endpoint and provenance
        code, body, _ = self._get(f"/api/jobs/{rec1['job_id']}/file?name=result.txt")
        self.assertEqual(code, 200)
        self.assertEqual(len(body.decode("utf-8").strip()), 32)
        first_counter_end = ms1["counter_end_exclusive"]

        # Second run on the same window: old timestamps must not be re-ingested.
        rec2 = self._start_wait_multisource({**window, "source": "NMDB_OULU", "count": 1})
        self.assertEqual(rec2["status"], "completed", rec2.get("error"))
        ms2 = rec2["result"]["multisource"]
        self.assertTrue(ms2["state_existed_before"])
        self.assertEqual(ms2["raw_values_ingested_this_call"], 0)
        self.assertEqual(ms2["duplicates_skipped_in_window"], ms1["raw_values_ingested_this_call"])
        self.assertEqual(ms2["blocks_hashed_this_call"], 0)
        self.assertEqual(ms2["counter_start"], first_counter_end)
        self.assertEqual(ms2["counter_end_exclusive"], first_counter_end)
        self.assertEqual(ms2["total_processed_identities_after"],
                         ms1["total_processed_identities_after"])
        # Output digit comes from the already-committed unconsumed whitened bytes,
        # never from re-hashing old observations.
        self.assertEqual(ms2["digits_generated"], 1)

        state_file = self.state / "NMDB_OULU.json"
        before_sha = hashlib.sha256(state_file.read_bytes()).hexdigest()
        # Request more digits than real unprocessed input can support: reject, no commit.
        rec3 = self._start_wait_multisource({**window, "source": "NMDB_OULU",
                                             "count": 1_000_000})
        self.assertEqual(rec3["status"], "error")
        self.assertIn("insufficient", rec3["error"].lower())
        details = rec3["error_details"]
        self.assertIsNotNone(details)
        self.assertFalse(details["state_committed"])
        self.assertEqual(details["new_observations"], 0)
        self.assertEqual(details["blocks_hashed_this_call"], 0)
        self.assertTrue(details["no_repeat_input"])
        self.assertTrue(details["no_gap_fill"])
        self.assertLess(details["digits_available_from_unprocessed_whitened_bytes"], 1_000_000)
        after_sha = hashlib.sha256(state_file.read_bytes()).hexdigest()
        self.assertEqual(before_sha, after_sha)

        # Preview now reports zero new observations and all duplicates skipped.
        q = urllib.parse.urlencode({"source": "NMDB_OULU", **window})
        code, body, _ = self._get("/api/multisource/preview?" + q)
        self.assertEqual(code, 200)
        prev = json.loads(body)
        self.assertEqual(prev["new_observations"], 0)
        self.assertEqual(prev["duplicates_skipped"], ms1["raw_values_ingested_this_call"])

    def test_multisource_decimal_and_range_formats_end_to_end(self):
        cat = self._multisource_catalog()
        oulu = next(s for s in cat["sources"] if s["name"] == "NMDB_OULU")
        window = {"start_time": oulu["coverage_start_utc"],
                  "end_time": oulu["coverage_end_utc"], "source": "NMDB_OULU"}
        rec_dec = self._start_wait_multisource({**window, "count": 24, "format": "decimal"})
        self.assertEqual(rec_dec["status"], "completed", rec_dec.get("error"))
        res_dec = rec_dec["result"]
        self.assertEqual(res_dec["multisource"]["out_format"], "decimal")
        self.assertEqual(res_dec["multisource"]["digits_generated"], 24)
        self.assertEqual(len(res_dec["text_preview"].strip()), 24)
        self.assertTrue(res_dec["text_preview"].strip().isdigit())

        rec_rng = self._start_wait_multisource({
            **window, "count": 12, "format": "range", "range_min": 10, "range_max": 25,
        })
        self.assertEqual(rec_rng["status"], "completed", rec_rng.get("error"))
        res_rng = rec_rng["result"]
        ms = res_rng["multisource"]
        self.assertEqual(ms["out_format"], "range")
        self.assertEqual(ms["range_min"], 10)
        self.assertEqual(ms["range_max"], 25)
        values = [int(v) for v in res_rng["text_preview"].strip().split()]
        self.assertEqual(len(values), 12)
        self.assertTrue(all(10 <= v <= 25 for v in values))
        job_dir = Path(res_rng["job_dir"])
        prov = json.loads((job_dir / "provenance.json").read_text(encoding="utf-8"))
        self.assertEqual(prov["job"]["format"], "range")
        self.assertEqual(prov["job"]["range_min"], 10)
        self.assertEqual(prov["job"]["range_max"], 25)
        report = json.loads((job_dir / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["result"]["out_format"], "range")

    def test_multisource_goes19_insufficient_does_not_commit_state(self):
        cat = self._multisource_catalog()
        goes19 = next(s for s in cat["sources"] if s["name"] == "GOES19_XRSB")
        rec = self._start_wait_multisource({
            "source": "GOES19_XRSB", "start_time": goes19["coverage_start_utc"],
            "end_time": goes19["coverage_end_utc"], "count": 1_000_000,
        })
        self.assertEqual(rec["status"], "error")
        self.assertIn("insufficient", rec["error"].lower())
        details = rec["error_details"]
        self.assertFalse(details["state_committed"])
        self.assertGreater(details["new_observations"], 0)
        # GOES-19 is a limited source: its valid count is lower than the raw 10076 XRS-B rows
        # because electron-contaminated/zero rows are excluded.
        self.assertLess(details["new_observations"], 10000)
        self.assertFalse((self.state / "GOES19_XRSB.json").exists())
        self.assertEqual(Path(rec["params"]["state_dir"]), self.state.resolve())

    def test_multisource_parkes_static_subintegrations_end_to_end(self):
        cat = self._multisource_catalog()
        p = next(s for s in cat["sources"] if s["name"] == "PARKES_J0437_PSRFITS")
        self.assertTrue(p["available"])
        self.assertEqual(p["observations"], 4)
        rec = self._start_wait_multisource({
            "source": "PARKES_J0437_PSRFITS",
            "start_time": p["coverage_start_utc"],
            "end_time": p["coverage_end_utc"],
            "count": 16,
        })
        self.assertEqual(rec["status"], "completed", rec.get("error"))
        ms = rec["result"]["multisource"]
        self.assertEqual(ms["digits_generated"], 16)
        self.assertEqual(ms["raw_values_ingested_this_call"], 4)
        self.assertEqual(ms["segments_started_this_call"], 4)
        self.assertTrue(ms["state_committed"])
        self.assertTrue((self.state / "PARKES_J0437_PSRFITS.json").is_file())
        # Repeated static source window produces no new observations (reuses pending whitened bytes only).
        rec2 = self._start_wait_multisource({
            "source": "PARKES_J0437_PSRFITS",
            "start_time": p["coverage_start_utc"],
            "end_time": p["coverage_end_utc"],
            "count": 1,
        })
        self.assertEqual(rec2["status"], "completed", rec2.get("error"))
        ms2 = rec2["result"]["multisource"]
        self.assertEqual(ms2["raw_values_ingested_this_call"], 0)
        self.assertEqual(ms2["blocks_hashed_this_call"], 0)


if __name__ == "__main__":
    unittest.main()