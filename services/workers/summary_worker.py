import time
from typing import Any, Dict, List, Optional
from services.metadata_service import parse_duration_string

def run_summary_worker(
    segments: List[Dict[str, Any]],
    metadata: Dict[str, Any],
    key_pool: Optional[List[str]] = None,
    is_paid: bool = False,
    raw_analysis: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """
    Worker 3: Summary Worker (Essential)
    Produces executive synthesis, video overview, key takeaways, metrics,
    quality scorecard, and engagement curve.
    """
    from services.workers import WorkerResult
    start_t = time.time()
    metadata = metadata or {}
    title = metadata.get("title", "YouTube Video")
    author = metadata.get("author", "YouTube Creator")
    dur_str = metadata.get("duration", "N/A")
    dur_sec = metadata.get("duration_seconds", 0)

    try:
        if (
            not raw_analysis
            or not isinstance(raw_analysis, dict)
            or "error" in raw_analysis
            or raw_analysis.get("_ai_failed")
        ):
            return WorkerResult(
                module="summary",
                success=False,
                error="AI summary unavailable or failed",
                is_essential=True,
                execution_time=time.time() - start_t
            )

        video_overview = raw_analysis.get("video_overview") or {}
        if not isinstance(video_overview, dict) or not str(video_overview.get("summary") or "").strip():
            return WorkerResult(
                module="summary",
                success=False,
                error="AI summary returned empty executive summary",
                is_essential=True,
                execution_time=time.time() - start_t
            )

        metrics = raw_analysis.get("metrics") or {}
        quality_scorecard = raw_analysis.get("quality_scorecard") or {}
        key_takeaways = raw_analysis.get("key_takeaways") or []
        engagement_curve = raw_analysis.get("engagement_curve") or []

        # Bound takeaway timestamps
        if dur_sec > 0:
            for t in key_takeaways:
                if isinstance(t, dict):
                    sec = t.get("seconds", 0)
                    if sec > dur_sec:
                        t["seconds"] = dur_sec

        data = {
            "video_overview": video_overview,
            "metrics": metrics,
            "quality_scorecard": quality_scorecard,
            "key_takeaways": key_takeaways,
            "engagement_curve": engagement_curve
        }

        return WorkerResult(
            module="summary",
            success=True,
            data=data,
            is_essential=True,
            execution_time=time.time() - start_t
        )

    except Exception as e:
        return WorkerResult(
            module="summary",
            success=False,
            error=str(e),
            is_essential=True,
            execution_time=time.time() - start_t
        )
