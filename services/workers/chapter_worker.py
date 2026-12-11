import time
from typing import Any, Dict, List, Optional
from utils.time_utils import format_seconds
from services.metadata_service import parse_duration_string

def run_chapter_worker(
    segments: List[Dict[str, Any]],
    metadata: Dict[str, Any],
    key_pool: Optional[List[str]] = None,
    is_paid: bool = False,
    raw_analysis: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """
    Worker 4: Chapter & Timeline Worker (Essential with fallback)
    Detects chronological chapters, timeline milestones, and creator repurposing
    (YouTube chapters, viral clips, social posts). Guaranteed fallback ensures chapters
    are always navigable.
    """
    from services.workers import WorkerResult
    start_t = time.time()
    metadata = metadata or {}
    dur_sec = metadata.get("duration_seconds", 0)
    video_title = metadata.get("title", "Video")

    try:
        chapters = []
        timeline = []
        creator_repurposing = {}

        if raw_analysis and isinstance(raw_analysis, dict):
            chapters = raw_analysis.get("chapters", [])
            timeline = raw_analysis.get("timeline", [])
            creator_repurposing = raw_analysis.get("creator_repurposing", {})

        # Guaranteed fallback if AI produced empty or invalid chapters
        if not chapters:
            valid_segs = [s for s in (segments or []) if isinstance(s, dict) and str(s.get("text", "")).strip()]
            if valid_segs:
                max_seg_end = max(
                    (float(s.get("end", float(s.get("start", 0)) + float(s.get("duration", 0)))) for s in valid_segs),
                    default=0.0
                )
                total_sec = dur_sec if dur_sec > 0 else max(int(max_seg_end), 60)
                num_ch = min(8, max(2, min(len(valid_segs), int(total_sec / 300) if total_sec >= 600 else 4)))
                chunk_size = max(1, len(valid_segs) // num_ch)
                chapters = []
                for idx in range(num_ch):
                    start_i = idx * chunk_size
                    if start_i >= len(valid_segs):
                        break
                    end_i = len(valid_segs) if idx == num_ch - 1 else min(len(valid_segs), (idx + 1) * chunk_size)
                    chunk = valid_segs[start_i:end_i]
                    if not chunk:
                        continue
                    s_sec = float(chunk[0].get("start", 0.0))
                    last_seg = chunk[-1]
                    e_sec = float(last_seg.get("end", float(last_seg.get("start", s_sec)) + float(last_seg.get("duration", 0.0))))
                    if e_sec < s_sec:
                        e_sec = s_sec
                    excerpt = " ".join(str(s.get("text", "")).strip() for s in chunk[:2]).strip()
                    short_excerpt = (excerpt[:80] + "...") if len(excerpt) > 80 else excerpt
                    chapters.append({
                        "number": f"{len(chapters) + 1:02d}",
                        "title": f"Section {len(chapters) + 1} ({format_seconds(s_sec)} - {format_seconds(e_sec)})",
                        "start_time": format_seconds(s_sec),
                        "end_time": format_seconds(e_sec),
                        "start_seconds": int(s_sec),
                        "end_seconds": int(e_sec),
                        "summary": short_excerpt or f"Transcript segment from {format_seconds(s_sec)} to {format_seconds(e_sec)}.",
                        "key_points": [],
                        "is_fallback": True
                    })
            else:
                total_sec = dur_sec if dur_sec > 0 else 600
                num_ch = min(8, max(4, int(total_sec / 300)))
                step = total_sec / num_ch
                chapters = []
                for idx in range(num_ch):
                    s_sec = idx * step
                    e_sec = (idx + 1) * step if idx < num_ch - 1 else total_sec
                    chapters.append({
                        "number": f"{idx + 1:02d}",
                        "title": f"Segment {idx + 1} ({format_seconds(s_sec)} - {format_seconds(e_sec)})",
                        "start_time": format_seconds(s_sec),
                        "end_time": format_seconds(e_sec),
                        "start_seconds": int(s_sec),
                        "end_seconds": int(e_sec),
                        "summary": f"Time-indexed section covering {format_seconds(s_sec)} to {format_seconds(e_sec)}.",
                        "key_points": [],
                        "is_fallback": True
                    })

        if not timeline:
            timeline = [
                {
                    "time": ch.get("start_time", "00:00"),
                    "seconds": ch.get("start_seconds", 0),
                    "title": ch.get("title", "Chapter"),
                    "description": ch.get("summary", ""),
                    "type": "key_moment",
                    **({"is_fallback": True} if ch.get("is_fallback") else {})
                }
                for ch in chapters
            ]

        if not creator_repurposing or not isinstance(creator_repurposing, dict):
            raw_ch_lines = [f"{ch.get('start_time', '00:00')} {ch.get('title', '')}" for ch in chapters]
            creator_repurposing = {
                "youtube_chapters_raw": "\n".join(raw_ch_lines)
            }
        elif "youtube_chapters_raw" not in creator_repurposing or not creator_repurposing["youtube_chapters_raw"]:
            raw_ch_lines = [f"{ch.get('start_time', '00:00')} {ch.get('title', '')}" for ch in chapters]
            creator_repurposing["youtube_chapters_raw"] = "\n".join(raw_ch_lines)

        # Clamp all timestamps to <= dur_sec if dur_sec > 0
        if dur_sec > 0:
            for ch in chapters:
                if isinstance(ch, dict):
                    if ch.get("start_seconds", 0) > dur_sec:
                        ch["start_seconds"] = dur_sec
                        ch["start_time"] = format_seconds(dur_sec)

        data = {
            "chapters": chapters,
            "timeline": timeline,
            "creator_repurposing": creator_repurposing
        }

        return WorkerResult(
            module="chapters",
            success=True,
            data=data,
            is_essential=True,
            execution_time=time.time() - start_t
        )

    except Exception as e:
        return WorkerResult(
            module="chapters",
            success=False,
            error=str(e),
            is_essential=True,
            execution_time=time.time() - start_t
        )
