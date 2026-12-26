"""Tests for online latest-snapshot mode in the local Web studio."""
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
from unittest import mock

from lightyear_moment.multisource import online as online_mod
from lightyear_moment.multisource.sources import clear_observation_cache
from lightyear_moment_studio.app import create_server


def _nmdb_text(rows: list[tuple[str, float]]) -> bytes:
    lines = ["# experimental realtime service"]
    lines.extend(f"{ts};OULU;{val:.3f}" for ts, val in rows)
    lines.append(f"{rows[-1][0]};APTY;166.294")
    return ("\n".join(lines) + "\n").encode("utf-8")


def _goes_json() -> bytes:
    rows = [
        {"time_tag": f"2026-12-24T13:{i:02d}:00Z", "satellite": 18,
         "flux": 2.5e-7 + i * 1e-8, "observed_flux": 2.6e-7,
         "electron_correction": 1e-9, "electron_contaminaton": False,
         "energy": "0.1-0.8nm"}
        for i in range(12)
    ]
    return json.dumps(rows).encode("utf-8")


class TestStudioOnline(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name)
        self.out = self.root / "out"
        self.cache = self.root / "cache"
        self.state = self.root / "state"
        self.online_cache = self.root / "online_cache"
        self.srv = create_server("127.0.0.1", 0, default_output_dir=str(self.out),
                                 default_cache_dir=str(self.cache),
                                 default_state_dir=str(self.state))
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()
        host, port = self.srv.server_address[:2]
        self.base = f"http://{host}:{port}"
        clear_observation_cache()

    def tearDown(self):
        clear_observation_cache()
        self.srv.shutdown()
        self.srv.server_close()
        self.thread.join(timeout=5)
        self.td.cleanup()

    def _get(self, path):
        try:
            with urllib.request.urlopen(self.base + path, timeout=15) as r:
                return r.status, r.read(), r.headers
        except urllib.error.HTTPError as e:
            return e.code, e.read(), e.headers

    def _get_json(self, path):
        code, body, _ = self._get(path)
        return code, json.loads(body)

    def _post(self, path, payload):
        req = urllib.request.Request(self.base + path, data=json.dumps(payload).encode("utf-8"),
                                     method="POST", headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    def _wait_job(self, job_id, timeout=60):
        deadline = time.time() + timeout
        rec = None
        while time.time() < deadline:
            code, body, _ = self._get(f"/api/jobs/{job_id}")
            self.assertEqual(code, 200)
            rec = json.loads(body)
            if rec["status"] in ("completed", "error"):
                return rec
            time.sleep(0.1)
        self.fail(f"job did not finish: {rec}")

    def test_catalog_online_metadata_and_archive_rejection(self):
        code, cat = self._get_json("/api/multisource/sources")
        self.assertEqual(code, 200)
        self.assertTrue(cat["online_cache_dir"])
        by_name = {s["name"]: s for s in cat["sources"]}
        for name in ("NMDB_OULU", "NMDB_APTY", "NMDB_NAIN", "GOES18_XRSB", "GOES19_XRSB"):
            self.assertTrue(by_name[name]["online_supported"])
            self.assertEqual(by_name[name]["data_role"], "near_real_time")
        for name in ("PARKES_J0437_PSRFITS", "PARKES_J1022_PSRFITS",
                     "ICECUBE_ODF_QT", "ICECUBE_ODF_IC59_RUN115150",
                     "ICECUBE_ODF_RUN121585"):
            self.assertFalse(by_name[name]["online_supported"])
            self.assertEqual(by_name[name]["data_role"], "archive")

        code, d = self._post("/api/jobs", {
            "mode": "multisource", "source": "PARKES_J0437_PSRFITS",
            "start_time": "2024-10-01T00:00:00Z", "end_time": "2024-10-30T00:00:00Z",
            "count": 8, "format": "decimal", "online": True,
        })
        self.assertEqual(code, 400)
        self.assertIn("归档来源", d["error"])

        code, d = self._get_json("/api/multisource/online/latest?source=ICECUBE_ODF_QT")
        self.assertEqual(code, 400)
        self.assertIn("归档来源", d["error"])

        code, body, _ = self._get("/")
        html = body.decode("utf-8")
        self.assertEqual(code, 200)
        for marker in ("onlineFetch", "refreshOnlineBtn", "archiveNote", "在线最新快照"):
            self.assertIn(marker, html)

    def test_online_latest_endpoint_and_preview(self):
        rows = [(f"2026-12-24 13:{i:02d}:00", 100.0 + i * 0.25) for i in range(20)]
        raw = _nmdb_text(rows)
        with mock.patch.object(online_mod, "_http_get",
                               return_value=(200, {"content-type": "text/plain"}, raw)):
            q = urllib.parse.urlencode({"source": "NMDB_OULU", "online_cache_dir": str(self.online_cache)})
            code, snap = self._get_json("/api/multisource/online/latest?" + q)
            self.assertEqual(code, 200, snap)
            self.assertEqual(snap["source"], "NMDB_OULU")
            self.assertEqual(snap["raw_sha256"], hashlib.sha256(raw).hexdigest())
            self.assertEqual(snap["coverage_start_utc"], "2026-12-24T13:00:00Z")
            self.assertEqual(snap["coverage_end_utc"], "2026-12-24T13:19:00Z")
            self.assertEqual(snap["quality"]["valid_rows"], 20)
            self.assertTrue(Path(snap["data_path"]).is_file())

            p = urllib.parse.urlencode({
                "source": "NMDB_OULU", "start_time": "2026-12-24T13:00:00Z",
                "end_time": "2026-12-24T13:19:00Z", "format": "decimal",
                "online": "1", "online_cache_dir": str(self.online_cache),
                "state_dir": str(self.state),
            })
            code, prev = self._get_json("/api/multisource/preview?" + p)
        self.assertEqual(code, 200, prev)
        self.assertEqual(prev["data_mode"], "online_latest_snapshot")
        self.assertEqual(prev["new_observations"], 20)
        self.assertEqual(prev["online_fetch"]["raw_sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(prev["online_fetch"]["source_url"], "https://www.nmdb.eu/rt/realtime.txt")
        # Preview is read-only for state.
        self.assertFalse((self.state / "NMDB_OULU.json").exists())

        # Archive source with online=1 is rejected on preview.
        p2 = urllib.parse.urlencode({
            "source": "PARKES_J0437_PSRFITS", "start_time": "2024-10-01T00:00:00Z",
            "end_time": "2024-10-30T00:00:00Z", "online": "1",
        })
        code, d = self._get_json("/api/multisource/preview?" + p2)
        self.assertEqual(code, 400)
        self.assertIn("归档来源", d["error"])

    def test_online_nmdb_job_end_to_end_and_no_duplicate_second_run(self):
        rows = [(f"2026-12-24 13:{i:02d}:00", 100.0 + i * 0.5) for i in range(24)]
        raw = _nmdb_text(rows)
        payload = {
            "mode": "multisource", "source": "NMDB_OULU",
            "start_time": "2026-12-24T13:00:00Z", "end_time": "2026-12-24T13:23:00Z",
            "count": 8, "format": "decimal", "online": True,
            "online_cache_dir": str(self.online_cache),
            "output_dir": str(self.out), "state_dir": str(self.state),
        }
        with mock.patch.object(online_mod, "_http_get",
                               return_value=(200, {"content-type": "text/plain"}, raw)):
            code, d = self._post("/api/jobs", payload)
            self.assertEqual(code, 202, d)
            rec = self._wait_job(d["job_id"])
            self.assertEqual(rec["status"], "completed", rec.get("error"))
            res = rec["result"]
            self.assertEqual(res["source"]["data_mode"], "online_latest_snapshot")
            self.assertEqual(res["source"]["source_status"], "real_online_near_realtime_stateful")
            of = res["multisource"]["online_fetch"]
            self.assertEqual(of["raw_sha256"], hashlib.sha256(raw).hexdigest())
            self.assertEqual(Path(of["raw_path"]).read_bytes(), raw)
            self.assertEqual(len(res["text_preview"].strip()), 8)
            job_dir = Path(res["job_dir"])
            prov = json.loads((job_dir / "provenance.json").read_text(encoding="utf-8"))
            self.assertTrue(prov["job"]["online"])
            self.assertEqual(prov["job"]["data_mode"], "online_latest_snapshot")
            self.assertEqual(prov["source_meta"]["online_fetch"]["raw_sha256"],
                             hashlib.sha256(raw).hexdigest())
            report = json.loads((job_dir / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["result"]["data_mode"], "online_latest_snapshot")

            # Same upstream data second run: no new observations are ingested; any extra output
            # can only come from still-unconsumed whitened bytes derived from the first real batch.
            code, d2 = self._post("/api/jobs", payload)
            self.assertEqual(code, 202, d2)
            rec2 = self._wait_job(d2["job_id"])
            self.assertEqual(rec2["status"], "completed", rec2.get("error"))
            res2 = rec2["result"]
            self.assertEqual(res2["multisource"]["raw_values_ingested_this_call"], 0)
            self.assertEqual(res2["multisource"]["duplicates_skipped_in_window"], 24)
            self.assertEqual(res2["multisource"]["blocks_hashed_this_call"], 0)
            self.assertEqual(res2["multisource"]["counter_start"], res["multisource"]["counter_end_exclusive"])

            # A large request cannot be satisfied once pending whitened bytes are used; state unchanged.
            state_file = self.state / "NMDB_OULU.json"
            before = state_file.read_bytes()
            code, d3 = self._post("/api/jobs", dict(payload, count=5000))
            self.assertEqual(code, 202, d3)
            rec3 = self._wait_job(d3["job_id"])
            self.assertEqual(rec3["status"], "error")
            self.assertIn("insufficient", rec3["error"].lower())
            self.assertEqual(state_file.read_bytes(), before)

    def test_online_goes_job_and_network_failure_no_commit(self):
        raw = _goes_json()
        payload = {
            "mode": "multisource", "source": "GOES18_XRSB",
            "start_time": "2026-12-24T13:00:00Z", "end_time": "2026-12-24T13:11:00Z",
            "count": 8, "format": "decimal", "online": True,
            "online_cache_dir": str(self.online_cache),
            "output_dir": str(self.out), "state_dir": str(self.state),
        }
        with mock.patch.object(online_mod, "_http_get",
                               return_value=(200, {"content-type": "application/json"}, raw)):
            code, d = self._post("/api/jobs", payload)
            self.assertEqual(code, 202, d)
            rec = self._wait_job(d["job_id"])
        self.assertEqual(rec["status"], "completed", rec.get("error"))
        res = rec["result"]
        self.assertEqual(res["source"]["data_mode"], "online_latest_snapshot")
        self.assertEqual(res["multisource"]["online_fetch"]["source_url"],
                         "https://services.swpc.noaa.gov/json/goes/primary/xrays-1-day.json")
        self.assertEqual(res["multisource"]["online_fetch"]["quality"]["valid_rows"], 12)

        # Network failure: job reports error, no local fallback, no state file created.
        fail_state = self.root / "state_fail"
        fail_payload = dict(payload, state_dir=str(fail_state),
                            online_cache_dir=str(self.root / "online_cache_fail"))
        with mock.patch.object(online_mod, "_http_get", side_effect=OSError("offline")), \
             mock.patch.object(online_mod, "_sleep", return_value=None):
            code, d = self._post("/api/jobs", fail_payload)
            self.assertEqual(code, 202, d)
            rec_fail = self._wait_job(d["job_id"])
        self.assertEqual(rec_fail["status"], "error")
        self.assertIn("online fetch failed", rec_fail["error"])
        self.assertFalse((fail_state / "GOES18_XRSB.json").exists())


if __name__ == "__main__":
    unittest.main()