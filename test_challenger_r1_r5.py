"""
test_challenger_r1_r5.py
Empirical Challenger regression suite for LensYou (yt-analyzer) R1–R5.
Disjoint from test_hardening_r1_r5.py; targets reproducible boundary, grounding,
concurrency, cache-poisoning, and privacy/isolation bugs discovered during Gate 2 audit.
"""

import json
import os
import shutil
import tempfile
import threading
import unittest
import uuid
from unittest.mock import patch

from app import app
from services.analysis_service import _ensure_complete_schema
from services.auth_service import update_user_quota
from services.job_service import create_job, get_job, run_analysis_job
from services.orchestrator import AsyncJobOrchestrator, STATUS_COMPLETED, STATUS_PARTIAL
from services.storage_service import (
    CACHE,
    create_user,
    get_cached_analysis,
    get_user,
    init_db,
    save_cached_analysis,
)
from services.verification_service import ground_copilot_response
from services.workers import WorkerResult


_ORIG_DB_PATH = None
_TMP_DIR = None
_TMP_DB = None


def setUpModule():
    global _ORIG_DB_PATH, _TMP_DIR, _TMP_DB
    _ORIG_DB_PATH = os.environ.get("DATABASE_PATH")
    _TMP_DIR = tempfile.mkdtemp(prefix="lensyou_challenger_")
    _TMP_DB = os.path.join(_TMP_DIR, "challenger.db")
    os.environ["DATABASE_PATH"] = _TMP_DB
    CACHE.clear()
    init_db()


def tearDownModule():
    global _ORIG_DB_PATH, _TMP_DIR
    CACHE.clear()
    if _ORIG_DB_PATH is None:
        os.environ.pop("DATABASE_PATH", None)
    else:
        os.environ["DATABASE_PATH"] = _ORIG_DB_PATH
    if _TMP_DIR and os.path.exists(_TMP_DIR):
        shutil.rmtree(_TMP_DIR, ignore_errors=True)


def _mock_meta(vid, dur_s=120, dur_str="02:00", title="Challenger Lecture"):
    return WorkerResult(
        "metadata",
        True,
        {
            "video_id": vid,
            "video_url": f"https://www.youtube.com/watch?v={vid}",
            "title": title,
            "author": "Dr. Alice",
            "thumbnail_url": "http://x/t.jpg",
            "duration_seconds": dur_s,
            "duration": dur_str,
        },
    )


def _mock_transcript(vid, dur_s=120, dur_str="02:00"):
    segs = [
        {
            "id": f"seg_{vid}_0",
            "segment_id": f"seg_{vid}_0",
            "text": "The speaker explained how gradient descent updates neural network weights.",
            "start": 0.0,
            "duration": 20.0,
            "end": 20.0,
            "timestamp": "00:00",
        },
        {
            "id": f"seg_{vid}_1",
            "segment_id": f"seg_{vid}_1",
            "text": "Our deployment strategy uses gradual canary rollouts for safety.",
            "start": 20.0,
            "duration": 25.0,
            "end": 45.0,
            "timestamp": "00:20",
        },
    ]
    return WorkerResult(
        "transcript",
        True,
        {
            "segments": segs,
            "duration_seconds": dur_s,
            "formatted_duration": dur_str,
            "is_synthesized": False,
            "ui_sample": segs,
        },
    )


def _dev_login(email, name="User"):
    c = app.test_client()
    res = c.get(f"/auth/dev-login?email={email}&name={name}", follow_redirects=False)
    assert res.status_code in (200, 302)
    return c


class TestChallengerR1Pipeline(unittest.TestCase):
    def setUp(self):
        CACHE.clear()

    def test_r1_01_summary_failed_partial_result_must_not_poison_full_cache(self):
        vid = f"ch1_{uuid.uuid4().hex[:8]}"
        uid = create_user("google", f"sub_{uuid.uuid4().hex[:8]}", f"{vid}@example.com", "U1", "")
        jid = create_job(video_id=vid, user_id=uid)

        class _BadResp:
            text = "{malformed json"

        with patch("services.orchestrator.run_metadata_worker", return_value=_mock_meta(vid)), \
             patch("services.orchestrator.run_transcript_worker", return_value=_mock_transcript(vid)), \
             patch("services.analysis_service.call_gemini_with_fallback", return_value=_BadResp()), \
             patch("services.orchestrator.run_export_worker", return_value=WorkerResult("export_pdf", True, {})):
            run_analysis_job(jid, vid, user_id=uid, key_pool=[(0, "k")])

        job = get_job(jid)
        self.assertEqual(job["status"], STATUS_PARTIAL)
        self.assertEqual(job["module_status"]["summary"], "FAILED")

        # Subsequent analyze requests must not hit a summary-FAILED cached record
        cached = get_cached_analysis(vid)
        if cached is not None:
            self.assertNotEqual((cached.get("_module_status") or {}).get("summary"), "FAILED")

    def test_r1_02_update_stage_must_not_revert_terminal_completed_job(self):
        orch = AsyncJobOrchestrator()
        vid = f"ch2_{uuid.uuid4().hex[:8]}"
        jid = orch.create_job(video_id=vid)
        orch.complete_job(jid, {"_meta": {"video_id": vid, "title": "Done"}})
        self.assertEqual(orch.get_job(jid)["status"], STATUS_COMPLETED)

        # Late/concurrent stage update must not revert COMPLETED back to validating
        orch.update_stage(jid, 9, "Preparing dashboard", progress=95)
        self.assertEqual(orch.get_job(jid)["status"], STATUS_COMPLETED)


class TestChallengerR2EvidenceGrounding(unittest.TestCase):
    def setUp(self):
        CACHE.clear()
        self.segments = [
            {
                "id": "s0",
                "segment_id": "s0",
                "text": "The speaker explained how gradient descent updates neural network weights.",
                "start": 0.0,
                "duration": 20.0,
                "end": 20.0,
                "timestamp": "00:00",
            },
            {
                "id": "s1",
                "segment_id": "s1",
                "text": "Our deployment strategy uses gradual canary rollouts for safety.",
                "start": 20.0,
                "duration": 25.0,
                "end": 45.0,
                "timestamp": "00:20",
            },
        ]

    def test_r2_01_copilot_flags_contradictory_claim_despite_single_generic_word_overlap(self):
        ans = "The speaker proved aliens built the moon out of cheese [00:10]."
        _, citations, _ = ground_copilot_response(ans, self.segments, max_duration=45.0)
        self.assertFalse(citations[0]["valid"])
        self.assertEqual(citations[0]["grounding_status"], "MISMATCHED_EVIDENCE")

    def test_r2_02_copilot_flags_single_keyword_mismatched_citation(self):
        ans = "Aliens [00:10]."
        _, citations, _ = ground_copilot_response(ans, self.segments, max_duration=45.0)
        self.assertFalse(citations[0]["valid"])
        self.assertEqual(citations[0]["grounding_status"], "MISMATCHED_EVIDENCE")

    def test_r2_03_post_chat_infers_duration_from_snippets_and_rejects_99_99(self):
        client = _dev_login(f"r2chat_{uuid.uuid4().hex[:6]}@example.com")

        class _FakeLLM:
            text = "Our deployment strategy uses gradual canary rollouts for safety [99:99]."

        with patch("app.call_gemini_with_fallback", return_value=_FakeLLM()):
            res = client.post("/api/chat", json={"question": "What strategy?", "snippets": self.segments})
        self.assertEqual(res.status_code, 200)
        cit = res.get_json()["citations"][0]
        self.assertFalse(cit["valid"])
        self.assertEqual(cit["grounding_status"], "INVALID_TIMESTAMP")


class TestChallengerR5PrivacyCreditsAndIsolation(unittest.TestCase):
    def setUp(self):
        CACHE.clear()

    def test_r5_01_unowned_seed_video_must_not_be_hijacked_private_by_user_analysis(self):
        seed_vid = f"seed_{uuid.uuid4().hex[:6]}"
        payload = _ensure_complete_schema({}, "05:00", "Public Seed Lecture", "Prof")
        payload["_meta"] = {"video_id": seed_vid, "title": "Public Seed Lecture", "duration": "05:00"}
        save_cached_analysis(seed_vid, "Public Seed Lecture", "Prof", "05:00", payload, user_id=None, session_key=None)

        client_a = _dev_login(f"al_{uuid.uuid4().hex[:6]}@example.com", "Alice")
        uid_a = client_a.get("/api/me").get_json()["user"]["id"]
        save_cached_analysis(seed_vid, "Public Seed Lecture", "Prof", "05:00", payload, user_id=uid_a)

        client_b = _dev_login(f"bo_{uuid.uuid4().hex[:6]}@example.com", "Bob")
        self.assertEqual(client_b.get(f"/api/dossier/{seed_vid}").status_code, 200)

    def test_r5_02_account_data_deletion_purges_in_memory_job_results(self):
        client = _dev_login(f"del_{uuid.uuid4().hex[:6]}@example.com", "DelUser")
        uid = client.get("/api/me").get_json()["user"]["id"]
        vid = f"delj_{uuid.uuid4().hex[:6]}"
        jid = create_job(video_id=vid, user_id=uid)
        raw = _ensure_complete_schema({"video_overview": {"summary": "The speaker explained gradient descent."}}, "02:00", "T", "Dr. Alice")

        with patch("services.orchestrator.run_metadata_worker", return_value=_mock_meta(vid)), \
             patch("services.orchestrator.run_transcript_worker", return_value=_mock_transcript(vid)), \
             patch("services.orchestrator.run_videolens_analysis", return_value=raw), \
             patch("services.orchestrator.run_export_worker", return_value=WorkerResult("export_pdf", True, {})):
            run_analysis_job(jid, vid, user_id=uid)

        self.assertEqual(client.delete("/api/account/data", json={"delete_account": False}).status_code, 200)
        self.assertEqual(client.get(f"/api/job/{jid}").status_code, 404)

    def test_r5_03_concurrent_analysis_pipelines_cannot_overspend_last_credit(self):
        client = _dev_login(f"crace_{uuid.uuid4().hex[:6]}@example.com", "RaceUser")
        uid = client.get("/api/me").get_json()["user"]["id"]
        update_user_quota(uid, increment=4)  # 1 credit remaining out of 5

        vids = []
        for i in range(4):
            v = f"rc{i}_{uuid.uuid4().hex[:7]}"
            save_cached_analysis(
                v,
                f"Video {i}",
                "Author",
                "05:00",
                {"_meta": {"video_id": v, "title": f"Video {i}", "duration": "05:00", "duration_seconds": 300}, "video_overview": {"summary": "S"}},
            )
            vids.append(v)

        jids = [create_job(video_id=v, user_id=uid) for v in vids]
        barrier = threading.Barrier(4)

        def _worker(jid, vid):
            barrier.wait()
            run_analysis_job(jid, vid, user_id=uid)

        threads = [threading.Thread(target=_worker, args=(jids[i], vids[i])) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        completed_count = sum(1 for j in jids if get_job(j)["status"] == STATUS_COMPLETED)
        self.assertEqual(completed_count, 1)
        self.assertEqual(get_user(uid)["quota_used"], 5)


if __name__ == "__main__":
    unittest.main()
