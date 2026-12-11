"""
services/verification_service.py
Automated Citation & Timestamp Grounding Engine (F10), Dynamic Speaker Attribution (F11),
Bloom's Taxonomy Schema Validator & Flashcard Guardrails (F12), and
Nuanced Contradiction Taxonomy Classifier (F13).
"""

import re
from typing import Any, Dict, List, Optional, Set, Tuple
from utils.time_utils import format_seconds, normalize_stem, tokenize_word_boundaries
from services.metadata_service import parse_duration_string

COMMON_STOPWORDS = {
    'the', 'a', 'an', 'is', 'are', 'was', 'were', 'and', 'or', 'in', 'on', 'at', 'to',
    'for', 'of', 'with', 'about', 'by', 'from', 'this', 'that', 'it', 'what', 'when',
    'where', 'who', 'how', 'why', 'can', 'you', 'give', 'me', 'tell', 'show', 'explain',
    'does', 'did', 'video', 'talk', 'we', 'our', 'be', 'as', 'into', 'up', 'down',
    'have', 'has', 'had', 'will', 'would', 'shall', 'should', 'may', 'might', 'must',
    'then', 'so', 'just', 'more', 'some', 'any', 'all', 'such', 'no', 'not', 'only'
}

_COPILOT_ATTRIBUTION_STOPWORDS = {
    "speaker", "speakers", "author", "presenter", "host", "guest", "lecturer", "instructor",
    "creator", "channel", "explained", "explains", "explain", "proved", "proves", "prove",
    "claims", "claimed", "claim", "stated", "states", "state", "mentioned", "mentions",
    "mention", "discussed", "discusses", "discuss", "noted", "notes", "note", "argued",
    "argues", "argue", "suggested", "suggests", "suggest", "talked", "talks", "talk",
    "spoke", "speaks", "speak", "said", "says", "told", "tells", "asked", "asks",
    "showed", "shows", "show", "demonstrated", "demonstrates", "highlighted", "highlights",
    "described", "describes", "people", "person", "thing", "things", "episode", "lecture",
    "podcast", "segment", "section", "clip"
}

DIALOGUE_PATTERNS = [
    re.compile(r'<v\s+([^>]+)>(.*?)(?:</v>|$)', re.IGNORECASE),
    re.compile(r'^(?:>>\s*)?([A-Z][A-Za-z0-9\.\s]{1,35}?):\s*(.*)$'),
    re.compile(r'^\[([A-Z][A-Za-z0-9\.\s]{1,35}?)\]\s*:\s*(.*)$'),
]

ATTRIBUTION_PATTERNS = [
    re.compile(r'\b(?:as|according to|stated by|argued by|said by|quoted by)\s+((?:(?:Dr\.|Prof\.|Mr\.|Ms\.|Mrs\.)\s+)?[A-Z][a-z]+(?:\s+[A-Z][a-z]+){1,3})\b'),
]

BLOOM_CANONICAL_LEVELS = {
    "remember": "Remember",
    "remembering": "Remember",
    "knowledge": "Remember",
    "recall": "Remember",
    
    "understand": "Understand",
    "understanding": "Understand",
    "comprehension": "Understand",
    
    "apply": "Apply",
    "applying": "Apply",
    "application": "Apply",
    
    "analyze": "Analyze",
    "analyzing": "Analyze",
    "analysis": "Analyze",
    
    "evaluate": "Evaluate",
    "evaluating": "Evaluate",
    "evaluation": "Evaluate",
    
    "create": "Create",
    "creating": "Create",
    "synthesis": "Create",
    "design": "Create"
}

OPTION_LETTER_MAP = {
    "a": 0, "b": 1, "c": 2, "d": 3,
    "0": 0, "1": 1, "2": 2, "3": 3
}

PERSPECTIVE_KEYWORDS = {
    "perspective", "viewpoint", "viewpoints", "different views", "divergence",
    "school of thought", "argues that", "believes that", "disagree", "debate",
    "opposing views", "proponents", "critics", "skeptics", "advocates", "camps",
    "author argues", "guest argues", "study", "researchers", "according to",
    "interpretation", "stance", "contend"
}

CONDITIONAL_KEYWORDS = {
    "trade-off", "tradeoff", "conditional", "depends", "depending", "qualif",
    "under certain", "context-dependent", "in contrast to", "on the other hand",
    "scenario", "small scale", "large scale", "low load", "high load", "in memory",
    "at scale", "edge case", "exceptions", "constrained", "boundary condition",
    "domain", "environment", "whereas", "while", "cost vs benefit", "pros and cons"
}

CONDITIONAL_SYNTAX_PATTERNS = [
    "if ", "when ", "unless ", "provided that", "assuming ", "under the condition",
    "for small", "at scale", "in production", "in development", "locally",
    "over the network", "in memory", "with low traffic", "under concurrency",
    "however", "conversely"
]

TEMPORAL_KEYWORDS = {
    "shift", "evolving", "evolution", "later", "earlier", "historically",
    "formerly", "initially", "previously", "over time", "progression",
    "transition", "migrated", "superseded", "outdated", "deprecated",
    "now", "originally", "subsequently", "timeline", "years later",
    "update", "changed", "as of 20", "in 20"
}

TEMPORAL_SYNTAX_PATTERNS = [
    "in the past", "used to be", "initially", "started with", "at first",
    "back in", "formerly", "prior to", "years ago", "before 20", "since 20",
    "as of 20", "now in 20", "recently", "modern", "current state", "future"
]


# =============================================================================
# Helper Utilities
# =============================================================================

def extract_claim_text(claim: Any) -> str:
    """Extract clean string text from polymorphic claim/insight representations."""
    if isinstance(claim, str):
        return claim.strip()
    if not isinstance(claim, dict):
        return str(claim).strip()
    for key in ("statement", "claim", "title", "summary", "text", "description", "takeaway", "insight", "explanation", "point"):
        val = claim.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def tokenize_keywords(text: str) -> List[str]:
    """Tokenize and filter text into meaningful keywords."""
    words = re.findall(r'\b[A-Za-z0-9_]{3,}\b', text.lower())
    return [w for w in words if w not in COMMON_STOPWORDS]


def parse_claim_seconds(claim: Dict[str, Any]) -> Optional[float]:
    """Extract numeric seconds from claim dictionary if present."""
    for key in ("seconds", "start_seconds"):
        val = claim.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return float(val)
    ts = claim.get("timestamp") or claim.get("time") or claim.get("start_time")
    if ts:
        s = parse_duration_string(str(ts))
        return float(s)
    return None


_ABBREV_END_RE = re.compile(
    r'(?:\b(?:dr|prof|mr|ms|mrs|vs|etc|fig|no|inc|ltd|st)|(?:^|\s|\()(?:e\.g|i\.e|u\.s|u\.k))\.$',
    re.IGNORECASE
)
_TIMESTAMP_TAG_RE = re.compile(r'\[(\d{1,2}:\d{2}(?::\d{2})?)\]')
_MARKDOWN_HEADING_RE = re.compile(r'^\s*#{1,6}\s+')
_GREETING_OR_INTRO_RE = re.compile(
    r'^(?:hello|hi|hey|sure|certainly|of course|here(?:\'s| is| are)|below(?:\'s| is| are)|let me|in summary|to summarize|summary|overview|note|conclusion)\b[\s,:!.-]*$',
    re.IGNORECASE
)


def _split_sentences_with_spans(text: str) -> List[Tuple[int, int, str]]:
    """
    Split text into (start_offset, end_offset, sentence_text) preserving original offsets
    and order while avoiding splits inside abbreviations, decimals, or [MM:SS] tags.
    """
    if not text or not isinstance(text, str):
        return []

    spans: List[Tuple[int, int, str]] = []
    pos = 0
    for line in text.splitlines(keepends=True):
        line_len = len(line)
        stripped_line = line.strip()
        if not stripped_line:
            pos += line_len
            continue

        # Leading whitespace offset within line
        leading_ws = len(line) - len(line.lstrip())
        trailing_nl = len(line) - len(line.rstrip('\r\n'))
        line_content_end = line_len - trailing_nl

        # Keep markdown headings as a single span without splitting
        if _MARKDOWN_HEADING_RE.match(line):
            s_start = pos + leading_ws
            s_end = pos + line_content_end
            s_text = text[s_start:s_end].strip()
            if s_text:
                spans.append((s_start, s_end, s_text))
            pos += line_len
            continue

        sent_start = leading_ws
        i = leading_ws
        while i < line_content_end:
            ch = line[i]
            if ch in '.!?':
                # Must be followed by whitespace or end of line content
                j = i + 1
                while j < line_content_end and line[j] in '.!?)"\']':
                    j += 1
                at_end = (j >= line_content_end)
                followed_by_ws = (not at_end and line[j].isspace())
                if at_end or followed_by_ws:
                    prefix = line[sent_start:i + 1]
                    if ch == '.' and _ABBREV_END_RE.search(prefix):
                        i += 1
                        continue
                    s_start = pos + sent_start
                    s_end = pos + j
                    s_text = text[s_start:s_end].strip()
                    if s_text:
                        spans.append((s_start, s_end, s_text))
                    # Advance past whitespace
                    k = j
                    while k < line_content_end and line[k].isspace():
                        k += 1
                    sent_start = k
                    i = k
                    continue
            i += 1

        if sent_start < line_content_end:
            s_start = pos + sent_start
            s_end = pos + line_content_end
            s_text = text[s_start:s_end].strip()
            if s_text:
                spans.append((s_start, s_end, s_text))

        pos += line_len

    return spans


def _build_token_index(text: str) -> Dict[str, Any]:
    """Precompute word-boundary tokens, stems, and adjacent bigrams for a segment."""
    ordered = tokenize_word_boundaries(text)
    ordered_stems = [normalize_stem(t) for t in ordered]
    raw_set = set(ordered)
    stem_set = set(ordered_stems)
    bigrams = {(ordered[k], ordered[k + 1]) for k in range(len(ordered) - 1)}
    stem_bigrams = {(ordered_stems[k], ordered_stems[k + 1]) for k in range(len(ordered_stems) - 1)}
    return {
        "ordered": ordered,
        "ordered_stems": ordered_stems,
        "raw_set": raw_set,
        "stem_set": stem_set,
        "bigrams": bigrams,
        "stem_bigrams": stem_bigrams,
    }


def _count_keyword_overlap(
    words: List[str],
    word_stems: List[str],
    raw_set: Set[str],
    stem_set: Set[str]
) -> int:
    """Count meaningful keywords matched via word boundaries or normalized stems."""
    if not words:
        return 0
    return sum(1 for w, ws in zip(words, word_stems) if w in raw_set or ws in stem_set)


def _has_lexical_overlap(words: List[str], overlap_count: int, s_token: float) -> bool:
    """Enforce minimum lexical overlap guard against accidental single-token hits."""
    if not words:
        return False
    if len(words) >= 2:
        return overlap_count >= 2
    return s_token >= 0.25


def clean_option_text(text: Any) -> str:
    """Strips leading option prefixes like 'A) ', '1. ', '(B)' and whitespace."""
    if not isinstance(text, str):
        text = str(text) if text is not None else ""
    cleaned = text.strip()
    cleaned = re.sub(r'^(?:[A-Da-d0-4][\.\)\:\-]\s*|\([A-Da-d0-4]\)\s*)', '', cleaned)
    return cleaned.strip()


def normalize_bloom_level(level_raw: Any) -> Optional[str]:
    """Normalizes raw cognitive level string to canonical Bloom tier name, or None if invalid."""
    if not level_raw or not isinstance(level_raw, str):
        return None
    cleaned = level_raw.strip().lower()
    return BLOOM_CANONICAL_LEVELS.get(cleaned)


def detect_speaker_from_text(text: str) -> Optional[str]:
    """Detect speaker cues from segment text using regex patterns."""
    if not text:
        return None
    for pattern in DIALOGUE_PATTERNS:
        m = pattern.search(text)
        if m:
            candidate = m.group(1).strip()
            if candidate and len(candidate) <= 35 and candidate.lower() not in ("speaker", "narrator", "music", "applause", "unknown"):
                return candidate
    for pattern in ATTRIBUTION_PATTERNS:
        m = pattern.search(text)
        if m:
            candidate = m.group(1).strip()
            if candidate and len(candidate) <= 35:
                return candidate
    return None


# =============================================================================
# Feature F11: Dynamic Speaker Attribution
# =============================================================================

def attribute_speaker_to_claim(
    claim: Dict[str, Any],
    matched_segment: Optional[Dict[str, Any]],
    channel_author: str = ""
) -> Tuple[str, bool]:
    """
    Dynamically attribute speaker context to a claim or quote.
    Returns: (speaker_name: str, is_verified: bool)
    """
    # Tier 1: In-text dialogue cues in matched segment (e.g. ">> Dr. Carol King:", "[Dr. Vance]:")
    if matched_segment and matched_segment.get("text"):
        detected = detect_speaker_from_text(str(matched_segment["text"]))
        if detected:
            return detected, True

    # Tier 2: Matched segment explicit speaker metadata
    if matched_segment and matched_segment.get("speaker"):
        spk = str(matched_segment["speaker"]).strip()
        if spk and spk.lower() not in ("speaker", "narrator", "unknown", "host", "interviewer", "moderator", ""):
            return spk, True

    # Tier 3: In-text dialogue cues in claim text itself
    claim_text = extract_claim_text(claim)
    detected_in_claim = detect_speaker_from_text(claim_text)
    if detected_in_claim:
        return detected_in_claim, True

    # Tier 4: Existing speaker verification vs channel author
    existing_spk = (claim.get("speaker") or "").strip()
    if existing_spk and existing_spk.lower() not in ("speaker", "narrator", "unknown", ""):
        # If existing speaker matches author, check if author was verified
        if channel_author and existing_spk.lower() == channel_author.strip().lower():
            # Check if segment text mentions author
            if matched_segment and channel_author.lower() in str(matched_segment.get("text", "")).lower():
                return existing_spk, True
            # Blanket author attribution prohibited -> neutralize to "Speaker"
            return "Speaker", False
        return existing_spk, True

    # If matched segment has a speaker role like "Host", return it if not channel author clash
    if matched_segment and matched_segment.get("speaker"):
        spk = str(matched_segment["speaker"]).strip()
        if spk and spk.lower() not in ("speaker", "narrator", "unknown", ""):
            if not channel_author or spk.lower() != channel_author.strip().lower():
                return spk, False

    return "Speaker", False


# =============================================================================
# Feature F10: Automated Citation & Timestamp Grounding Engine
# =============================================================================

def validate_evidence_citations(
    statements: List[Dict[str, Any]],
    transcript_segments: List[Dict[str, Any]],
    max_duration: float = 7200.0,
    channel_author: str = "",
    reject_ungrounded: bool = False,
    is_synthesized_transcript: bool = False
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    Validates statements (claims, insights, takeaways, summary sentences) against transcript segments.
    Uses word-boundary tokenization + lightweight suffix/stem normalization and lexical overlap guard.
    Dual-mode:
      - reject_ungrounded=False: flags ungrounded statements with flagged=True, verified=False, grounding_status="UNGROUNDED" (or "UNVERIFIED_NO_TRANSCRIPT")
      - reject_ungrounded=True: excludes ungrounded statements from the primary output
    Populates:
      seconds, start_seconds, end_seconds, start_timestamp, end_timestamp, timestamp,
      transcript_segment_id, matched_segment_id, transcript_excerpt, source_excerpt,
      confidence_score, verified, flagged, grounding_status, speaker, speaker_verified, verification_note.
    """
    if not statements:
        return [], {
            "total_claims": 0,
            "total_statements": 0,
            "verified_count": 0,
            "rejected_count": 0,
            "high_confidence_count": 0,
            "average_confidence": 1.0,
            "grounding_rate": 1.0,
            "verification_rate": 1.0,
            "claim_verification_rate": 1.0,
            "max_duration_sec": max_duration,
            "is_synthesized_transcript": bool(is_synthesized_transcript)
        }

    # Normalize max_duration
    if max_duration <= 0:
        if transcript_segments:
            max_duration = float(max(
                (float(s.get("start", 0)) + float(s.get("duration", 0)) for s in transcript_segments),
                default=7200.0
            ))
        else:
            max_duration = 7200.0

    segments = transcript_segments or []
    n_segs = len(segments)
    no_real_transcript = bool(is_synthesized_transcript or n_segs == 0)

    # Precompute segment token indices once for O(1) lookup per word
    seg_indices: List[Dict[str, Any]] = []
    if not no_real_transcript:
        for seg in segments:
            seg_indices.append(_build_token_index(str(seg.get("text", ""))))

    grounded_statements: List[Dict[str, Any]] = []
    rejected_statements: List[Dict[str, Any]] = []
    total_conf = 0.0
    high_conf_count = 0
    verified_count = 0

    for idx, raw_stmt in enumerate(statements):
        stmt = dict(raw_stmt) if isinstance(raw_stmt, dict) else {"statement": str(raw_stmt)}
        stmt_text = extract_claim_text(stmt)
        words = tokenize_keywords(stmt_text)
        word_stems = [normalize_stem(w) for w in words]
        hint_sec = parse_claim_seconds(stmt)

        best_score = -1.0
        best_seg_idx = -1
        best_seg = None
        best_overlap = 0
        best_s_token = 0.0

        if not no_real_transcript:
            for i in range(n_segs):
                seg = segments[i]
                s_start = float(seg.get("start", 0.0))
                if s_start > max_duration:
                    continue

                s_idx = seg_indices[i]
                if words:
                    overlap_count = _count_keyword_overlap(words, word_stems, s_idx["raw_set"], s_idx["stem_set"])
                    s_token = overlap_count / len(words)
                else:
                    overlap_count = 0
                    s_token = 0.0

                s_phrase = 0.0
                if len(words) >= 2:
                    for k in range(len(words) - 1):
                        if (words[k], words[k + 1]) in s_idx["bigrams"] or (word_stems[k], word_stems[k + 1]) in s_idx["stem_bigrams"]:
                            s_phrase = 0.20
                            break

                if hint_sec is not None:
                    delta_t = abs(s_start - hint_sec)
                    p_decay = max(0.0, 1.0 - (delta_t / 90.0))
                else:
                    p_decay = 0.5

                score = min(1.0, 0.65 * s_token + 0.20 * s_phrase + 0.15 * p_decay)
                chosen_candidate = seg
                cand_overlap = overlap_count
                cand_s_token = s_token

                # 2-segment window [i, i+1] for cross-segment phrases
                if i + 1 < n_segs and (float(segments[i + 1].get("start", 0.0)) - s_start) <= 25.0:
                    next_seg = segments[i + 1]
                    n_idx = seg_indices[i + 1]
                    win_raw_set = s_idx["raw_set"] | n_idx["raw_set"]
                    win_stem_set = s_idx["stem_set"] | n_idx["stem_set"]

                    if words:
                        win_overlap = _count_keyword_overlap(words, word_stems, win_raw_set, win_stem_set)
                        win_token = win_overlap / len(words)
                        next_overlap = _count_keyword_overlap(words, word_stems, n_idx["raw_set"], n_idx["stem_set"])
                    else:
                        win_overlap = 0
                        win_token = 0.0
                        next_overlap = 0

                    win_phrase = 0.0
                    if len(words) >= 2:
                        cross_bigram = None
                        cross_stem_bigram = None
                        if s_idx["ordered"] and n_idx["ordered"]:
                            cross_bigram = (s_idx["ordered"][-1], n_idx["ordered"][0])
                            cross_stem_bigram = (s_idx["ordered_stems"][-1], n_idx["ordered_stems"][0])
                        for k in range(len(words) - 1):
                            bg = (words[k], words[k + 1])
                            sbg = (word_stems[k], word_stems[k + 1])
                            if (
                                bg in s_idx["bigrams"] or bg in n_idx["bigrams"] or bg == cross_bigram or
                                sbg in s_idx["stem_bigrams"] or sbg in n_idx["stem_bigrams"] or sbg == cross_stem_bigram
                            ):
                                win_phrase = 0.20
                                break

                    win_chosen = next_seg if next_overlap > overlap_count else seg
                    win_start = float(win_chosen.get("start", s_start))

                    if hint_sec is not None:
                        win_delta_t = abs(win_start - hint_sec)
                        win_decay = max(0.0, 1.0 - (win_delta_t / 90.0))
                    else:
                        win_decay = 0.5

                    win_score = min(1.0, 0.65 * win_token + 0.20 * win_phrase + 0.15 * win_decay)
                    if win_score > score:
                        score = win_score
                        chosen_candidate = win_chosen
                        cand_overlap = win_overlap
                        cand_s_token = win_token

                if score > best_score:
                    best_score = score
                    best_seg_idx = i
                    best_seg = chosen_candidate
                    best_overlap = cand_overlap
                    best_s_token = cand_s_token

        # Determine aligned seconds, matched segment, and grounding status
        matched_dur = 0.0
        seg_text = ""
        grounding_status = "UNGROUNDED"

        if no_real_transcript:
            # Synthesized or missing transcript: NEVER mark VERIFIED against placeholders
            is_verified = False
            grounding_status = "UNVERIFIED_NO_TRANSCRIPT"
            if hint_sec is not None:
                matched_start = max(0.0, min(float(hint_sec), float(max_duration)))
                conf = 0.10 if float(hint_sec) > max_duration else 0.0
                if n_segs > 0:
                    best_seg = min(segments, key=lambda s: abs(float(s.get("start", 0.0)) - matched_start))
                    matched_id = best_seg.get("segment_id") or best_seg.get("id") or "seg_near"
                    matched_dur = float(best_seg.get("duration", 0.0))
                    seg_text = best_seg.get("text", "")
                else:
                    best_seg = None
                    matched_id = "seg_fallback"
                    matched_dur = 0.0
                    seg_text = ""
            else:
                matched_start = 0.0
                matched_dur = 0.0
                conf = 0.0
                if n_segs > 0:
                    best_seg = segments[0]
                    matched_id = best_seg.get("segment_id") or best_seg.get("id") or "seg_0"
                    seg_text = best_seg.get("text", "")
                else:
                    best_seg = None
                    matched_id = "seg_fallback"
                    seg_text = ""
        elif hint_sec is not None and float(hint_sec) > max_duration:
            # Out-of-bounds timestamp: do NOT mark verified even if accidental token overlap
            matched_start = max(0.0, float(max_duration))
            matched_dur = 0.0
            matched_id = "seg_0" if n_segs > 0 else "seg_fallback"
            best_seg = segments[0] if n_segs > 0 else None
            seg_text = best_seg.get("text", "") if best_seg else ""
            conf = 0.10
            is_verified = False
            grounding_status = "UNGROUNDED"
        elif best_seg is not None and best_score >= 0.28 and _has_lexical_overlap(words, best_overlap, best_s_token):
            matched_start = float(best_seg.get("start", 0.0))
            matched_dur = float(best_seg.get("duration", 0.0))
            matched_id = best_seg.get("segment_id") or best_seg.get("id") or f"seg_{best_seg_idx}"
            conf = best_score
            is_verified = True
            grounding_status = "VERIFIED"
            seg_text = best_seg.get("text", "")
        elif hint_sec is not None and 0 <= float(hint_sec) <= max_duration:
            # In-bounds timestamp but insufficient transcript keyword overlap
            matched_start = max(0.0, min(float(hint_sec), float(max_duration)))
            conf = 0.30
            is_verified = False
            grounding_status = "UNGROUNDED"
            best_seg = min(segments, key=lambda s: abs(float(s.get("start", 0.0)) - matched_start))
            matched_id = best_seg.get("segment_id") or best_seg.get("id") or "seg_near"
            matched_dur = float(best_seg.get("duration", 15.0))
            seg_text = best_seg.get("text", "")
        else:
            # Ungrounded statement (no valid hint and insufficient overlap/score)
            matched_start = 0.0
            matched_dur = 0.0
            matched_id = "seg_0" if n_segs > 0 else "seg_fallback"
            best_seg = segments[0] if n_segs > 0 else None
            seg_text = best_seg.get("text", "") if best_seg else ""
            conf = 0.30
            is_verified = False
            grounding_status = "UNGROUNDED"

        clamped_sec = max(0.0, min(float(matched_start), float(max_duration)))
        end_sec = max(clamped_sec, min(float(max_duration), clamped_sec + max(0.0, matched_dur)))
        formatted_ts = format_seconds(clamped_sec)
        end_ts = format_seconds(end_sec)

        # Dynamic speaker attribution
        speaker, spk_verified = attribute_speaker_to_claim(stmt, best_seg, channel_author=channel_author)

        stmt["seconds"] = round(clamped_sec, 2)
        stmt["start_seconds"] = round(clamped_sec, 2)
        stmt["end_seconds"] = round(end_sec, 2)
        stmt["start_timestamp"] = formatted_ts
        stmt["end_timestamp"] = end_ts
        stmt["timestamp"] = formatted_ts
        stmt["transcript_segment_id"] = matched_id
        stmt["matched_segment_id"] = matched_id
        stmt["transcript_excerpt"] = seg_text
        stmt["source_excerpt"] = seg_text
        stmt["confidence_score"] = round(conf, 3)
        stmt["verified"] = is_verified
        stmt["flagged"] = not is_verified
        stmt["grounding_status"] = grounding_status
        stmt["speaker"] = speaker
        stmt["speaker_verified"] = spk_verified
        if is_verified:
            stmt["verification_note"] = f"Evidence verified at {formatted_ts} (evidence score: {int(conf * 100)}%)"
        elif grounding_status == "UNVERIFIED_NO_TRANSCRIPT":
            stmt["verification_note"] = "Transcript unavailable or synthesized; statement cannot be verified against spoken evidence"
        else:
            stmt["verification_note"] = f"Statement lacks matching transcript reference; ungrounded at {formatted_ts}"

        total_conf += conf
        if conf >= 0.70:
            high_conf_count += 1
        if is_verified:
            verified_count += 1

        if reject_ungrounded and not is_verified:
            rejected_statements.append(stmt)
        else:
            grounded_statements.append(stmt)

    total_count = len(statements)
    stats = {
        "total_claims": len(grounded_statements),
        "total_statements": total_count,
        "verified_count": verified_count,
        "rejected_count": len(rejected_statements),
        "high_confidence_count": high_conf_count,
        "average_confidence": round(total_conf / max(1, total_count), 3),
        "grounding_rate": round(verified_count / max(1, total_count), 3),
        "verification_rate": round(verified_count / max(1, total_count), 3),
        "claim_verification_rate": round(verified_count / max(1, total_count), 3),
        "max_duration_sec": max_duration,
        "is_synthesized_transcript": bool(is_synthesized_transcript)
    }

    return grounded_statements, stats


def verify_grounded_insights(
    insights: List[Dict[str, Any]],
    transcript_segments: List[Dict[str, Any]],
    max_duration: float = 7200.0,
    channel_author: str = "",
    reject_ungrounded: bool = False,
    is_synthesized_transcript: bool = False
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    Grounds high-leverage insights against transcript segments.
    Assigns segment IDs, duration-bounded start/end timestamps, and source excerpts.
    """
    return validate_evidence_citations(
        statements=insights,
        transcript_segments=transcript_segments,
        max_duration=float(max_duration),
        channel_author=channel_author,
        reject_ungrounded=reject_ungrounded,
        is_synthesized_transcript=is_synthesized_transcript
    )


def verify_summary_evidence(
    summary_text: str,
    transcript_segments: List[Dict[str, Any]],
    max_duration: float = 7200.0,
    reject_ungrounded: bool = False,
    is_synthesized_transcript: bool = False
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    Splits executive summary text into sentences (preserving order), validates each sentence
    against transcript segments via validate_evidence_citations, and returns
    (summary_evidence_items, summary_stats).
    When reject_ungrounded=True, ungrounded sentences are excluded from
    summary_stats["verified_summary_text"] and listed in summary_stats["withheld_statements"].
    """
    if not isinstance(summary_text, str) or not summary_text.strip():
        return [], {
            "total_sentences": 0,
            "verified_count": 0,
            "ungrounded_count": 0,
            "rejected_count": 0,
            "grounding_rate": 0.0,
            "average_confidence": 0.0,
            "verified_summary_text": "",
            "withheld_statements": [],
            "max_duration_sec": max_duration,
            "is_synthesized_transcript": bool(is_synthesized_transcript),
        }

    sentence_spans = _split_sentences_with_spans(summary_text)
    candidate_items: List[Dict[str, Any]] = []
    for idx, (_, _, raw_sent) in enumerate(sentence_spans):
        cleaned = re.sub(r'^(?:[-*•]\s+|\d+\.\s+)', '', raw_sent).strip()
        if not cleaned or len(cleaned) < 2:
            continue
        item: Dict[str, Any] = {
            "statement": cleaned,
            "sentence": cleaned,
            "sentence_index": idx,
        }
        ts_match = _TIMESTAMP_TAG_RE.search(cleaned)
        if ts_match:
            item["timestamp"] = ts_match.group(1)
            item["seconds"] = float(parse_duration_string(ts_match.group(1)))
        candidate_items.append(item)

    if not candidate_items:
        return [], {
            "total_sentences": 0,
            "verified_count": 0,
            "ungrounded_count": 0,
            "rejected_count": 0,
            "grounding_rate": 0.0,
            "average_confidence": 0.0,
            "verified_summary_text": "",
            "withheld_statements": [],
            "max_duration_sec": max_duration,
            "is_synthesized_transcript": bool(is_synthesized_transcript),
        }

    all_items, base_stats = validate_evidence_citations(
        statements=candidate_items,
        transcript_segments=transcript_segments,
        max_duration=float(max_duration),
        reject_ungrounded=False,
        is_synthesized_transcript=is_synthesized_transcript,
    )

    verified_items = [it for it in all_items if it.get("verified")]
    ungrounded_items = [it for it in all_items if not it.get("verified")]
    withheld_list = [it.get("statement", "") for it in ungrounded_items]

    if reject_ungrounded:
        returned_items = verified_items
        verified_summary_text = " ".join(it.get("statement", "") for it in verified_items).strip()
        returned_withheld = withheld_list
        rejected_count = len(ungrounded_items)
    else:
        returned_items = all_items
        verified_summary_text = summary_text.strip()
        returned_withheld = []
        rejected_count = 0

    total_sentences = len(all_items)
    verified_count = len(verified_items)

    summary_stats = {
        "total_sentences": total_sentences,
        "verified_count": verified_count,
        "ungrounded_count": len(ungrounded_items),
        "rejected_count": rejected_count,
        "grounding_rate": round(verified_count / max(1, total_sentences), 3),
        "average_confidence": base_stats.get("average_confidence", 0.0),
        "verified_summary_text": verified_summary_text,
        "withheld_statements": returned_withheld,
        "max_duration_sec": base_stats.get("max_duration_sec", max_duration),
        "is_synthesized_transcript": bool(is_synthesized_transcript),
    }

    return returned_items, summary_stats


def _find_citing_context(
    answer_text: str,
    sentence_spans: List[Tuple[int, int, str]],
    match_start: int,
    match_end: int
) -> Tuple[str, Optional[Tuple[int, int, str]]]:
    """
    Locate the surrounding sentence (or clause if multiple citations share a sentence)
    for a citation match at [match_start, match_end].
    """
    containing_span = None
    for span in sentence_spans:
        if span[0] <= match_start <= span[1]:
            containing_span = span
            break

    if containing_span is None:
        win_start = max(0, match_start - 120)
        win_end = min(len(answer_text), match_end + 120)
        return answer_text[win_start:win_end].strip(), None

    s_start, s_end, s_text = containing_span
    citations_in_sent = list(_TIMESTAMP_TAG_RE.finditer(s_text))
    if len(citations_in_sent) <= 1:
        return s_text, containing_span

    # Multiple citations in one sentence: narrow to clause around match if substantive
    rel_pos = match_start - s_start
    clause_breaks = [m.start() for m in re.finditer(r'[;,]|\b(?:while|whereas|but|however)\b', s_text, re.IGNORECASE)]
    left = 0
    right = len(s_text)
    for bp in clause_breaks:
        if bp < rel_pos:
            left = max(left, bp + 1)
        elif bp > rel_pos:
            right = min(right, bp)
            break
    clause = s_text[left:right].strip(" ,;")
    clause_no_ts = _TIMESTAMP_TAG_RE.sub("", clause)
    if len(tokenize_keywords(clause_no_ts)) >= 2:
        return clause, containing_span
    return s_text, containing_span


def _is_substantive_uncited_sentence(sentence_text: str) -> bool:
    """Return True if a sentence without citations makes a substantive claim."""
    if not sentence_text:
        return False
    stripped = sentence_text.strip()
    if not stripped:
        return False
    # Exclude markdown headings and list/section introducers ending with ':'
    if _MARKDOWN_HEADING_RE.match(stripped):
        return False
    if stripped.endswith(":"):
        return False
    cleaned = re.sub(r'^(?:[-*•]\s+|\d+\.\s+)', '', stripped).strip()
    cleaned_no_md = re.sub(r'[*_`]+', '', cleaned).strip()
    if not cleaned_no_md or _GREETING_OR_INTRO_RE.match(cleaned_no_md):
        return False
    # Substantive if it has >= 3 meaningful keywords or >= 5 words
    kw = tokenize_keywords(cleaned_no_md)
    all_words = tokenize_word_boundaries(cleaned_no_md)
    return len(kw) >= 3 or (len(kw) >= 2 and len(all_words) >= 5)


def ground_copilot_response(
    answer_text: str,
    transcript_segments: List[Dict[str, Any]],
    max_duration: float = 7200.0,
    reject_ungrounded: bool = False,
    is_synthesized_transcript: bool = False
) -> Tuple[str, List[Dict[str, Any]], Dict[str, Any]]:
    """
    Parses timestamp citations in Copilot answers (e.g. [MM:SS] or [HH:MM:SS]),
    validates timestamps against video duration, checks content alignment against
    matched transcript segments (with 1-segment tolerance window), detects uncited
    substantive sentences, and returns (answer_text, citations, grounding_summary).
    """
    if not isinstance(answer_text, str):
        answer_text = str(answer_text or "")

    max_duration = float(max_duration) if max_duration and max_duration > 0 else 7200.0
    segments = transcript_segments or []
    no_real_transcript = bool(is_synthesized_transcript or len(segments) == 0)

    # Precompute token indices for real segments
    seg_indices: List[Dict[str, Any]] = []
    if not no_real_transcript:
        for seg in segments:
            seg_indices.append(_build_token_index(str(seg.get("text", ""))))

    sentence_spans = _split_sentences_with_spans(answer_text)
    matches = list(_TIMESTAMP_TAG_RE.finditer(answer_text))

    citations: List[Dict[str, Any]] = []
    cited_span_starts: Set[int] = set()
    invalid_citing_spans: Set[int] = set()
    annotations_to_apply: List[Tuple[int, int, str]] = []
    withheld_claims: List[str] = []

    for match in matches:
        time_str = match.group(1)
        sec = parse_duration_string(time_str)
        is_in_bounds = 0 <= sec <= max_duration

        citing_text, containing_span = _find_citing_context(
            answer_text, sentence_spans, match.start(), match.end()
        )
        if containing_span is not None:
            cited_span_starts.add(containing_span[0])

        matched_seg = None
        matched_idx = None
        matched_id = None
        excerpt = ""
        evidence_match_score = 0.0
        error_msg = None

        if not is_in_bounds:
            is_valid = False
            grounding_status = "INVALID_TIMESTAMP"
            error_msg = f"Timestamp {time_str} ({sec}s) exceeds video duration ({int(max_duration)}s)"
        elif no_real_transcript:
            is_valid = False
            grounding_status = "UNVERIFIED_NO_TRANSCRIPT"
            error_msg = "Transcript unavailable or synthesized; cannot verify citation against spoken evidence"
            if segments:
                # Provide nearest synthetic/placeholder reference for display without marking valid
                matched_seg = min(segments, key=lambda s: abs(float(s.get("start", 0.0)) - sec))
                matched_idx = segments.index(matched_seg)
                matched_id = matched_seg.get("segment_id") or matched_seg.get("id") or f"seg_{matched_idx}"
                excerpt = matched_seg.get("text", "")
        else:
            # Match segment: prioritize exact segment start, or half-open interval start <= sec < end (<= end for last segment)
            for idx_s, s in enumerate(segments):
                if float(s.get("start", 0.0)) == float(sec):
                    matched_idx = idx_s
                    matched_seg = s
                    break

            if matched_seg is None:
                for idx_s, s in enumerate(segments):
                    s_start = float(s.get("start", 0.0))
                    s_end = float(s.get("end", s_start + float(s.get("duration", 0.0))))
                    is_last = (idx_s == len(segments) - 1)
                    if (s_start <= sec <= s_end) if is_last else (s_start <= sec < s_end):
                        matched_idx = idx_s
                        matched_seg = s
                        break

            if matched_seg is None:
                matched_idx = min(range(len(segments)), key=lambda i: abs(float(segments[i].get("start", 0.0)) - sec))
                matched_seg = segments[matched_idx]

            matched_id = matched_seg.get("segment_id") or matched_seg.get("id") or f"seg_{matched_idx}"
            excerpt = matched_seg.get("text", "")

            # Content alignment check against matched segment + 1-segment tolerance window
            citing_no_ts = _TIMESTAMP_TAG_RE.sub("", citing_text)
            citing_keywords = tokenize_keywords(citing_no_ts)
            citing_stems = [normalize_stem(w) for w in citing_keywords]
            substantive_citing = [w for w in citing_keywords if w not in _COPILOT_ATTRIBUTION_STOPWORDS]
            substantive_stems = [normalize_stem(w) for w in substantive_citing]

            win_raw: Set[str] = set()
            win_stem: Set[str] = set()
            for w_idx in (matched_idx - 1, matched_idx, matched_idx + 1):
                if 0 <= w_idx < len(segments):
                    win_raw |= seg_indices[w_idx]["raw_set"]
                    win_stem |= seg_indices[w_idx]["stem_set"]

            if citing_keywords:
                m_idx_info = seg_indices[matched_idx]
                matched_overlap = _count_keyword_overlap(
                    citing_keywords, citing_stems, m_idx_info["raw_set"], m_idx_info["stem_set"]
                )
                window_overlap = _count_keyword_overlap(
                    citing_keywords, citing_stems, win_raw, win_stem
                )
                substantive_overlap = (
                    _count_keyword_overlap(substantive_citing, substantive_stems, win_raw, win_stem)
                    if substantive_citing
                    else 0
                )
                evidence_match_score = round(
                    max(matched_overlap, window_overlap) / len(citing_keywords), 3
                )
            else:
                window_overlap = 0
                substantive_overlap = 0
                evidence_match_score = 0.0

            if (len(citing_keywords) >= 1 and window_overlap == 0) or (
                len(substantive_citing) >= 1 and substantive_overlap == 0
            ):
                is_valid = False
                grounding_status = "MISMATCHED_EVIDENCE"
                error_msg = "Transcript excerpt at timestamp does not support cited statement"
            else:
                is_valid = True
                grounding_status = "VERIFIED"

        citation = {
            "citation_text": match.group(0),
            "timestamp": time_str,
            "seconds": float(sec),
            "valid": is_valid,
            "flagged": not is_valid,
            "grounding_status": grounding_status,
            "transcript_segment_id": matched_id,
            "matched_segment_id": matched_id,
            "transcript_excerpt": excerpt,
            "source_excerpt": excerpt,
            "citing_sentence": citing_text,
            "evidence_match_score": round(float(evidence_match_score), 3)
        }
        if error_msg:
            citation["error"] = error_msg
        citations.append(citation)

        if not is_valid:
            if containing_span is not None:
                invalid_citing_spans.add(containing_span[0])
            if reject_ungrounded:
                annotations_to_apply.append(
                    (match.start(), match.end(), f"{match.group(0)} [⚠ Unverified Timestamp/Evidence]")
                )
                if citing_text and citing_text not in withheld_claims:
                    withheld_claims.append(citing_text)

    # Evaluate substantive uncited sentences
    ungrounded_sentences: List[str] = []
    ungrounded_span_starts: Set[int] = set()
    for s_start, s_end, s_text in sentence_spans:
        if s_start in cited_span_starts:
            continue
        if _is_substantive_uncited_sentence(s_text):
            ungrounded_sentences.append(s_text)
            ungrounded_span_starts.add(s_start)

    total_citations = len(citations)
    valid_citations = sum(1 for c in citations if c.get("valid"))
    invalid_citations = total_citations - valid_citations
    mismatched_citations = sum(1 for c in citations if c.get("grounding_status") == "MISMATCHED_EVIDENCE")
    ungrounded_sentences_count = len(ungrounded_sentences)

    if no_real_transcript and (total_citations > 0 or ungrounded_sentences_count > 0 or answer_text.strip()):
        grounding_confidence = 0.0
        summary_status = "UNVERIFIED_NO_TRANSCRIPT"
    elif total_citations == 0:
        if ungrounded_sentences_count > 0:
            grounding_confidence = 0.0
            summary_status = "UNGROUNDED"
        elif answer_text.strip() and segments and len(tokenize_word_boundaries(answer_text)) >= 3:
            ungrounded_sentences.append(answer_text.strip())
            ungrounded_sentences_count = 1
            grounding_confidence = 0.0
            summary_status = "UNGROUNDED"
        else:
            grounding_confidence = 1.0 if not answer_text.strip() else 0.0
            summary_status = "VERIFIED" if not answer_text.strip() else "UNGROUNDED"
    else:
        denom = total_citations + ungrounded_sentences_count
        grounding_confidence = round(valid_citations / max(1, denom), 2)
        if valid_citations == 0:
            summary_status = "UNGROUNDED"
        elif valid_citations == total_citations and ungrounded_sentences_count == 0:
            summary_status = "VERIFIED"
        else:
            summary_status = "PARTIALLY_GROUNDED"

    returned_text = answer_text
    if reject_ungrounded:
        # Remove substantive uncited sentences from returned_text and record in withheld_claims
        for us in ungrounded_sentences:
            if us not in withheld_claims:
                withheld_claims.append(us)

        if ungrounded_span_starts or annotations_to_apply:
            # Build updated text preserving headings and valid/annotated sentences
            kept_spans: List[str] = []
            # First apply citation annotations in reverse offset order on a working copy
            # only if we are keeping sentence spans; easier to transform per span!
            for s_start, s_end, s_text in sentence_spans:
                if s_start in ungrounded_span_starts:
                    continue
                span_text = s_text
                # Apply any citation annotations inside [s_start, s_end]
                span_annots = [
                    (a_s - s_start, a_e - s_start, rep)
                    for a_s, a_e, rep in annotations_to_apply
                    if s_start <= a_s and a_e <= s_end
                ]
                for rel_s, rel_e, rep in sorted(span_annots, key=lambda x: x[0], reverse=True):
                    span_text = span_text[:rel_s] + rep + span_text[rel_e:]
                kept_spans.append((s_start, span_text))

            if kept_spans:
                # Reconstruct preserving paragraph/newline structure where spans appeared
                rebuilt_parts: List[str] = []
                for idx_k, (orig_start, piece) in enumerate(kept_spans):
                    if idx_k == 0:
                        rebuilt_parts.append(piece)
                    else:
                        prev_orig_start = kept_spans[idx_k - 1][0]
                        between = answer_text[prev_orig_start:orig_start]
                        sep = "\n" if "\n" in between else " "
                        rebuilt_parts.append(sep + piece)
                returned_text = "".join(rebuilt_parts).strip()
            else:
                returned_text = "No transcript-verified claims could be confirmed for this response."

    grounding_summary = {
        "total_citations": total_citations,
        "valid_citations": valid_citations,
        "invalid_citations": invalid_citations,
        "mismatched_citations": mismatched_citations,
        "ungrounded_sentences_count": ungrounded_sentences_count,
        "ungrounded_sentences": ungrounded_sentences,
        "grounding_confidence": grounding_confidence,
        "grounding_status": summary_status,
        "max_duration_sec": max_duration,
        "withheld_claims": withheld_claims,
        "is_synthesized_transcript": bool(is_synthesized_transcript),
    }

    return returned_text, citations, grounding_summary


def verify_grounded_claims(
    claims: List[Dict[str, Any]],
    transcript_segments: List[Dict[str, Any]],
    max_duration: int = 7200,
    channel_author: str = "",
    reject_ungrounded: bool = False,
    is_synthesized_transcript: bool = False
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """
    Feature F10: Automated Citation & Timestamp Grounding Engine.
    Feature F11: Dynamic Speaker Attribution.
    Guarantees 100% of claims link to valid transcript segments within 0 <= seconds <= max_duration.
    Supports reject_ungrounded mode to exclude unverified statements.
    """
    return validate_evidence_citations(
        statements=claims,
        transcript_segments=transcript_segments,
        max_duration=float(max_duration),
        channel_author=channel_author,
        reject_ungrounded=reject_ungrounded,
        is_synthesized_transcript=is_synthesized_transcript
    )


# =============================================================================
# Feature F12: Bloom's Taxonomy Schema Validator & Flashcard Guardrails
# =============================================================================

def validate_bloom_quiz(quiz_items: Optional[List[Dict[str, Any]]]) -> Tuple[List[Dict[str, Any]], bool]:
    """
    Feature F12: Validates and normalizes quiz questions against Bloom's Taxonomy schema.
    Returns:
        (validated_items, all_valid): tuple of valid items and boolean indicating
        if all input items conformed without any being filtered out.
    """
    if not quiz_items or not isinstance(quiz_items, list):
        return [], False

    validated = []
    all_valid = True

    for item in quiz_items:
        if not isinstance(item, dict):
            all_valid = False
            continue

        # 1. Question stem validation (> 5 chars, non-empty stripped string)
        question = item.get("question")
        if not isinstance(question, str) or len(question.strip()) <= 5:
            all_valid = False
            continue
        cleaned_question = question.strip()

        # 2. Options validation (must be a list of exactly 4 non-empty distinct options)
        options = item.get("options")
        if not isinstance(options, list) or len(options) != 4:
            all_valid = False
            continue

        cleaned_options = [clean_option_text(opt) for opt in options]
        if any(len(opt) == 0 for opt in cleaned_options):
            all_valid = False
            continue

        # Distinct options check (case-insensitive deduplication)
        unique_options = {opt.lower() for opt in cleaned_options}
        if len(unique_options) != 4:
            all_valid = False
            continue

        # 3. Correct index coercion and validation (0 <= correct_index <= 3)
        raw_corr = item.get("correct_index")
        corr_idx = None

        if isinstance(raw_corr, int):
            corr_idx = raw_corr
        elif isinstance(raw_corr, str):
            c_str = raw_corr.strip().lower()
            if c_str in OPTION_LETTER_MAP:
                corr_idx = OPTION_LETTER_MAP[c_str]
            else:
                for o_idx, opt in enumerate(cleaned_options):
                    if opt.lower() == c_str:
                        corr_idx = o_idx
                        break
        elif "correct_answer" in item and isinstance(item["correct_answer"], str):
            c_str = item["correct_answer"].strip().lower()
            for o_idx, opt in enumerate(cleaned_options):
                if opt.lower() == c_str:
                    corr_idx = o_idx
                    break

        if corr_idx is None or not (0 <= corr_idx <= 3):
            all_valid = False
            continue

        # 4. Cognitive depth tier validation (must map to valid Bloom level)
        raw_level = item.get("bloom_level")
        canonical_level = normalize_bloom_level(raw_level)
        if not canonical_level:
            all_valid = False
            continue

        # 5. Explanation / grounding preservation
        explanation = item.get("explanation")
        if explanation is not None and not isinstance(explanation, str):
            explanation = str(explanation)
        elif explanation is None:
            explanation = f"Correct answer is: {cleaned_options[corr_idx]}."

        cleaned_item = {
            "question": cleaned_question,
            "options": cleaned_options,
            "correct_index": corr_idx,
            "bloom_level": canonical_level,
            "explanation": explanation
        }
        if "timestamp" in item:
            cleaned_item["timestamp"] = str(item["timestamp"])
        if "seconds" in item:
            try:
                cleaned_item["seconds"] = int(item["seconds"])
            except (ValueError, TypeError):
                pass

        validated.append(cleaned_item)

    if len(validated) != len(quiz_items) or len(validated) == 0:
        all_valid = False

    return validated, all_valid


def validate_flashcards(flashcard_items: Optional[List[Dict[str, Any]]]) -> Tuple[List[Dict[str, Any]], bool]:
    """
    Validates flashcard items ensuring non-empty front, back, distinctness, and concept tagging.
    Returns:
        (validated_cards, all_valid)
    """
    if not flashcard_items or not isinstance(flashcard_items, list):
        return [], False

    validated = []
    all_valid = True

    for card in flashcard_items:
        if not isinstance(card, dict):
            all_valid = False
            continue

        front = card.get("front") or card.get("question") or card.get("term")
        back = card.get("back") or card.get("answer") or card.get("definition")

        if not isinstance(front, str) or not isinstance(back, str):
            all_valid = False
            continue

        front_clean = front.strip()
        back_clean = back.strip()

        if len(front_clean) < 2 or len(back_clean) < 2:
            all_valid = False
            continue

        # Front and back must be distinct
        if front_clean.lower() == back_clean.lower():
            all_valid = False
            continue

        concept = card.get("concept") or card.get("topic") or "Core Concept"
        if not isinstance(concept, str) or not concept.strip():
            concept = "Core Concept"

        cleaned_card = {
            "front": front_clean,
            "back": back_clean,
            "concept": concept.strip()
        }
        if "timestamp" in card:
            cleaned_card["timestamp"] = str(card["timestamp"])
        if "seconds" in card:
            try:
                cleaned_card["seconds"] = int(card["seconds"])
            except (ValueError, TypeError):
                pass
        if "bloom_level" in card:
            norm_b = normalize_bloom_level(card["bloom_level"])
            if norm_b:
                cleaned_card["bloom_level"] = norm_b

        validated.append(cleaned_card)

    if len(validated) != len(flashcard_items) or len(validated) == 0:
        all_valid = False

    return validated, all_valid


# =============================================================================
# Feature F13: Nuanced Contradiction Taxonomy Classifier
# =============================================================================

def _enrich_contradiction_statement(
    raw_stmt: Any,
    text_val: str,
    grounded_res: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """Return a dict representation of statement_a/statement_b enriched with grounding fields."""
    stmt_dict = dict(raw_stmt) if isinstance(raw_stmt, dict) else {"text": text_val}
    if "text" not in stmt_dict and text_val:
        stmt_dict["text"] = text_val

    if grounded_res is not None:
        for field in (
            "seconds", "start_seconds", "end_seconds", "timestamp",
            "transcript_segment_id", "matched_segment_id",
            "transcript_excerpt", "source_excerpt",
            "confidence_score", "verified", "flagged", "grounding_status"
        ):
            stmt_dict[field] = grounded_res.get(field)
    else:
        hint_sec = parse_claim_seconds(stmt_dict)
        sec_val = round(max(0.0, float(hint_sec)), 2) if hint_sec is not None else 0.0
        ts_val = stmt_dict.get("timestamp") or format_seconds(sec_val)
        stmt_dict.setdefault("seconds", sec_val)
        stmt_dict.setdefault("start_seconds", sec_val)
        stmt_dict.setdefault("end_seconds", sec_val)
        stmt_dict.setdefault("timestamp", ts_val)
        stmt_dict["transcript_segment_id"] = None
        stmt_dict["matched_segment_id"] = None
        stmt_dict["transcript_excerpt"] = ""
        stmt_dict["source_excerpt"] = ""
        stmt_dict["confidence_score"] = 0.0
        stmt_dict["verified"] = False
        stmt_dict["flagged"] = True
        stmt_dict["grounding_status"] = "UNVERIFIED_NO_TRANSCRIPT"
    return stmt_dict


def classify_contradictions(
    contradictions: List[Dict[str, Any]],
    transcript_segments: Optional[List[Dict[str, Any]]] = None,
    max_duration: float = 7200.0,
    reject_ungrounded: bool = False,
    is_synthesized_transcript: bool = False
) -> List[Dict[str, Any]]:
    """
    Feature F13: Classify detected contradictions into nuanced taxonomy categories:
    - DIRECT_CONTRADICTION
    - TEMPORAL_EVOLUTION
    - CONDITIONAL_QUALIFICATION
    - PERSPECTIVE_DIVERGENCE
    Enriches each item with 'classification', 'type', 'confidence', 'rationale', 'is_logical_conflict',
    plus transcript grounding on both 'statement_a' and 'statement_b' and top-level
    'verified', 'flagged', and 'grounding_status'.
    When reject_ungrounded=True, excludes contradictions where not verified.
    """
    if not contradictions or not isinstance(contradictions, list):
        return []

    classified_results = []
    segments = transcript_segments or []
    validate_against_transcript = (transcript_segments is not None) or is_synthesized_transcript

    # Batch-validate all statement_a and statement_b when transcript_segments is provided
    grounded_pairs: Optional[List[Tuple[Dict[str, Any], Dict[str, Any]]]] = None
    if validate_against_transcript:
        batch_inputs: List[Dict[str, Any]] = []
        valid_items_indices: List[int] = []
        for idx, item in enumerate(contradictions):
            if not isinstance(item, dict):
                continue
            sa = item.get("statement_a", {})
            sb = item.get("statement_b", {})
            ta = str(sa.get("text", "") if isinstance(sa, dict) else sa).strip()
            tb = str(sb.get("text", "") if isinstance(sb, dict) else sb).strip()
            pa = dict(sa) if isinstance(sa, dict) else {"text": ta}
            pb = dict(sb) if isinstance(sb, dict) else {"text": tb}
            pa["statement"] = ta
            pb["statement"] = tb
            batch_inputs.append(pa)
            batch_inputs.append(pb)
            valid_items_indices.append(idx)

        if batch_inputs:
            validated_flat, _ = validate_evidence_citations(
                statements=batch_inputs,
                transcript_segments=segments,
                max_duration=float(max_duration),
                reject_ungrounded=False,
                is_synthesized_transcript=is_synthesized_transcript,
            )
            grounded_pairs_map = {}
            for pair_i, orig_idx in enumerate(valid_items_indices):
                grounded_pairs_map[orig_idx] = (
                    validated_flat[2 * pair_i],
                    validated_flat[2 * pair_i + 1],
                )
        else:
            grounded_pairs_map = {}
    else:
        grounded_pairs_map = {}

    for idx, item in enumerate(contradictions):
        if not isinstance(item, dict):
            continue

        c = dict(item)
        topic = str(c.get("topic", "Dialectic Tension"))
        nuance = str(c.get("nuance", "")).strip()
        lower_nuance = nuance.lower()

        stmt_a = c.get("statement_a", {})
        stmt_b = c.get("statement_b", {})
        text_a = str(stmt_a.get("text", "") if isinstance(stmt_a, dict) else stmt_a).strip()
        text_b = str(stmt_b.get("text", "") if isinstance(stmt_b, dict) else stmt_b).strip()
        speaker_a = stmt_a.get("speaker") if isinstance(stmt_a, dict) else None
        speaker_b = stmt_b.get("speaker") if isinstance(stmt_b, dict) else None

        combined_text = f"{text_a} {text_b}".lower()

        # Check surrounding transcript text if available
        context_snippets = []
        if segments and not is_synthesized_transcript:
            for s in [stmt_a, stmt_b]:
                if isinstance(s, dict):
                    sec = parse_claim_seconds(s)
                    if sec is not None:
                        for seg in segments:
                            start = float(seg.get("start", 0))
                            dur = float(seg.get("duration", 0))
                            if start <= float(sec) <= (start + dur + 5):
                                context_snippets.append(str(seg.get("text", "")).lower())
        transcript_context = " ".join(context_snippets)

        classification = "DIRECT_CONTRADICTION"
        confidence = 0.70
        rationale = "Direct incompatible assertions without qualifying condition or temporal shift."

        # Rule 1: Nuance keywords analysis (highest semantic authority from analysis model)
        if any(kw in lower_nuance for kw in CONDITIONAL_KEYWORDS):
            classification = "CONDITIONAL_QUALIFICATION"
            confidence = 0.92
            matched_kws = [kw for kw in CONDITIONAL_KEYWORDS if kw in lower_nuance]
            rationale = f"Conditional qualification based on domain/operational trade-off (markers: {', '.join(matched_kws[:3])})."
        elif any(kw in lower_nuance for kw in TEMPORAL_KEYWORDS):
            classification = "TEMPORAL_EVOLUTION"
            confidence = 0.90
            matched_kws = [kw for kw in TEMPORAL_KEYWORDS if kw in lower_nuance]
            rationale = f"Temporal evolution or historical progression over time (markers: {', '.join(matched_kws[:3])})."
        elif any(kw in lower_nuance for kw in PERSPECTIVE_KEYWORDS):
            classification = "PERSPECTIVE_DIVERGENCE"
            confidence = 0.88
            matched_kws = [kw for kw in PERSPECTIVE_KEYWORDS if kw in lower_nuance]
            rationale = f"Contrasting perspectives, studies, or schools of thought identified in nuance."

        # Rule 2: Speaker divergence
        elif (
            speaker_a and speaker_b and
            str(speaker_a).strip().lower() != str(speaker_b).strip().lower() and
            str(speaker_a).strip().lower() not in ("speaker", "narrator", "unknown") and
            str(speaker_b).strip().lower() not in ("speaker", "narrator", "unknown")
        ):
            classification = "PERSPECTIVE_DIVERGENCE"
            confidence = 0.95
            rationale = f"Perspective divergence between '{speaker_a}' and '{speaker_b}'."

        # Rule 3: Syntactic patterns in statement text or surrounding transcript
        elif any(p in combined_text for p in CONDITIONAL_SYNTAX_PATTERNS) or any(p in transcript_context for p in CONDITIONAL_SYNTAX_PATTERNS):
            classification = "CONDITIONAL_QUALIFICATION"
            confidence = 0.85
            rationale = "Conditional qualification depending on operational environment or architectural context."
        elif any(p in combined_text for p in TEMPORAL_SYNTAX_PATTERNS) or any(p in transcript_context for p in TEMPORAL_SYNTAX_PATTERNS):
            classification = "TEMPORAL_EVOLUTION"
            confidence = 0.82
            rationale = "Earlier finding superseded by subsequent analysis or historical progression."

        # Ground both statement_a and statement_b
        if idx in grounded_pairs_map:
            res_a, res_b = grounded_pairs_map[idx]
            enriched_a = _enrich_contradiction_statement(stmt_a, text_a, res_a)
            enriched_b = _enrich_contradiction_statement(stmt_b, text_b, res_b)
        else:
            enriched_a = _enrich_contradiction_statement(stmt_a, text_a, None)
            enriched_b = _enrich_contradiction_statement(stmt_b, text_b, None)

        a_verified = bool(enriched_a.get("verified"))
        b_verified = bool(enriched_b.get("verified"))
        is_verified = bool(a_verified and b_verified)

        c["statement_a"] = enriched_a
        c["statement_b"] = enriched_b
        c["verified"] = is_verified
        c["flagged"] = not is_verified
        c["grounding_status"] = (
            "VERIFIED" if is_verified
            else ("PARTIAL_EVIDENCE" if (a_verified or b_verified) else "UNGROUNDED")
        )
        c["classification"] = classification
        c["type"] = classification  # Backward compatibility alias
        c["confidence"] = round(confidence, 2)
        c["rationale"] = rationale
        c["is_logical_conflict"] = (classification == "DIRECT_CONTRADICTION")

        if reject_ungrounded and not is_verified:
            continue

        classified_results.append(c)

    return classified_results
