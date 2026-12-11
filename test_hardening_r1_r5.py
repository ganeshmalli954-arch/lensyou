"""
test_hardening_r1_r5.py
Black-box acceptance test suite validating LensYou Production Hardening (R1–R5):
- R1: Analysis pipeline status, partial-result preservation, cache poisoning guard & progressive UI
- R2: Evidence verification engine (claims, summary sentences, contradictions, Copilot citations)
- R3: Honest empty states without fabricated scores, confidence percentages, or placeholders
- R4: Product simplification (Understand / Research / Learn primary UX; advanced tools collapsed)
- R5: Usage-based credits, atomic concurrency, account/guest isolation, token sharing & deletion
"""

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unittest
import uuid
from unittest.mock import patch

from app import app
from services.analysis_service import _ensure_complete_schema
from services.auth_service import (
    LEGACY_UNLIMITED_CREDIT_CAP,
    PLAN_CONFIG,
    check_quota,
    consume_credits_atomic,
)
from services.job_service import create_job, get_job, orchestrator, run_analysis_job, submit_or_attach
from services.orchestrator import STATUS_COMPLETED, STATUS_FAILED, STATUS_PARTIAL, STATUS_VALIDATING
from services.retention_service import get_weekly_trending_podcasts
from services.storage_service import (
    CACHE,
    create_user,
    get_cached_analysis,
    get_credit_ledger,
    get_db,
    get_user,
    init_db,
    record_search_event,
    save_cached_analysis,
    update_user_plan,
    update_user_quota,
)
from services.usage_service import calculate_credit_cost
from services.verification_service import (
    classify_contradictions,
    ground_copilot_response,
    verify_grounded_claims,
    verify_summary_evidence,
)
from services.workers import WorkerResult
from services.workers.chapter_worker import run_chapter_worker
from services.workers.summary_worker import run_summary_worker
from pdf_generator import generate_detailed_pdf


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_ORIG_DB_PATH = None
_TEST_TMP_DIR = None
_TEST_DB_PATH = None


def setUpModule():
    global _ORIG_DB_PATH, _TEST_TMP_DIR, _TEST_DB_PATH
    _ORIG_DB_PATH = os.environ.get("DATABASE_PATH")
    _TEST_TMP_DIR = tempfile.mkdtemp(prefix="lensyou_r1_r5_")
    _TEST_DB_PATH = os.path.join(_TEST_TMP_DIR, "hardening_test.db")
    os.environ["DATABASE_PATH"] = _TEST_DB_PATH
    CACHE.clear()
    init_db()


def tearDownModule():
    global _ORIG_DB_PATH, _TEST_TMP_DIR
    CACHE.clear()
    if _ORIG_DB_PATH is None:
        os.environ.pop("DATABASE_PATH", None)
    else:
        os.environ["DATABASE_PATH"] = _ORIG_DB_PATH
    if _TEST_TMP_DIR and os.path.exists(_TEST_TMP_DIR):
        shutil.rmtree(_TEST_TMP_DIR, ignore_errors=True)


def _mock_metadata(video_id, duration_seconds=600, duration_str="10:00", title=None):
    return WorkerResult(
        module="metadata",
        success=True,
        data={
            "video_id": video_id,
            "video_url": f"https://www.youtube.com/watch?v={video_id}",
            "title": title or f"Systems Architecture Lecture ({video_id})",
            "author": "Dr. Elena Vance",
            "thumbnail_url": f"https://img.youtube.com/vi/{video_id}/hqdefault.jpg",
            "duration_seconds": duration_seconds,
            "duration": duration_str,
        },
    )


def _mock_transcript(video_id, duration_seconds=600, duration_str="10:00", is_synthesized=False):
    segs = [
        {
            "id": f"seg_{video_id}_0",
            "segment_id": f"seg_{video_id}_0",
            "text": "Distributed systems isolate faults across independent service boundaries.",
            "start": 0.0,
            "duration": 30.0,
            "end": 30.0,
            "timestamp": "00:00",
        },
        {
            "id": f"seg_{video_id}_1",
            "segment_id": f"seg_{video_id}_1",
            "text": "Circuit breakers prevent cascading failures when downstream latency spikes.",
            "start": 30.0,
            "duration": 45.0,
            "end": 75.0,
            "timestamp": "00:30",
        },
    ]
    return WorkerResult(
        module="transcript",
        success=True,
        data={
            "segments": segs,
            "duration_seconds": duration_seconds,
            "formatted_duration": duration_str,
            "is_synthesized": is_synthesized,
            "ui_sample": segs,
        },
    )


def _mock_raw_analysis(duration_str="10:00", title="Systems Architecture", author="Dr. Elena Vance"):
    res = _ensure_complete_schema({}, duration_str, title, author)
    res["video_overview"].update(
        {
            "content_type": "Lecture",
            "category": "Computer Science",
            "overall_tone": "Analytical",
            "sentiment_label": "Neutral",
            "summary": (
                "Distributed systems isolate faults across independent service boundaries. "
                "Circuit breakers prevent cascading failures when downstream latency spikes."
            ),
        }
    )
    res["chapters"] = [
        {
            "number": "01",
            "title": "Fault Isolation",
            "start_time": "00:00",
            "end_time": "05:00",
            "start_seconds": 0,
            "end_seconds": 300,
            "summary": "Boundaries and circuit breakers.",
        }
    ]
    res["timeline"] = [{"time": "00:00", "seconds": 0, "title": "Fault Isolation", "type": "chapter"}]
    res["claims"] = [
        {"claim": "Distributed systems isolate faults across independent service boundaries", "seconds": 5}
    ]
    res["contradictions"] = [
        {
            "topic": "Resilience Strategy",
            "nuance": "trade-off under high load",
            "statement_a": {"text": "Distributed systems isolate faults across independent boundaries", "seconds": 5},
            "statement_b": {"text": "Circuit breakers prevent cascading failures during latency spikes", "seconds": 35},
        }
    ]
    res["learning"] = {
        "quiz": [
            {
                "question": "What prevents cascading failures when latency spikes?",
                "options": ["Circuit breakers", "Global locks", "Manual restarts", "DNS caching"],
                "correct_index": 0,
                "bloom_level": "Understand",
                "explanation": "Circuit breakers stop failure cascades.",
            }
        ],
        "flashcards": [
            {"front": "Circuit Breaker", "back": "Stops cascading failures during latency spikes", "concept": "Resilience"}
        ],
    }
    res["entities"] = [{"name": "Circuit Breaker", "type": "concept"}]
    res["knowledge_graph"] = {"nodes": [{"id": "n1", "label": "Circuit Breaker"}], "edges": []}
    return res


def _dev_login_client(email, name="Test User"):
    client = app.test_client()
    res = client.get(f"/auth/dev-login?email={email}&name={name}", follow_redirects=False)
    assert res.status_code in (200, 302)
    return client


# =============================================================================
# R1: Analysis Pipeline Status & Partial-Result Preservation
# =============================================================================

class TestR1PipelineStatusAndPartialResults(unittest.TestCase):
    def setUp(self):
        CACHE.clear()

    def test_01_full_success_reports_all_11_modules_and_4_core_ready(self):
        vid = f"r1full_{uuid.uuid4().hex[:8]}"
        uid = create_user("google", f"sub_{uuid.uuid4().hex[:8]}", f"{vid}@example.com", "R1 Full", "")
        job_id = create_job(video_id=vid, user_id=uid)

        with patch("services.orchestrator.run_metadata_worker", return_value=_mock_metadata(vid)), \
             patch("services.orchestrator.run_transcript_worker", return_value=_mock_transcript(vid)), \
             patch("services.orchestrator.run_videolens_analysis", return_value=_mock_raw_analysis()), \
             patch("services.orchestrator.run_export_worker", return_value=WorkerResult("export_pdf", True, {"pdf": "ok"})):
            run_analysis_job(job_id, vid, user_id=uid)

        job = get_job(job_id)
        self.assertEqual(job["status"], STATUS_COMPLETED)
        self.assertFalse(job["is_partial"])
        self.assertEqual(job["core_ready_count"], 4)
        self.assertEqual(job["core_total_count"], 4)
        for mod in (
            "metadata", "transcript", "summary", "timeline", "chapters",
            "claims", "learning", "entities", "knowledge_graph", "verification", "export_pdf"
        ):
            self.assertEqual(job["module_status"].get(mod), "COMPLETED", f"Expected {mod} COMPLETED")
            self.assertEqual(job["result"]["_module_status"].get(mod), "COMPLETED")

    def test_02_transcript_failure_preserves_metadata_prevents_cache_poisoning_and_charges_zero(self):
        vid = f"r1trfail_{uuid.uuid4().hex[:8]}"
        uid = create_user("google", f"sub_{uuid.uuid4().hex[:8]}", f"{vid}@example.com", "R1 TrFail", "")
        job_id = create_job(video_id=vid, user_id=uid)

        with patch("services.orchestrator.run_metadata_worker", return_value=_mock_metadata(vid, title="Preserved Title")):
            run_analysis_job(job_id, vid, user_id=uid, simulate_failures={"transcript": True})

        job = get_job(job_id)
        self.assertEqual(job["status"], STATUS_PARTIAL)
        self.assertTrue(job["is_partial"])
        self.assertEqual(job["module_status"]["metadata"], "COMPLETED")
        self.assertEqual(job["module_status"]["transcript"], "FAILED")
        self.assertEqual(job["module_status"]["summary"], "FAILED")
        self.assertEqual(job["core_ready_count"], 1)
        self.assertEqual(job["result"]["_meta"]["title"], "Preserved Title")
        self.assertEqual(job["modules"]["metadata"]["title"], "Preserved Title")
        self.assertEqual(get_user(uid)["quota_used"], 0)
        self.assertIsNone(get_cached_analysis(vid))

    def test_03_malformed_llm_json_marks_summary_failed_and_preserves_partial_outputs(self):
        vid = f"r1badjson_{uuid.uuid4().hex[:8]}"
        uid = create_user("google", f"sub_{uuid.uuid4().hex[:8]}", f"{vid}@example.com", "R1 BadJson", "")
        job_id = create_job(video_id=vid, user_id=uid)

        class _BadResp:
            text = "NOT VALID JSON {{{ truncated"
            model = "gemini-test"

        with patch("services.orchestrator.run_metadata_worker", return_value=_mock_metadata(vid)), \
             patch("services.orchestrator.run_transcript_worker", return_value=_mock_transcript(vid)), \
             patch("services.analysis_service.call_gemini_with_fallback", return_value=_BadResp()), \
             patch("services.orchestrator.run_export_worker", return_value=WorkerResult("export_pdf", True, {"pdf": "ok"})):
            run_analysis_job(job_id, vid, user_id=uid, key_pool=["fake_key"])

        job = get_job(job_id)
        self.assertEqual(job["status"], STATUS_PARTIAL)
        self.assertTrue(job["is_partial"])
        self.assertEqual(job["module_status"]["metadata"], "COMPLETED")
        self.assertEqual(job["module_status"]["transcript"], "COMPLETED")
        self.assertEqual(job["module_status"]["chapters"], "COMPLETED")
        self.assertEqual(job["module_status"]["summary"], "FAILED")
        self.assertEqual(job["module_status"]["claims"], "SKIPPED")
        self.assertEqual(job["module_status"]["learning"], "SKIPPED")
        self.assertEqual(job["module_status"]["entities"], "SKIPPED")
        self.assertEqual(job["module_status"]["knowledge_graph"], "SKIPPED")
        self.assertEqual(job["module_status"]["verification"], "SKIPPED")
        self.assertEqual(job["core_ready_count"], 3)
        self.assertTrue(len(job["result"]["transcript_segments"]) >= 2)
        self.assertTrue(len(job["result"]["chapters"]) >= 2)
        self.assertTrue(job["result"]["chapters"][0].get("is_fallback"))

    def test_04_stage7_unexpected_exception_preserves_earlier_succeeded_modules(self):
        vid = f"r1s7err_{uuid.uuid4().hex[:8]}"
        uid = create_user("google", f"sub_{uuid.uuid4().hex[:8]}", f"{vid}@example.com", "R1 S7Err", "")
        job_id = create_job(video_id=vid, user_id=uid)

        with patch("services.orchestrator.run_metadata_worker", return_value=_mock_metadata(vid)), \
             patch("services.orchestrator.run_transcript_worker", return_value=_mock_transcript(vid)), \
             patch("services.orchestrator.run_videolens_analysis", return_value=_mock_raw_analysis()), \
             patch("services.orchestrator.run_learning_worker", side_effect=RuntimeError("Stage 7 boom")), \
             patch("services.orchestrator.run_export_worker", return_value=WorkerResult("export_pdf", True, {"pdf": "ok"})):
            run_analysis_job(job_id, vid, user_id=uid)

        job = get_job(job_id)
        self.assertEqual(job["status"], STATUS_PARTIAL)
        self.assertTrue(job["is_partial"])
        self.assertEqual(job["module_status"]["metadata"], "COMPLETED")
        self.assertEqual(job["module_status"]["transcript"], "COMPLETED")
        self.assertEqual(job["module_status"]["summary"], "COMPLETED")
        self.assertEqual(job["module_status"]["chapters"], "COMPLETED")
        self.assertEqual(job["module_status"]["learning"], "FAILED")
        self.assertIn("Stage 7 boom", job["failed_modules"].get("learning", ""))
        self.assertTrue(job["result"]["video_overview"]["summary"])

    def test_05_stage9_non_terminal_validating_and_cache_hit_preserves_is_partial(self):
        vid = f"r1stage9_{uuid.uuid4().hex[:8]}"
        uid = create_user("google", f"sub_{uuid.uuid4().hex[:8]}", f"{vid}@example.com", "R1 Stage9", "")
        job_id = orchestrator.create_job(video_id=vid, user_id=uid)
        orchestrator.update_stage(
            job_id,
            9,
            "Preparing dashboard",
            progress=95,
            module_status={"metadata": "COMPLETED", "transcript": "COMPLETED"},
        )
        live = orchestrator.get_job(job_id)
        self.assertEqual(live["status"], STATUS_VALIDATING)
        with get_db() as conn:
            row = conn.execute("SELECT status FROM analysis_jobs WHERE id = ?", (job_id,)).fetchone()
            self.assertEqual(row["status"], "VALIDATING")

        # Save a partial cached analysis and verify cache-hit preserves partial flags & module_status
        partial_vid = f"r1pcache_{uuid.uuid4().hex[:8]}"
        partial_payload = _mock_raw_analysis()
        partial_payload["_meta"] = {"video_id": partial_vid, "title": "Cached Partial", "duration": "10:00", "duration_seconds": 600}
        partial_payload["_partial"] = True
        partial_payload["is_partial"] = True
        partial_payload["_is_partial"] = True
        partial_payload["_module_status"] = {
            "metadata": "COMPLETED",
            "transcript": "COMPLETED",
            "summary": "COMPLETED",
            "chapters": "COMPLETED",
            "learning": "FAILED",
            "export_pdf": "FAILED",
        }
        partial_payload["failed_modules"] = {
            "learning": "Prior worker timeout",
            "export_pdf": "PDF memory error",
        }
        save_cached_analysis(partial_vid, "Cached Partial", "Author", "10:00", partial_payload, user_id=uid)

        hit_job_id = create_job(video_id=partial_vid, user_id=uid)
        run_analysis_job(hit_job_id, partial_vid, user_id=uid)
        hit_job = get_job(hit_job_id)
        self.assertEqual(hit_job["status"], STATUS_PARTIAL)
        self.assertTrue(hit_job["is_partial"])
        self.assertEqual(hit_job["module_status"]["learning"], "FAILED")

    def test_06_frontend_progressive_ui_counts_summary_and_partial_without_wiping(self):
        script_path = os.path.join(BASE_DIR, "static", "script.js")
        with open(script_path, "r", encoding="utf-8") as f:
            script_src = f.read()

        # Verify polling logic handles partial & preserves partial results on error status
        self.assertIn("jobData.status === 'partial'", script_src)
        self.assertIn("jobData.result && (jobData.result._meta || jobData.result.video_overview || jobData.result._transcript_sample)", script_src)

        node_exe = shutil.which("node")
        self.assertIsNotNone(node_exe, "Node.js is required to verify updateProgressiveModulesUI behavior")

        js_harness = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const code = fs.readFileSync(process.argv[1], 'utf8');
const startIdx = code.indexOf('let renderedProgressiveModules');
const endIdx = code.indexOf('// ===== Analysis Pipeline Polling & Progress =====');
assert(startIdx !== -1 && endIdx !== -1, 'Could not slice progressive module functions');
const slice = code.slice(startIdx, endIdx);

function makeEl(id) {
  const badge = { textContent: '', style: {} };
  return {
    id,
    style: { display: 'none' },
    textContent: '',
    innerHTML: '',
    src: '',
    _classes: new Set(),
    classList: {
      add(c) { this._owner._classes.add(c); },
      remove(c) { this._owner._classes.delete(c); },
      contains(c) { return this._owner._classes.has(c); }
    },
    querySelector(sel) { return sel === '.prog-card-badge' ? badge : null; },
    _badge: badge,
  };
}
const ids = [
  'progressiveDeliveryFeed', 'modulesCompletedCount', 'partialDeliveryBanner',
  'progCardMetadata', 'progMetaThumb', 'progMetaTitle', 'progMetaAuthor', 'progMetaDuration',
  'dashTitle', 'dashAuthor', 'dashDuration', 'dashThumbnail',
  'progCardTranscript', 'progTranscriptCount', 'progTranscriptPreview',
  'progCardSummary', 'progSummaryPreview', 'overviewSummaryText',
  'progCardChapters', 'progChaptersCount', 'progChaptersPreview'
];
const elements = {};
for (const id of ids) {
  const el = makeEl(id);
  el.classList._owner = el;
  elements[id] = el;
}

const sandbox = {
  document: { getElementById: (id) => elements[id] || null },
  escapeHtml: (s) => String(s || ''),
  formatSeconds: (s) => `00:${String(Math.floor(s || 0)).padStart(2, '0')}`,
  console
};
vm.createContext(sandbox);
vm.runInContext(slice, sandbox);

// Case A: modules.summary (live orchestrator key) updates #modulesCompletedCount to 4 of 4
sandbox.resetProgressiveModules();
sandbox.updateProgressiveModulesUI({
  metadata: { title: 'Video A', author: 'Auth', duration: '10:00', thumbnail_url: 'http://x/t.jpg' },
  transcript: [{ text: 'First line' }, { text: 'Second line' }],
  summary: { summary: 'Executive thesis ready here.' },
  chapters: [{ start_time: '00:00', title: 'Intro' }]
}, { metadata: 'COMPLETED', transcript: 'COMPLETED', summary: 'COMPLETED', chapters: 'COMPLETED' });

assert.strictEqual(elements.modulesCompletedCount.textContent, '4 of 4 core modules ready');
assert.strictEqual(elements.progCardSummary.style.display, 'block');
assert.strictEqual(elements.progSummaryPreview.textContent, 'Executive thesis ready here.');

// Case B: modules.overview alias + partial failures report 2 of 4 (never 0 of 4)
sandbox.resetProgressiveModules();
sandbox.updateProgressiveModulesUI({
  metadata: { title: 'Video B', author: 'Auth', duration: '05:00' },
  overview: { summary: 'Overview alias summary.' }
}, { metadata: 'COMPLETED', transcript: 'FAILED', summary: 'COMPLETED', chapters: 'SKIPPED' });

assert.strictEqual(elements.modulesCompletedCount.textContent, '2 of 4 core modules ready');
assert.strictEqual(elements.progCardTranscript._badge.textContent, '✕ Module Failed');
assert.strictEqual(elements.progCardChapters._badge.textContent, '⊘ Skipped');
assert.strictEqual(elements.progCardSummary.style.display, 'block');
"""
        proc = subprocess.run([node_exe, "-e", js_harness, script_path], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, f"Node UI check failed: {proc.stderr}\n{proc.stdout}")


# =============================================================================
# R2: Evidence Verification Engine
# =============================================================================

class TestR2EvidenceVerificationEngine(unittest.TestCase):
    def setUp(self):
        CACHE.clear()
        self.segments = [
            {
                "id": "seg_0",
                "segment_id": "seg_0",
                "text": "Distributed systems isolate faults across independent service boundaries.",
                "start": 0.0,
                "duration": 30.0,
                "end": 30.0,
                "timestamp": "00:00",
            },
            {
                "id": "seg_1",
                "segment_id": "seg_1",
                "text": "Circuit breakers prevent cascading failures when downstream latency spikes.",
                "start": 30.0,
                "duration": 45.0,
                "end": 75.0,
                "timestamp": "00:30",
            },
            {
                "id": "seg_2",
                "segment_id": "seg_2",
                "text": "Our deployment strategy uses gradual canary rollouts for safety.",
                "start": 75.0,
                "duration": 45.0,
                "end": 120.0,
                "timestamp": "01:15",
            },
        ]
        self.max_dur = 120.0

    def test_01_claims_grounding_stem_matching_out_of_bounds_mismatched_and_substring_guard(self):
        claims = [
            {"claim": "Distributed system failures cascade across service boundaries", "seconds": 10},
            {"claim": "Out of bounds timestamp claim", "timestamp": "08:00", "seconds": 480},
            {"claim": "Quantum bananas orbit Jupiter continuously", "seconds": 35},
            {"claim": "Rat trapped inside maze", "seconds": 80},  # 'rat' is substring of 'strategy' - must NOT verify
        ]
        grounded, stats = verify_grounded_claims(claims, self.segments, max_duration=self.max_dur)
        self.assertEqual(len(grounded), 4)
        self.assertTrue(grounded[0]["verified"])
        self.assertFalse(grounded[0]["flagged"])
        self.assertEqual(grounded[0]["grounding_status"], "VERIFIED")
        self.assertTrue(0 <= grounded[0]["seconds"] <= self.max_dur)
        self.assertTrue(len(grounded[0]["transcript_excerpt"]) > 0)

        for idx in (1, 2, 3):
            self.assertFalse(grounded[idx]["verified"], f"Claim {idx} should not be verified: {grounded[idx]}")
            self.assertTrue(grounded[idx]["flagged"])
            self.assertEqual(grounded[idx]["grounding_status"], "UNGROUNDED")

        # Strict mode withholds ungrounded claims
        strict_claims, strict_stats = verify_grounded_claims(
            claims, self.segments, max_duration=self.max_dur, reject_ungrounded=True
        )
        self.assertEqual(len(strict_claims), 1)
        self.assertEqual(strict_stats["rejected_count"], 3)

    def test_02_verify_summary_evidence_flags_and_withholds_ungrounded_sentences(self):
        summary_text = (
            "Circuit breakers prevent cascading failures when downstream latency spikes. "
            "Martian penguins invented solar batteries in Antarctica."
        )
        items, stats = verify_summary_evidence(summary_text, self.segments, max_duration=self.max_dur, reject_ungrounded=False)
        self.assertEqual(len(items), 2)
        self.assertTrue(items[0]["verified"])
        self.assertEqual(items[0]["grounding_status"], "VERIFIED")
        self.assertTrue(items[0]["transcript_excerpt"])
        self.assertFalse(items[1]["verified"])
        self.assertTrue(items[1]["flagged"])
        self.assertEqual(items[1]["grounding_status"], "UNGROUNDED")
        self.assertEqual(stats["verified_count"], 1)

        strict_items, strict_stats = verify_summary_evidence(
            summary_text, self.segments, max_duration=self.max_dur, reject_ungrounded=True
        )
        self.assertEqual(len(strict_items), 1)
        self.assertEqual(len(strict_stats["withheld_statements"]), 1)
        self.assertNotIn("Martian penguins", strict_stats["verified_summary_text"])

    def test_03_classify_contradictions_grounds_both_sides_and_filters_hallucinations(self):
        contradictions = [
            {
                "topic": "Deployment Safety",
                "nuance": "trade-off at scale",
                "statement_a": {"text": "Distributed systems isolate faults across service boundaries", "seconds": 5},
                "statement_b": {"text": "Gradual canary rollouts protect deployment strategy", "seconds": 80},
            },
            {
                "topic": "Hallucinated Tension",
                "nuance": "direct clash",
                "statement_a": {"text": "Unicorns power all cloud clusters", "seconds": 10},
                "statement_b": {"text": "Submarines operate without water", "seconds": 500},
            },
        ]
        flagged_res = classify_contradictions(
            contradictions, transcript_segments=self.segments, max_duration=self.max_dur, reject_ungrounded=False
        )
        self.assertEqual(len(flagged_res), 2)
        self.assertTrue(flagged_res[0]["verified"])
        self.assertFalse(flagged_res[0]["flagged"])
        self.assertEqual(flagged_res[0]["grounding_status"], "VERIFIED")
        self.assertTrue(flagged_res[0]["statement_a"]["transcript_excerpt"])
        self.assertTrue(flagged_res[0]["statement_b"]["transcript_excerpt"])

        self.assertFalse(flagged_res[1]["verified"])
        self.assertTrue(flagged_res[1]["flagged"])
        self.assertEqual(flagged_res[1]["grounding_status"], "UNGROUNDED")

        strict_res = classify_contradictions(
            contradictions, transcript_segments=self.segments, max_duration=self.max_dur, reject_ungrounded=True
        )
        self.assertEqual(len(strict_res), 1)
        self.assertEqual(strict_res[0]["topic"], "Deployment Safety")

    def test_04_copilot_grounding_valid_invalid_ts_mismatched_uncited_and_post_chat(self):
        # 1. Valid vs invalid timestamp vs mismatched content
        ans = (
            "Circuit breakers prevent cascading failures when latency spikes [00:30]. "
            "Underwater volcanoes bake sourdough bread [00:05]. "
            "Future prophecy exceeds video length [09:59]."
        )
        out_text, citations, summary = ground_copilot_response(
            ans, self.segments, max_duration=self.max_dur, reject_ungrounded=True
        )
        statuses = [c["grounding_status"] for c in citations]
        self.assertEqual(statuses, ["VERIFIED", "MISMATCHED_EVIDENCE", "INVALID_TIMESTAMP"])
        self.assertTrue(citations[0]["valid"])
        self.assertTrue(citations[0]["transcript_excerpt"])
        self.assertFalse(citations[1]["valid"])
        self.assertTrue(citations[1]["flagged"])
        self.assertFalse(citations[2]["valid"])
        self.assertIn("[⚠ Unverified Timestamp/Evidence]", out_text)
        self.assertGreaterEqual(len(summary["withheld_claims"]), 2)

        # 2. Uncited substantive answer -> 0.0 confidence, UNGROUNDED
        _, uncited_cites, uncited_sum = ground_copilot_response(
            "Databases always achieve zero latency without network hardware.",
            self.segments,
            max_duration=self.max_dur,
        )
        self.assertEqual(uncited_cites, [])
        self.assertEqual(uncited_sum["grounding_confidence"], 0.0)
        self.assertEqual(uncited_sum["grounding_status"], "UNGROUNDED")
        self.assertGreaterEqual(uncited_sum["ungrounded_sentences_count"], 1)

        # 3. End-to-end POST /api/chat with mocked LLM
        client = _dev_login_client(f"r2chat_{uuid.uuid4().hex[:8]}@example.com")
        vid = f"r2vid_{uuid.uuid4().hex[:8]}"
        uid = client.get("/api/me").get_json()["user"]["id"]
        analysis = _mock_raw_analysis()
        analysis["_meta"] = {"video_id": vid, "title": "R2 Chat Video", "duration": "02:00", "duration_seconds": 120}
        analysis["transcript_segments"] = self.segments
        save_cached_analysis(vid, "R2 Chat Video", "Dr. Elena Vance", "02:00", analysis, user_id=uid)

        class _ChatResp:
            text = (
                "Distributed systems isolate faults across boundaries [00:00]. "
                "Unrelated claim at invalid timestamp [08:00]."
            )

        with patch("app.call_gemini_with_fallback", return_value=_ChatResp()):
            res = client.post("/api/chat", json={"video_id": vid, "question": "How are faults isolated?"})
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertEqual(len(body["citations"]), 2)
        self.assertEqual(body["citations"][0]["grounding_status"], "VERIFIED")
        self.assertEqual(body["citations"][1]["grounding_status"], "INVALID_TIMESTAMP")
        self.assertEqual(body["grounding_summary"]["invalid_citations"], 1)

    def test_05_synthesized_transcript_items_never_verified(self):
        claims, _ = verify_grounded_claims(
            [{"claim": "Distributed systems isolate faults", "seconds": 5}],
            self.segments,
            max_duration=self.max_dur,
            is_synthesized_transcript=True,
        )
        self.assertFalse(claims[0]["verified"])
        self.assertEqual(claims[0]["grounding_status"], "UNVERIFIED_NO_TRANSCRIPT")

        sum_items, _ = verify_summary_evidence(
            "Distributed systems isolate faults across boundaries.",
            self.segments,
            max_duration=self.max_dur,
            is_synthesized_transcript=True,
        )
        self.assertFalse(sum_items[0]["verified"])
        self.assertEqual(sum_items[0]["grounding_status"], "UNVERIFIED_NO_TRANSCRIPT")

        _, cop_cites, cop_sum = ground_copilot_response(
            "Distributed systems isolate faults [00:05].",
            self.segments,
            max_duration=self.max_dur,
            is_synthesized_transcript=True,
        )
        self.assertFalse(cop_cites[0]["valid"])
        self.assertEqual(cop_cites[0]["grounding_status"], "UNVERIFIED_NO_TRANSCRIPT")
        self.assertEqual(cop_sum["grounding_confidence"], 0.0)


# =============================================================================
# R3: Honest Empty States Without Fabricated Data
# =============================================================================

class TestR3HonestEmptyStates(unittest.TestCase):
    def test_01_backend_schema_workers_and_pdf_emit_zero_fabricated_metrics(self):
        schema = _ensure_complete_schema({}, "12:00", "Failed Test", "Creator")
        ov = schema["video_overview"]
        metrics = schema["metrics"]
        self.assertIsNone(ov["content_type_confidence"])
        self.assertIsNone(ov["sentiment_label"])
        self.assertEqual(ov["summary"], "")
        self.assertIsNone(metrics["quality_score"])
        self.assertIsNone(metrics["sentiment"])
        self.assertEqual(schema["quality_scorecard"], {})
        self.assertEqual(schema["engagement_curve"], [])
        self.assertIsNone(schema["copilot_briefing"]["fact_check_score"])
        self.assertEqual(schema["copilot_briefing"]["precomputed_qa"], [])

        # summary_worker fails cleanly instead of fabricating 88/100
        s_res = run_summary_worker([], {"title": "T"}, raw_analysis=None)
        self.assertFalse(s_res["success"])
        s_res_ai_fail = run_summary_worker([], {"title": "T"}, raw_analysis={"_ai_failed": True})
        self.assertFalse(s_res_ai_fail["success"])

        # chapter_worker fallback builds real-segment chapters without fake viral_clips(90) or tweets
        segs = [{"start": 0, "duration": 60, "end": 60, "text": "Real spoken content here."}]
        c_res = run_chapter_worker(segs, {"title": "T", "duration_seconds": 120}, raw_analysis={})
        self.assertTrue(c_res["success"])
        repurp = c_res["data"]["creator_repurposing"]
        self.assertNotIn("viral_clips", repurp)
        self.assertNotIn("twitter_thread", repurp)
        self.assertNotIn("linkedin_post", repurp)

        # PDF generation succeeds on empty honest schema without "8.5/10" or "88/100"
        schema["_meta"] = {"video_id": "empty_pdf", "title": "Empty Analysis", "author": "Creator", "duration": "12:00"}
        pdf_buf = generate_detailed_pdf(schema)
        pdf_bytes = pdf_buf.read()
        self.assertTrue(pdf_bytes.startswith(b"%PDF"))
        self.assertNotIn(b"88/100", pdf_bytes)
        self.assertNotIn(b"8.5/10", pdf_bytes)

    def test_02_rendered_html_and_script_have_honest_empty_states_and_normalized_confidence(self):
        client = app.test_client()
        res = client.get("/")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)

        self.assertNotIn("88/100", html)
        self.assertNotIn("94% conf", html)
        self.assertNotIn("94% Confidence", html)
        self.assertNotIn("Positive (82%)", html)
        self.assertRegex(html, r'id="metricQuality"[^>]*>N/A<')
        self.assertRegex(html, r'id="metricSentiment"[^>]*>N/A<')

        with open(os.path.join(BASE_DIR, "static", "script.js"), "r", encoding="utf-8") as f:
            js = f.read()

        for forbidden in ("|| 88", "|| 94", "|| 96", "|| 'Positive'", "['04:15', '12:30', '24:10']"):
            self.assertNotIn(forbidden, js)
        self.assertIn("Quality scorecard unavailable", js)
        self.assertIn("Engagement curve unavailable", js)

        # Verify float confidence_score scaling in _normalizeConfidencePercent (0.85 -> 85, null -> null)
        node_exe = shutil.which("node")
        self.assertIsNotNone(node_exe)
        idx = js.index("function _normalizeConfidencePercent")
        end_idx = js.index("function openEvidenceInspector")
        snippet = js[idx:end_idx]
        proc = subprocess.run(
            [
                node_exe,
                "-e",
                snippet
                + "\nconst a=require('assert'); a.strictEqual(_normalizeConfidencePercent(0.85),85); a.strictEqual(_normalizeConfidencePercent(null),null); a.strictEqual(_normalizeConfidencePercent(92),92);",
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)


# =============================================================================
# R4: Product Simplification
# =============================================================================

class TestR4ProductSimplification(unittest.TestCase):
    def test_01_primary_ux_centers_on_understand_research_learn_with_advanced_collapsed(self):
        client = app.test_client()
        res = client.get("/")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)

        # Persona workflow bar removed
        self.assertNotIn('id="intelligenceWorkflowsBar"', html)

        # Primary mode selector bar has ONLY Understand, Research, Learn
        mode_bar_match = re.search(
            r'<div class="mode-selector-bar">(.*?)</div>\s*<!-- MODE PANES CONTAINER -->',
            html,
            re.DOTALL,
        )
        self.assertIsNotNone(mode_bar_match, "Could not locate .mode-selector-bar")
        mode_bar_html = mode_bar_match.group(1)
        modes = re.findall(r'data-mode="([^"]+)"', mode_bar_html)
        self.assertEqual(modes, ["understand", "research", "learn"])

        # Dedicated panes exist
        self.assertIn('id="pane-understand"', html)
        self.assertIn('id="pane-research"', html)
        self.assertIn('id="pane-learn"', html)

        # Top header nav omits top-level Compare button
        nav_match = re.search(r'<div class="nav-actions">(.*?)</div>\s*</header>', html, re.DOTALL)
        self.assertIsNotNone(nav_match)
        self.assertNotIn("switchMainMode('compare')", nav_match.group(1))
        self.assertNotIn(">Compare<", nav_match.group(1))

        # Secondary tools tucked behind More Capabilities / sidebarAdvancedToolsGroup / advancedToolsDrawerContent
        self.assertIn('id="moreCapabilitiesToggleBtn"', html)
        self.assertIn('id="moreCapabilitiesGrid"', html)
        self.assertIn('id="sidebarAdvancedToolsGroup"', html)
        self.assertIn('id="advancedResearchSection"', html)
        self.assertIn('id="advancedToolsDrawerContent"', html)
        self.assertRegex(html, r'class="[^"]*advanced-analytical-tool collapsed[^"]*"[^>]*id="section-compare"')
        self.assertRegex(html, r'class="[^"]*advanced-analytical-tool collapsed[^"]*"[^>]*id="section-copilot"')
        self.assertRegex(html, r'class="[^"]*advanced-analytical-tool collapsed[^"]*"[^>]*id="section-clips"')


# =============================================================================
# R5: Sustainable Pricing, Credits & Privacy Controls
# =============================================================================

class TestR5PricingCreditsAndPrivacyControls(unittest.TestCase):
    def setUp(self):
        CACHE.clear()

    def test_01_pricing_ui_replaces_unlimited_and_caps_legacy_unlimited_at_120(self):
        client = app.test_client()
        html = client.get("/").get_data(as_text=True)
        modal_match = re.search(r'<div id="upgradeModal".*?</div>\s*<div id="supportModal"', html, re.DOTALL)
        self.assertIsNotNone(modal_match)
        modal_html = modal_match.group(0)
        self.assertIn("pro120", modal_html)
        self.assertIn("Pro 120 Credit Pack", modal_html)
        self.assertNotIn("₹99/mo", modal_html)
        self.assertNotIn("$4.99/mo", modal_html)
        self.assertNotIn("VIP-UNLIMITED", html)

        # API plans preserves legacy compatibility keys plus pro120
        plans = client.get("/api/payment/plans").get_json()["plans"]
        self.assertIn("pro120", plans)
        self.assertEqual(plans["pro120"]["quota"], 120)
        self.assertEqual(plans["pro120"]["price"], 99)
        self.assertIn("free", plans)
        self.assertIn("pack10", plans)
        self.assertIn("unlimited", plans)

        # Non-owner user with legacy 'unlimited' plan is capped at 120 credits
        uid = create_user("google", f"sub_leg_{uuid.uuid4().hex[:8]}", f"leg_{uuid.uuid4().hex[:6]}@example.com", "Legacy User", "")
        update_user_plan(uid, "unlimited", -1)
        q = check_quota(user_id=uid, required_credits=1)
        self.assertTrue(q["allowed"])
        self.assertFalse(q["is_owner"])
        self.assertEqual(q["limit"], LEGACY_UNLIMITED_CREDIT_CAP)
        self.assertEqual(q["remaining"], 120)

        update_user_quota(uid, increment=120)
        q_exhausted = check_quota(user_id=uid, required_credits=1)
        self.assertFalse(q_exhausted["allowed"])
        self.assertEqual(q_exhausted["remaining"], 0)

        # Owner gets bypass
        owner_uid = create_user("google", f"sub_own_{uuid.uuid4().hex[:8]}", "ganeshmalli954@gmail.com", "Owner", "")
        q_owner = check_quota(user_id=owner_uid, required_credits=50)
        self.assertTrue(q_owner["allowed"])
        self.assertTrue(q_owner["is_owner"])
        self.assertEqual(q_owner["limit"], -1)

        # Additive credit top-up from legacy -1 and hardcoded VIP code removal
        auth_client = _dev_login_client(f"topup_{uuid.uuid4().hex[:8]}@example.com")
        me_uid = auth_client.get("/api/me").get_json()["user"]["id"]
        update_user_plan(me_uid, "unlimited", -1)
        update_user_quota(me_uid, increment=120)
        pay_res = auth_client.post("/api/payment/verify", json={"plan": "pro120"})
        self.assertEqual(pay_res.status_code, 200)
        pay_data = pay_res.get_json()
        self.assertEqual(pay_data["credits_added"], 120)
        self.assertEqual(pay_data["quota_limit"], 240)
        self.assertEqual(check_quota(user_id=me_uid)["remaining"], 120)

        vip_res = auth_client.post("/api/redeem", json={"code": "VIP-UNLIMITED"})
        self.assertFalse(vip_res.get_json()["success"])

    def test_02_credits_endpoint_analyze_chat_compare_enforcement_and_concurrency_race(self):
        email = f"cred_{uuid.uuid4().hex[:8]}@example.com"
        client = _dev_login_client(email)
        uid = client.get("/api/me").get_json()["user"]["id"]

        cred_res = client.get("/api/credits")
        self.assertEqual(cred_res.status_code, 200)
        cred_json = cred_res.get_json()
        self.assertEqual(cred_json["credits_limit"], 5)
        self.assertEqual(cred_json["credits_remaining"], 5)
        self.assertIn("ledger", cred_json)

        # Long cached video (90 mins -> 6 credits) exceeds 5 free credits -> 402
        long_vid = f"lv_{uuid.uuid4().hex[:8]}"  # 11-char YouTube video ID
        long_analysis = _mock_raw_analysis("01:30:00", "90 Min Lecture")
        long_analysis["_meta"] = {
            "video_id": long_vid,
            "title": "90 Min Lecture",
            "duration": "01:30:00",
            "duration_seconds": 5400,
        }
        save_cached_analysis(long_vid, "90 Min Lecture", "Prof", "01:30:00", long_analysis)
        self.assertEqual(calculate_credit_cost("01:30:00"), 6)

        res_402 = client.post("/api/analyze", json={"url": f"https://www.youtube.com/watch?v={long_vid}"})
        self.assertEqual(res_402.status_code, 402)

        # Chat and Compare deduct 1 credit each and fail with 402 when credits reach 0
        class _FakeLLM:
            text = json.dumps({"title_a": "A", "title_b": "B", "synthesis_verdict": "Aligned [00:05]"})

        with patch("app.call_gemini_with_fallback", return_value=_FakeLLM()):
            for _ in range(3):
                r_chat = client.post("/api/chat", json={"question": "Summarize?", "snippets": [{"start": 0, "duration": 10, "text": "Aligned"}]})
                self.assertEqual(r_chat.status_code, 200)
            for _ in range(2):
                r_cmp = client.post("/api/compare", json={"video_a": {"title": "A"}, "video_b": {"title": "B"}})
                self.assertEqual(r_cmp.status_code, 200)

        self.assertEqual(client.get("/api/credits").get_json()["credits_remaining"], 0)
        self.assertEqual(client.post("/api/chat", json={"question": "More?"}).status_code, 402)
        self.assertEqual(client.post("/api/compare", json={"video_a": {"title": "A"}, "video_b": {"title": "B"}}).status_code, 402)

        # Atomic concurrency race check on consume_credits_atomic
        race_uid = create_user("google", f"sub_race_{uuid.uuid4().hex[:8]}", f"race_{uuid.uuid4().hex[:6]}@example.com", "Race User", "")
        results = []
        lock = threading.Lock()
        barrier = threading.Barrier(12)

        def _worker():
            barrier.wait()
            res = consume_credits_atomic(user_id=race_uid, amount=1, reason="concurrency_test")
            with lock:
                results.append(res)

        threads = [threading.Thread(target=_worker) for _ in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        allowed_count = sum(1 for r in results if r.get("allowed"))
        rejected_count = sum(1 for r in results if not r.get("allowed"))
        self.assertEqual(allowed_count, 5)
        self.assertEqual(rejected_count, 7)
        self.assertEqual(get_user(race_uid)["quota_used"], 5)
        self.assertEqual(len(get_credit_ledger(user_id=race_uid, limit=20)), 5)

    def test_03_cross_user_and_cross_guest_isolation_plus_trending_privacy(self):
        client_a = _dev_login_client(f"alice_{uuid.uuid4().hex[:8]}@example.com", "Alice")
        client_b = _dev_login_client(f"bob_{uuid.uuid4().hex[:8]}@example.com", "Bob")
        uid_a = client_a.get("/api/me").get_json()["user"]["id"]
        uid_b = client_b.get("/api/me").get_json()["user"]["id"]

        priv_vid = f"privA_{uuid.uuid4().hex[:8]}"
        priv_title = f"Secret Alice Strategy {priv_vid}"
        analysis_a = _mock_raw_analysis(title=priv_title)
        analysis_a["_meta"] = {"video_id": priv_vid, "title": priv_title, "duration": "10:00", "duration_seconds": 600}
        save_cached_analysis(priv_vid, priv_title, "Alice", "10:00", analysis_a, user_id=uid_a)
        record_search_event(user_id=uid_a, query=priv_vid, content_id=priv_vid, content_title=priv_title)

        job_a, _ = submit_or_attach(priv_vid, user_id=uid_a)
        job_b, is_new_b = submit_or_attach(priv_vid, user_id=uid_b)
        self.assertTrue(is_new_b)
        self.assertNotEqual(job_a, job_b)

        # User B blocked from User A's dossier, analysis, chat, job, and history
        self.assertEqual(client_b.get(f"/api/analysis/{priv_vid}").status_code, 403)
        self.assertEqual(client_b.get(f"/api/dossier/{priv_vid}").status_code, 403)
        self.assertEqual(client_b.get(f"/api/job/{job_a}").status_code, 403)
        self.assertEqual(client_b.post("/api/chat", json={"video_id": priv_vid, "question": "Leak?"}).status_code, 403)

        page_b = client_b.get(f"/v/{priv_vid}")
        self.assertEqual(page_b.status_code, 200)
        self.assertNotIn(priv_title, page_b.get_data(as_text=True))

        hist_b = client_b.get("/api/history").get_json()["items"]
        self.assertFalse(any(it.get("content_id") == priv_vid for it in hist_b))

        # Private videos never leak into trending podcasts / guest retention notifications
        trending = get_weekly_trending_podcasts(10)
        self.assertFalse(any(t.get("video_id") == priv_vid for t in trending))

        # Cross-guest isolation (separate cookie jars even on identical IP/UA)
        guest1 = app.test_client()
        guest2 = app.test_client()
        guest1.get("/api/me")
        guest2.get("/api/me")
        with guest1.session_transaction() as s1:
            g1_key = s1.get("guest_id")

        guest_vid = f"guest_{uuid.uuid4().hex[:8]}"
        g_analysis = _mock_raw_analysis(title="Guest 1 Private Video")
        g_analysis["_meta"] = {"video_id": guest_vid, "title": "Guest 1 Private Video", "duration": "05:00", "duration_seconds": 300}
        save_cached_analysis(guest_vid, "Guest 1 Private Video", "G1", "05:00", g_analysis, session_key=g1_key)
        g1_job = create_job(video_id=guest_vid, session_key=g1_key)

        self.assertEqual(guest1.get(f"/api/analysis/{guest_vid}").status_code, 200)
        self.assertEqual(guest2.get(f"/api/analysis/{guest_vid}").status_code, 403)
        self.assertEqual(guest2.get(f"/api/dossier/{guest_vid}").status_code, 403)
        self.assertEqual(guest2.get(f"/api/job/{g1_job}").status_code, 403)

    def test_04_token_gated_sharing_and_immediate_revocation(self):
        client_a = _dev_login_client(f"sharer_{uuid.uuid4().hex[:8]}@example.com", "Sharer")
        client_b = _dev_login_client(f"viewer_{uuid.uuid4().hex[:8]}@example.com", "Viewer")
        uid_a = client_a.get("/api/me").get_json()["user"]["id"]

        vid = f"sharevid_{uuid.uuid4().hex[:8]}"
        analysis = _mock_raw_analysis(title="Shared Dossier Title")
        analysis["_meta"] = {"video_id": vid, "title": "Shared Dossier Title", "duration": "05:00", "duration_seconds": 300}
        save_cached_analysis(vid, "Shared Dossier Title", "Author", "05:00", analysis, user_id=uid_a)

        # Private by default; User B cannot manage share
        st0 = client_a.get(f"/api/dossier/{vid}/share").get_json()
        self.assertFalse(st0["is_public"])
        self.assertIsNone(st0["share_token"])
        self.assertEqual(client_b.post(f"/api/dossier/{vid}/share", json={"enabled": True}).status_code, 403)

        # User A enables token-gated sharing
        en = client_a.post(f"/api/dossier/{vid}/share", json={"enabled": True}).get_json()
        token = en["share_token"]
        self.assertTrue(token)
        self.assertFalse(en["is_public"])

        # User B without token still blocked; with token succeeds
        self.assertEqual(client_b.get(f"/api/dossier/{vid}").status_code, 403)
        self.assertEqual(client_b.get(f"/api/dossier/{vid}?token={token}").status_code, 200)
        self.assertEqual(client_b.get(f"/api/analysis/{vid}?token={token}").status_code, 200)
        v_ok = client_b.get(f"/v/{vid}?token={token}")
        self.assertIn("Shared Dossier Title", v_ok.get_data(as_text=True))

        # Revoke immediately invalidates token
        self.assertEqual(client_a.delete(f"/api/dossier/{vid}/share").status_code, 200)
        self.assertEqual(client_b.get(f"/api/dossier/{vid}?token={token}").status_code, 403)

    def test_05_single_history_dossier_deletion_account_purge_and_guest_quota_preservation(self):
        client_a = _dev_login_client(f"delA_{uuid.uuid4().hex[:8]}@example.com", "DelA")
        client_b = _dev_login_client(f"delB_{uuid.uuid4().hex[:8]}@example.com", "DelB")
        uid_a = client_a.get("/api/me").get_json()["user"]["id"]
        uid_b = client_b.get("/api/me").get_json()["user"]["id"]

        shared_vid = f"delvid_{uuid.uuid4().hex[:8]}"
        payload = _mock_raw_analysis(title="Deletable Dossier")
        payload["_meta"] = {"video_id": shared_vid, "title": "Deletable Dossier", "duration": "04:00", "duration_seconds": 240}
        save_cached_analysis(shared_vid, "Deletable Dossier", "Author", "04:00", payload, user_id=uid_a)
        save_cached_analysis(shared_vid, "Deletable Dossier", "Author", "04:00", payload, user_id=uid_b)
        hist_id_a = record_search_event(user_id=uid_a, query=shared_vid, content_id=shared_vid, content_title="Deletable Dossier")

        # User B cannot delete User A's history item
        self.assertEqual(client_b.delete(f"/api/history/{hist_id_a}").status_code, 403)
        self.assertEqual(client_a.delete(f"/api/history/{hist_id_a}").status_code, 200)
        self.assertFalse(any(it.get("id") == hist_id_a for it in client_a.get("/api/history").get_json()["items"]))

        # User A deletes own dossier; User B's copy remains intact
        self.assertEqual(client_a.delete(f"/api/dossier/{shared_vid}").status_code, 200)
        self.assertEqual(client_a.get(f"/api/dossier/{shared_vid}").status_code, 403)  # User B still owns private row
        self.assertEqual(client_b.get(f"/api/dossier/{shared_vid}").status_code, 200)

        # User A full account purge
        purge_res = client_a.delete("/api/account/data", json={"delete_account": True})
        self.assertEqual(purge_res.status_code, 200)
        self.assertTrue(purge_res.get_json()["account_deleted"])
        self.assertIsNone(get_user(uid_a))

        # Guest data purge preserves anon_sessions.quota_used
        guest = app.test_client()
        guest.get("/api/me")
        with guest.session_transaction() as sess:
            g_own = sess.get("guest_id")
            g_quota = sess.get("session_key")
        consume_credits_atomic(session_key=g_quota, amount=2, reason="guest_use")
        save_cached_analysis(f"gvid_{uuid.uuid4().hex[:6]}", "Guest Video", "G", "02:00", payload, session_key=g_own)

        g_purge = guest.delete("/api/account/data")
        self.assertEqual(g_purge.status_code, 200)
        self.assertEqual(guest.get("/api/credits").get_json()["credits_used"], 2)

        # Visible UI controls & localStorage scoping
        html = app.test_client().get("/").get_data(as_text=True)
        self.assertIn('id="shareDossierBtn"', html)
        self.assertIn('id="shareModal"', html)
        self.assertIn('id="btnRevokeShareLink"', html)
        self.assertIn('id="deleteDossierBtn"', html)
        self.assertIn('id="privacyDataModal"', html)
        self.assertIn("deleteAccountData(", html)

        with open(os.path.join(BASE_DIR, "static", "script.js"), "r", encoding="utf-8") as f:
            js = f.read()
        self.assertIn("videolens_history_v1_${currentUser && currentUser.id ? currentUser.id : 'guest'}", js)
        self.assertIn("clearUserLocalHistory(", js)


if __name__ == "__main__":
    unittest.main()
