import time
from typing import Any, Dict, List, Optional

def run_claim_worker(
    segments: List[Dict[str, Any]],
    metadata: Dict[str, Any],
    key_pool: Optional[List[str]] = None,
    is_paid: bool = False,
    raw_analysis: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """
    Worker 5: Claim & Contradiction Worker (Non-Essential Auxiliary)
    Extracts distinct claims, statistics, speculations, and logical contradictions.
    Fault-isolated so errors degrade gracefully to PARTIAL without failing the job.
    """
    from services.workers import WorkerResult
    start_t = time.time()

    try:
        if (
            not raw_analysis
            or not isinstance(raw_analysis, dict)
            or "error" in raw_analysis
            or raw_analysis.get("_ai_failed")
        ):
            return WorkerResult(
                module="claims",
                success=False,
                error="Claims extraction unavailable (upstream AI analysis failed)",
                is_essential=False,
                execution_time=time.time() - start_t
            )

        claims = raw_analysis.get("claims", [])
        if not claims and "key_takeaways" in raw_analysis:
            claims = raw_analysis.get("key_takeaways", [])
        factual_claims = raw_analysis.get("factual_claims") or claims
        contradictions = raw_analysis.get("contradictions", [])
        insights = raw_analysis.get("insights", [])

        dur_sec = 7200
        author = ""
        is_synthesized = bool(raw_analysis.get("_is_synthesized"))
        if metadata and isinstance(metadata, dict):
            dur_sec = metadata.get("duration_seconds", 7200)
            author = metadata.get("author", "")
            is_synthesized = is_synthesized or bool(metadata.get("is_synthesized"))

        import inspect
        from services.verification_service import verify_grounded_claims, verify_grounded_insights, classify_contradictions

        def _call_compat(fn, **kwargs):
            sig = inspect.signature(fn)
            filtered = {k: v for k, v in kwargs.items() if k in sig.parameters}
            return fn(**filtered)

        grounded_claims, v_stats = _call_compat(
            verify_grounded_claims,
            claims=claims,
            transcript_segments=segments or [],
            max_duration=dur_sec,
            channel_author=author,
            is_synthesized_transcript=is_synthesized,
        )

        grounded_insights = []
        if insights:
            grounded_insights, _ = _call_compat(
                verify_grounded_insights,
                insights=insights,
                transcript_segments=segments or [],
                max_duration=dur_sec,
                channel_author=author,
                is_synthesized_transcript=is_synthesized,
            )

        classified_contradictions = _call_compat(
            classify_contradictions,
            contradictions=contradictions,
            transcript_segments=segments or [],
            max_duration=dur_sec,
            is_synthesized_transcript=is_synthesized,
        )

        data = {
            "claims": grounded_claims,
            "factual_claims": grounded_claims,
            "insights": grounded_insights,
            "contradictions": classified_contradictions,
            "verification_stats": v_stats
        }

        return WorkerResult(
            module="claims",
            success=True,
            data=data,
            is_essential=False,
            execution_time=time.time() - start_t
        )

    except Exception as e:
        return WorkerResult(
            module="claims",
            success=False,
            error=str(e),
            is_essential=False,
            execution_time=time.time() - start_t
        )
