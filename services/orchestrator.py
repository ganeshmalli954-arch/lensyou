import time
import uuid
import inspect
import threading
import logging
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from typing import Callable, Any, Dict, Optional, Tuple, List

from services.storage_service import (
    create_analysis_job, update_job_status, get_analysis_job,
    save_analysis, save_analysis_modular, get_cached_analysis,
    log_event, record_processing_event, update_processing_event,
    update_search_events_for_content, get_db
)
from services.auth_service import get_user, is_owner, check_quota
from services.analysis_service import run_videolens_analysis
from services.workers import (
    run_metadata_worker,
    run_transcript_worker,
    run_summary_worker,
    run_chapter_worker,
    run_claim_worker,
    run_learning_worker,
    run_entity_worker,
    run_export_worker,
)

logger = logging.getLogger("orchestrator")


class JobStatus(str):
    """
    String subclass supporting case-insensitive equality bridging
    uppercase SQLite states ('COMPLETED', 'QUEUED', 'PARTIAL', 'FAILED')
    and legacy lowercase assertions ('completed', 'queued', 'partial', 'error').
    """
    def __eq__(self, other: Any) -> bool:
        if isinstance(other, str):
            s1 = self.lower()
            s2 = other.lower()
            if s1 == s2:
                return True
            if {s1, s2} in ({'error', 'failed'}, {'completed', 'success'}):
                return True
            return False
        return super().__eq__(other)

    def __hash__(self) -> int:
        s = self.lower()
        if s in ('error', 'failed'):
            return hash('error')
        return hash(s)


STATUS_QUEUED = JobStatus("queued")
STATUS_EXTRACTING = JobStatus("extracting")
STATUS_PROCESSING = JobStatus("processing")
STATUS_VALIDATING = JobStatus("validating")
STATUS_COMPLETED = JobStatus("completed")
STATUS_PARTIAL = JobStatus("partial")
STATUS_FAILED = JobStatus("error")

STAGES = [
    (1, 'Fetching metadata'),
    (2, 'Resolving transcript'),
    (3, 'Normalizing timestamps'),
    (4, 'Building temporal model'),
    (5, 'Generating core intelligence'),
    (6, 'Generating research insights'),
    (7, 'Generating learning material'),
    (8, 'Validating evidence & guardrails'),
    (9, 'Preparing dashboard'),
]

ALL_MODULES = [
    "metadata",
    "transcript",
    "summary",
    "timeline",
    "chapters",
    "claims",
    "learning",
    "entities",
    "knowledge_graph",
    "verification",
    "export_pdf",
]

CORE_MODULES = ["metadata", "transcript", "summary", "chapters"]


def _initial_module_status() -> Dict[str, str]:
    return {m: "PENDING" for m in ALL_MODULES}


def _compute_core_ready_count(module_status: Optional[Dict[str, str]]) -> int:
    if not isinstance(module_status, dict):
        return 0
    return sum(1 for m in CORE_MODULES if module_status.get(m) == "COMPLETED")


def _call_with_supported_kwargs(fn: Callable, **kwargs) -> Any:
    try:
        sig = inspect.signature(fn)
        if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()):
            return fn(**kwargs)
        filtered = {k: v for k, v in kwargs.items() if k in sig.parameters}
        return fn(**filtered)
    except (TypeError, ValueError):
        return fn(**kwargs)


def format_user_error(error: Any) -> str:
    """Format technical exceptions into safe, user-friendly messages."""
    err_str = str(error)
    clean = err_str.split('\n')[0].strip()
    if 'insufficient credit' in err_str.lower() or 'credits required' in err_str.lower() or 'quota exceeded' in err_str.lower():
        return clean[:140]
    if '503' in err_str or 'UNAVAILABLE' in err_str or 'high demand' in err_str.lower():
        return "AI analysis engines are currently experiencing a temporary global demand spike. Please wait a few moments and click 'Try Again'."
    if '429' in err_str or 'RESOURCE_EXHAUSTED' in err_str or 'quota' in err_str.lower():
        return "API request limit reached. Please wait a moment and try again."
    if 'No transcript' in err_str or 'TranscriptsDisabled' in err_str or 'NoTranscriptFound' in err_str:
        return "Could not retrieve transcript or captions for this YouTube video. Subtitles may be disabled by the creator."
    if 'Invalid YouTube URL' in err_str:
        return "Please enter a valid YouTube video link."
    clean = err_str.split('\n')[0].strip()
    if 'google.genai' in clean or 'ServerError' in clean or 'ClientError' in clean:
        return "AI analysis encountered a temporary service issue. Please click 'Try Again'."
    return clean[:140]


class AsyncJobOrchestrator:
    """
    Event-driven asynchronous job orchestrator managing video intelligence pipelines.
    Provides persistent SQLite lifecycle tracking, task-level fault isolation,
    exponential backoff retries, thread-safe deduplication locking, and timeouts.
    """
    def __init__(self, max_job_workers: int = 4, max_task_workers: int = 8):
        self.jobs: Dict[str, Dict[str, Any]] = {}
        self.active_jobs: Dict[Tuple[str, str], str] = {}
        self.lock = threading.RLock()
        self.job_pool = ThreadPoolExecutor(max_workers=max_job_workers, thread_name_prefix="JobOrch")
        self.task_pool = ThreadPoolExecutor(max_workers=max_task_workers, thread_name_prefix="WorkerTask")

        # Configured timeouts (seconds)
        self.timeouts = {
            "metadata": 15,
            "transcript": 35,
            "summary": 45,
            "chapters": 30,
            "claims": 30,
            "learning": 35,
            "entities": 30,
            "export_pdf": 25,
            "overall": 180
        }

    def shutdown(self, wait: bool = False):
        """Cleanly shuts down orchestrator worker thread pools."""
        self.job_pool.shutdown(wait=wait)
        self.task_pool.shutdown(wait=wait)

    @staticmethod
    def _active_job_key(video_id: str, user_id: Optional[str] = None, session_key: Optional[str] = None) -> Tuple[str, str]:
        owner_scope = str(user_id) if user_id else str(session_key or '')
        return (video_id, owner_scope)

    def create_job(self, video_id: str = "", user_id: Optional[str] = None, session_key: Optional[str] = None) -> str:
        """Creates a new analysis job in memory and persists to SQLite analysis_jobs table."""
        job_id = str(uuid.uuid4())[:12]
        now = datetime.utcnow().isoformat()
        initial_mod_status = _initial_module_status()
        job_data = {
            'id': job_id,
            'video_id': video_id,
            'user_id': user_id,
            'session_key': session_key,
            'status': STATUS_QUEUED,
            'stage': 0,
            'stage_name': 'Queued',
            'progress': 0,
            'result': None,
            'error': None,
            'modules': {},
            'module_status': initial_mod_status,
            'failed_modules': {},
            'core_ready_count': 0,
            'core_total_count': len(CORE_MODULES),
            'is_partial': False,
            'retry_count': 0,
            'started_at': now,
            'created_at': now
        }
        with self.lock:
            self.jobs[job_id] = job_data
            if video_id:
                self.active_jobs[self._active_job_key(video_id, user_id, session_key)] = job_id

        try:
            create_analysis_job(job_id, video_id=video_id, user_id=user_id, session_key=session_key)
        except Exception as e:
            logger.warning(f"Failed to persist initial job {job_id} to SQLite: {e}")

        return job_id

    def get_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        """Retrieves job state from in-memory dictionary or hydrates from SQLite."""
        with self.lock:
            if job_id in self.jobs:
                return self.jobs[job_id]

        # Hydrate from SQLite if present
        db_job = get_analysis_job(job_id)
        if db_job:
            status_str = str(db_job.get('status', 'QUEUED')).upper()
            if status_str == 'COMPLETED':
                compat_status = STATUS_COMPLETED
            elif status_str == 'PARTIAL':
                compat_status = STATUS_PARTIAL
            elif status_str in ('FAILED', 'ERROR'):
                compat_status = STATUS_FAILED
            else:
                compat_status = JobStatus(status_str.lower())

            rs = db_job.get('result_summary')
            is_live_snapshot = isinstance(rs, dict) and bool(rs.get('_live_state'))
            is_terminal = status_str in ('COMPLETED', 'PARTIAL', 'FAILED', 'ERROR')
            result_val = rs if (is_terminal and isinstance(rs, dict) and rs and not is_live_snapshot) else None

            modules_val = rs.get('modules', {}) if isinstance(rs, dict) and isinstance(rs.get('modules'), dict) else {}

            mod_status = _initial_module_status()
            if isinstance(rs, dict) and isinstance(rs.get('_module_status'), dict):
                mod_status.update(rs['_module_status'])
            elif isinstance(rs, dict) and isinstance(rs.get('module_status'), dict):
                mod_status.update(rs['module_status'])
            elif isinstance(db_job.get('modules_completed'), list) and db_job['modules_completed']:
                for m in db_job['modules_completed']:
                    if m in mod_status:
                        mod_status[m] = 'COMPLETED'

            failed_mods = {}
            if isinstance(rs, dict):
                raw_fm = rs.get('failed_modules') or rs.get('_error_details')
                if isinstance(raw_fm, dict):
                    failed_mods = dict(raw_fm)

            core_ready = _compute_core_ready_count(mod_status)

            hydrated = {
                'id': db_job['id'],
                'video_id': db_job.get('video_id', ''),
                'user_id': db_job.get('user_id'),
                'session_key': db_job.get('session_key'),
                'status': compat_status,
                'stage': db_job.get('stage', 0),
                'stage_name': db_job.get('stage_name', ''),
                'progress': db_job.get('progress', 0),
                'result': result_val,
                'error': db_job.get('error'),
                'modules': modules_val,
                'module_status': mod_status,
                'failed_modules': failed_mods,
                'core_ready_count': core_ready,
                'core_total_count': len(CORE_MODULES),
                'is_partial': status_str == 'PARTIAL',
                'retry_count': db_job.get('retry_count', 0),
                'started_at': db_job.get('created_at'),
                'created_at': db_job.get('created_at')
            }
            with self.lock:
                self.jobs[job_id] = hydrated
            return hydrated

        return None

    def get_job_status(self, job_id: str) -> Optional[Dict[str, Any]]:
        """Convenience alias for get_job to retrieve job status and state."""
        return self.get_job(job_id)

    def update_stage(
        self,
        job_id: str,
        stage_num: int,
        stage_name: Optional[str] = None,
        progress: Optional[int] = None,
        modules: Optional[Dict[str, Any]] = None,
        module_status: Optional[Dict[str, str]] = None,
        failed_modules: Optional[Dict[str, str]] = None
    ):
        """Updates pipeline stage in memory and updates SQLite state machine."""
        if not stage_name:
            stage_name = f"Stage {stage_num}"
            for s_num, s_name in STAGES:
                if s_num == stage_num:
                    stage_name = s_name
                    break

        # Map stage number to persistent SQLite state string and in-memory JobStatus.
        # Stage 9 stays non-terminal (VALIDATING) until complete_job() sets COMPLETED/PARTIAL.
        persistent_status = 'QUEUED'
        mem_status = STATUS_QUEUED
        if stage_num in (1, 2, 3):
            persistent_status = 'EXTRACTING'
            mem_status = STATUS_EXTRACTING
        elif 4 <= stage_num <= 7:
            persistent_status = 'PROCESSING'
            mem_status = STATUS_PROCESSING
        elif stage_num in (8, 9):
            persistent_status = 'VALIDATING'
            mem_status = STATUS_VALIDATING

        live_snapshot = None
        completed_mods = None

        with self.lock:
            if job_id in self.jobs:
                job_ref = self.jobs[job_id]
                if str(job_ref.get('status', '')).upper() in ('COMPLETED', 'PARTIAL', 'FAILED', 'ERROR'):
                    return
                job_ref['stage'] = stage_num
                job_ref['stage_name'] = stage_name
                job_ref['status'] = mem_status
                if progress is not None:
                    job_ref['progress'] = progress
                if modules:
                    job_ref.setdefault('modules', {}).update(modules)
                mod_st = job_ref.setdefault('module_status', _initial_module_status())
                if module_status:
                    mod_st.update(module_status)
                f_mods = job_ref.setdefault('failed_modules', {})
                if failed_modules is not None:
                    f_mods.update(failed_modules)
                core_ready = _compute_core_ready_count(mod_st)
                job_ref['core_ready_count'] = core_ready
                job_ref['core_total_count'] = len(CORE_MODULES)

                live_snapshot = {
                    '_live_state': True,
                    'modules': dict(job_ref.get('modules', {})),
                    'module_status': dict(mod_st),
                    '_module_status': dict(mod_st),
                    'failed_modules': dict(f_mods),
                    'core_ready_count': core_ready,
                    'core_total_count': len(CORE_MODULES),
                }
                completed_mods = [k for k, v in mod_st.items() if v == 'COMPLETED']
            elif modules or module_status or failed_modules:
                mod_st = _initial_module_status()
                if module_status:
                    mod_st.update(module_status)
                core_ready = _compute_core_ready_count(mod_st)
                live_snapshot = {
                    '_live_state': True,
                    'modules': dict(modules or {}),
                    'module_status': dict(mod_st),
                    '_module_status': dict(mod_st),
                    'failed_modules': dict(failed_modules or {}),
                    'core_ready_count': core_ready,
                    'core_total_count': len(CORE_MODULES),
                }
                completed_mods = [k for k, v in mod_st.items() if v == 'COMPLETED']

        try:
            update_job_status(
                job_id,
                status=persistent_status,
                stage=stage_num,
                stage_name=stage_name,
                progress=progress,
                result_summary=live_snapshot,
                modules_completed=completed_mods
            )
        except Exception as e:
            logger.warning(f"Failed to update SQLite stage for {job_id}: {e}")

    def complete_job(
        self,
        job_id: str,
        result: Dict[str, Any],
        is_partial: bool = False,
        failed_modules: Optional[Dict[str, str]] = None
    ):
        """Completes an analysis job, transitioning to COMPLETED or PARTIAL."""
        status = STATUS_PARTIAL if is_partial else STATUS_COMPLETED
        stage_name = 'Completed (Partial)' if is_partial else 'Preparing dashboard'

        with self.lock:
            job_ref = self.jobs.get(job_id)
            if isinstance(result, dict):
                mod_st = result.get('_module_status') or result.get('module_status')
                if not isinstance(mod_st, dict) and job_ref is not None:
                    mod_st = job_ref.get('module_status')
                if isinstance(mod_st, dict):
                    result['_module_status'] = dict(mod_st)
                    result['module_status'] = dict(mod_st)
                    result['core_ready_count'] = _compute_core_ready_count(mod_st)
                    result['core_total_count'] = len(CORE_MODULES)
                if failed_modules:
                    result['failed_modules'] = dict(failed_modules)
                    result['_error_details'] = dict(failed_modules)
                if is_partial:
                    result['_partial'] = True
                    result['is_partial'] = True
                    result['_is_partial'] = True

            if job_ref is not None:
                job_ref['status'] = status
                job_ref['stage'] = 9
                job_ref['stage_name'] = stage_name
                job_ref['progress'] = 100
                job_ref['is_partial'] = is_partial
                job_ref['result'] = result
                if isinstance(result, dict):
                    if isinstance(result.get('_module_status'), dict):
                        job_ref['module_status'] = dict(result['_module_status'])
                    if isinstance(result.get('failed_modules'), dict):
                        job_ref['failed_modules'] = dict(result['failed_modules'])
                    elif failed_modules is not None:
                        job_ref['failed_modules'] = dict(failed_modules)
                    if isinstance(result.get('modules'), dict):
                        job_ref.setdefault('modules', {}).update(result['modules'])
                elif failed_modules is not None:
                    job_ref['failed_modules'] = dict(failed_modules)
                job_ref['core_ready_count'] = _compute_core_ready_count(job_ref.get('module_status'))
                job_ref['core_total_count'] = len(CORE_MODULES)
                vid = job_ref.get('video_id')
                if vid:
                    akey = self._active_job_key(vid, job_ref.get('user_id'), job_ref.get('session_key'))
                    if self.active_jobs.get(akey) == job_id:
                        self.active_jobs.pop(akey, None)

        sqlite_status = 'PARTIAL' if is_partial else 'COMPLETED'
        try:
            completed_mods = []
            if isinstance(result, dict) and "_module_status" in result:
                completed_mods = [k for k, v in result["_module_status"].items() if v == "COMPLETED"]
            update_job_status(
                job_id,
                status=sqlite_status,
                stage=9,
                stage_name=stage_name,
                progress=100,
                result_summary=result,
                modules_completed=completed_mods
            )
        except Exception as e:
            logger.warning(f"Failed to update SQLite complete_job for {job_id}: {e}")

        meta = result.get('_meta', {}) if isinstance(result, dict) else {}
        title = meta.get('title', job_id)
        mode_str = "with partial modules" if is_partial else "successfully"
        log_event('INFO', f"Analysis job {job_id} completed {mode_str} for '{title}'", source='analysis')

    def fail_job(self, job_id: str, error: Any):
        """Fails an analysis job with formatted user error message."""
        formatted_err = format_user_error(error)
        with self.lock:
            if job_id in self.jobs:
                job_ref = self.jobs[job_id]
                job_ref['status'] = STATUS_FAILED
                job_ref['error'] = formatted_err
                vid = job_ref.get('video_id')
                if vid:
                    akey = self._active_job_key(vid, job_ref.get('user_id'), job_ref.get('session_key'))
                    if self.active_jobs.get(akey) == job_id:
                        self.active_jobs.pop(akey, None)

        try:
            update_job_status(job_id, status='FAILED', error=formatted_err)
        except Exception as e:
            logger.warning(f"Failed to update SQLite fail_job for {job_id}: {e}")

        log_event('ERROR', f"Analysis job {job_id} failed: {str(error)[:120]}", source='analysis')

    def purge_jobs(
        self,
        user_id: Optional[str] = None,
        session_key: Optional[str] = None,
        video_id: Optional[str] = None
    ) -> int:
        """
        Removes in-memory jobs (and active_jobs entries) matching the given
        user_id or guest session_key (and optionally filtered by video_id).
        """
        if not user_id and not session_key:
            return 0

        def _matches_owner(job: Dict[str, Any]) -> bool:
            if user_id:
                return job.get("user_id") == user_id
            return (not job.get("user_id")) and job.get("session_key") == session_key

        purged_ids: List[str] = []
        with self.lock:
            for jid, job in list(self.jobs.items()):
                if not isinstance(job, dict):
                    continue
                if not _matches_owner(job):
                    continue
                if video_id is not None and job.get("video_id") != video_id:
                    continue
                purged_ids.append(jid)

            for jid in purged_ids:
                self.jobs.pop(jid, None)

            purged_set = set(purged_ids)
            owner_scope = str(user_id) if user_id else str(session_key or '')
            for akey, active_jid in list(self.active_jobs.items()):
                if active_jid in purged_set:
                    self.active_jobs.pop(akey, None)
                elif isinstance(akey, tuple) and len(akey) == 2:
                    ak_vid, ak_owner = akey
                    if ak_owner == owner_scope and (video_id is None or ak_vid == video_id):
                        self.active_jobs.pop(akey, None)

        return len(purged_ids)

    def execute_with_retry(
        self,
        fn: Callable,
        task_name: str = "task",
        max_retries: Optional[int] = None,
        base_delay: Optional[float] = None,
        backoff_factor: float = 2.0,
        job_id: Optional[str] = None,
        timeout: Optional[float] = None
    ) -> Any:
        """
        Executes a callable with exponential backoff on transient errors and thread pool isolation:
        delay = base_delay * (backoff_factor ** (attempt - 1))
        Submits fn to self.task_pool and enforces task timeout.
        """
        if max_retries is None:
            max_retries = 3
        if base_delay is None:
            base_delay = 0.05
        if timeout is None:
            timeout = self.timeouts.get(task_name, 30.0)

        attempts = 0
        while attempts < max_retries:
            attempts += 1
            try:
                future = self.task_pool.submit(fn)
                return future.result(timeout=timeout)
            except Exception as e:
                err_str = str(e).lower()
                is_transient = (
                    any(t in err_str for t in ['503', 'unavailable', '429', 'resource_exhausted', 'timeout', 'reset', 'connection'])
                    or isinstance(e, (ConnectionResetError, ConnectionError, TimeoutError, FutureTimeoutError))
                )
                if not is_transient or attempts >= max_retries:
                    raise

                delay = base_delay * (backoff_factor ** (attempts - 1))
                if job_id:
                    with self.lock:
                        if job_id in self.jobs:
                            self.jobs[job_id]['retry_count'] = attempts
                    try:
                        update_job_status(job_id, status="PROCESSING", retry_count=attempts)
                    except Exception:
                        pass
                time.sleep(delay)

    def submit_or_attach(self, video_id: str, user_id: Optional[str] = None, session_key: Optional[str] = None) -> Tuple[str, bool]:
        """
        Thread-safe deduplication lock: concurrent submissions for identical
        (video_id, owner_scope) attach to active/queued job instead of duplicating work,
        while strictly isolating jobs across different users and guest sessions.
        Returns: (job_id, is_new)
        """
        akey = self._active_job_key(video_id, user_id, session_key)
        with self.lock:
            # 1. Check in-memory active jobs within same owner scope
            if akey in self.active_jobs:
                active_id = self.active_jobs[akey]
                job = self.get_job(active_id)
                if job and job.get("status") in [
                    STATUS_QUEUED, STATUS_EXTRACTING, STATUS_PROCESSING, STATUS_VALIDATING,
                    "queued", "extracting", "processing", "validating",
                    "QUEUED", "EXTRACTING", "PROCESSING", "VALIDATING"
                ]:
                    return active_id, False
                self.active_jobs.pop(akey, None)

            # 2. Check active in SQLite analysis_jobs table within same owner scope
            try:
                with get_db() as conn:
                    c = conn.cursor()
                    if user_id:
                        c.execute('''
                            SELECT id, status FROM analysis_jobs
                            WHERE video_id = ?
                              AND user_id = ?
                              AND status IN ('QUEUED', 'EXTRACTING', 'PROCESSING', 'VALIDATING', 'queued', 'extracting', 'processing', 'validating')
                            ORDER BY created_at DESC LIMIT 1
                        ''', (video_id, user_id))
                    elif session_key:
                        c.execute('''
                            SELECT id, status FROM analysis_jobs
                            WHERE video_id = ?
                              AND (user_id IS NULL OR user_id = '')
                              AND session_key = ?
                              AND status IN ('QUEUED', 'EXTRACTING', 'PROCESSING', 'VALIDATING', 'queued', 'extracting', 'processing', 'validating')
                            ORDER BY created_at DESC LIMIT 1
                        ''', (video_id, session_key))
                    else:
                        c.execute('''
                            SELECT id, status FROM analysis_jobs
                            WHERE video_id = ?
                              AND (user_id IS NULL OR user_id = '')
                              AND (session_key IS NULL OR session_key = '')
                              AND status IN ('QUEUED', 'EXTRACTING', 'PROCESSING', 'VALIDATING', 'queued', 'extracting', 'processing', 'validating')
                            ORDER BY created_at DESC LIMIT 1
                        ''', (video_id,))
                    row = c.fetchone()
                    if row:
                        self.active_jobs[akey] = row['id']
                        return row['id'], False
            except Exception as e:
                logger.warning(f"Deduplication SQLite check error: {e}")

            # 3. Create fresh job
            new_id = self.create_job(video_id=video_id, user_id=user_id, session_key=session_key)
            self.active_jobs[akey] = new_id
            return new_id, True

    def run_pipeline(
        self,
        job_id: str,
        video_id: str,
        user_id: Optional[str] = None,
        session_key: Optional[str] = None,
        key_pool: Optional[List[str]] = None,
        simulate_failures: Optional[Dict[str, bool]] = None,
        quota_session_key: Optional[str] = None
    ):
        """
        Synchronous pipeline runner executing 8 modular tasks with partial failure resiliency.
        Ensures unit tests calling run_analysis_job execute synchronously.
        """
        simulate_failures = simulate_failures or {}
        proc_event_id = None
        modules_status = _initial_module_status()
        failed_modules: Dict[str, str] = {}
        is_partial = False
        q_session = quota_session_key or session_key

        def _deduct_credits(amount: int, reason: str = 'analysis') -> Dict[str, Any]:
            if not user_id and not q_session:
                return {'allowed': True, 'skipped': True}
            try:
                from services import auth_service
                return auth_service.consume_credits_atomic(
                    user_id=user_id,
                    session_key=q_session,
                    amount=amount,
                    reason=reason,
                    video_id=video_id,
                    job_id=job_id
                )
            except Exception as cred_err:
                logger.error(f"consume_credits_atomic failed for job {job_id}: {cred_err}")
                return {'allowed': False, 'reason': 'Credit deduction error'}

        try:
            # 1. Determine user tier & permissions
            user = get_user(user_id) if user_id else None
            user_email = user.get("email") if user else ""
            user_plan = user.get("plan", "free") if user else "anonymous"
            is_paid = is_owner(user_email) or (user_plan in ["pack10", "pack50", "pro120", "unlimited"])

            # 2. Check cached analysis (instant completion, rejecting poisoned/failed records)
            cached = get_cached_analysis(video_id)
            cached_mod_map = (cached.get("_module_status") or cached.get("module_status") or {}) if isinstance(cached, dict) else {}
            if (
                cached
                and isinstance(cached, dict)
                and "error" not in cached
                and cached_mod_map.get("transcript") != "FAILED"
                and cached_mod_map.get("summary") != "FAILED"
            ):
                cached_meta = cached.get('_meta') or {}
                c_title = cached_meta.get('title') or f"YouTube Video ({video_id})"
                c_dur = cached_meta.get('duration') or 'N/A'
                c_dur_val = cached_meta.get('duration_seconds') or c_dur
                c_model = cached.get('_model_used') or cached_meta.get('model_used') or 'Gemini AI (Cached)'
                cached_is_partial = bool(cached.get('_partial') or cached.get('is_partial') or cached.get('_is_partial'))

                cached_mod_status = cached.get('_module_status') or cached.get('module_status')
                if isinstance(cached_mod_status, dict):
                    modules_status.update(cached_mod_status)
                else:
                    for m in ALL_MODULES:
                        modules_status[m] = "COMPLETED"

                cached_mods = cached.get('modules') if isinstance(cached.get('modules'), dict) else {}
                cached_failed = cached.get('failed_modules') if isinstance(cached.get('failed_modules'), dict) else {}

                update_search_events_for_content(video_id, c_title)
                proc_event_id = record_processing_event(
                    user_id=user_id,
                    session_key=session_key,
                    content_id=video_id,
                    content_title=c_title,
                    content_type="YouTube Video",
                    status="pending",
                    plan=user_plan
                )
                self.update_stage(
                    job_id,
                    9,
                    'Preparing dashboard',
                    progress=95,
                    modules=cached_mods,
                    module_status=modules_status,
                    failed_modules=cached_failed
                )
                from services.usage_service import calculate_credit_cost
                c_credits = calculate_credit_cost(c_dur_val, tier=user_plan)
                cred_res = _deduct_credits(c_credits, reason='analysis_cache_hit')
                if not cred_res.get('allowed') and not cred_res.get('is_owner'):
                    err_msg = cred_res.get('reason') or 'Insufficient credits'
                    if proc_event_id:
                        update_processing_event(proc_event_id, status="failed", error_info=err_msg)
                    self.fail_job(job_id, err_msg)
                    return

                # Ensure caller owns dossier access on cache hit (M3 compatibility hook)
                try:
                    from services import storage_service
                    if hasattr(storage_service, 'ensure_user_dossier'):
                        storage_service.ensure_user_dossier(video_id, cached, user_id=user_id, session_key=session_key)
                    elif hasattr(storage_service, 'save_analysis_ownership'):
                        storage_service.save_analysis_ownership(video_id, cached, user_id=user_id, session_key=session_key)
                    elif user_id or session_key:
                        save_analysis(video_id, cached, user_id=user_id, session_key=session_key)
                except Exception as own_err:
                    logger.warning(f"Cache-hit ownership sync note for {video_id}: {own_err}")

                if proc_event_id:
                    update_processing_event(proc_event_id, status="success", duration=c_dur, model_used=c_model)
                self.complete_job(job_id, cached, is_partial=cached_is_partial, failed_modules=cached_failed or None)
                return

            # 3. Stage 1: Metadata Worker (Essential)
            modules_status["metadata"] = "RUNNING"
            self.update_stage(job_id, 1, 'Fetching metadata', progress=10, module_status=modules_status)
            if simulate_failures.get("metadata"):
                modules_status["metadata"] = "FAILED"
                failed_modules["metadata"] = "Simulated metadata failure"
                self.fail_job(job_id, "Simulated metadata failure")
                return

            meta_res = self.execute_with_retry(
                lambda: run_metadata_worker(video_id),
                task_name="metadata",
                job_id=job_id
            )
            if not meta_res["success"]:
                modules_status["metadata"] = "FAILED"
                failed_modules["metadata"] = str(meta_res.get("error", "Metadata fetch failed"))
                self.fail_job(job_id, meta_res["error"])
                return
            metadata = meta_res["data"]
            video_title = metadata["title"]
            author_name = metadata["author"]
            thumbnail_url = metadata["thumbnail_url"]
            duration_str = metadata["duration"]
            modules_status["metadata"] = "COMPLETED"

            with self.lock:
                if job_id in self.jobs:
                    self.jobs[job_id]["modules"]["metadata"] = metadata

            update_search_events_for_content(video_id, video_title)
            proc_event_id = record_processing_event(
                user_id=user_id,
                session_key=session_key,
                content_id=video_id,
                content_title=video_title,
                content_type="YouTube Video",
                status="pending",
                plan=user_plan
            )

            # 4. Stage 2: Transcript Worker (Essential with partial recovery)
            modules_status["transcript"] = "RUNNING"
            self.update_stage(
                job_id,
                2,
                'Resolving transcript',
                progress=25,
                modules={"metadata": metadata},
                module_status=modules_status
            )
            if simulate_failures.get("transcript"):
                trans_res = {"success": False, "error": "Simulated transcript extraction failure"}
            else:
                trans_res = self.execute_with_retry(
                    lambda: run_transcript_worker(video_id, metadata),
                    task_name="transcript",
                    job_id=job_id
                )

            if not trans_res["success"]:
                # Fault isolation: preserve metadata upstream output!
                modules_status["metadata"] = "COMPLETED"
                modules_status["transcript"] = "FAILED"
                trans_err = str(trans_res.get("error", "Transcript extraction failed"))
                failed_modules["transcript"] = trans_err
                for m in ["summary", "timeline", "chapters", "claims", "learning", "entities", "knowledge_graph", "verification", "export_pdf"]:
                    modules_status[m] = "FAILED"
                    failed_modules[m] = f"Skipped due to upstream transcript failure: {trans_err}"
                is_partial = True

                from services.analysis_service import _ensure_complete_schema
                raw_analysis = _ensure_complete_schema({}, duration_str, video_title, author_name)
                model_name = "None"
                raw_analysis["_meta"] = {
                    "video_id": video_id,
                    "video_url": f"https://www.youtube.com/watch?v={video_id}",
                    "thumbnail_url": thumbnail_url,
                    "author": author_name,
                    "title": video_title,
                    "duration": duration_str,
                    "duration_seconds": metadata.get("duration_seconds", 0),
                    "tier": "Premium Intelligence" if is_paid else "Standard Analysis",
                    "model_used": model_name,
                    "is_premium": is_paid
                }
                raw_analysis["_transcript_sample"] = []
                raw_analysis["_module_status"] = dict(modules_status)
                raw_analysis["module_status"] = dict(modules_status)
                raw_analysis["core_ready_count"] = _compute_core_ready_count(modules_status)
                raw_analysis["core_total_count"] = len(CORE_MODULES)
                raw_analysis["_partial"] = True
                raw_analysis["is_partial"] = True
                raw_analysis["_is_partial"] = True
                raw_analysis["transcript_segments"] = []

                with self.lock:
                    current_modules = dict(self.jobs.get(job_id, {}).get("modules", {}))
                raw_analysis["modules"] = current_modules
                raw_analysis["_error_details"] = dict(failed_modules)
                raw_analysis["failed_modules"] = dict(failed_modules)

                # Never poison cache or charge credits when transcript fails before LLM
                if proc_event_id:
                    update_processing_event(proc_event_id, status="failed", error_info=trans_err)

                self.complete_job(job_id, raw_analysis, is_partial=True, failed_modules=failed_modules)
                return

            transcript_data = trans_res["data"]
            segments = transcript_data["segments"]
            duration_str = transcript_data["formatted_duration"]
            is_synthesized = bool(transcript_data.get("is_synthesized", False))
            modules_status["transcript"] = "COMPLETED"

            with self.lock:
                if job_id in self.jobs:
                    self.jobs[job_id]["modules"]["transcript"] = segments

            # Mid-pipeline Credit & Quota Check
            from services.usage_service import calculate_credit_cost
            exact_credits = calculate_credit_cost(duration_str or transcript_data.get("duration_seconds", 0), tier=user_plan)
            mid_quota = check_quota(user_id=user_id, session_key=q_session, required_credits=exact_credits)
            if not mid_quota['allowed']:
                err_msg = f"Insufficient credits for video duration. Required: {exact_credits}, Available: {mid_quota.get('remaining', 0)}"
                if proc_event_id:
                    update_processing_event(proc_event_id, status="failed", error_info=err_msg)
                self.fail_job(job_id, err_msg)
                return

            # 5. Stage 3 & 4: Normalizing & Temporal Modeling
            self.update_stage(
                job_id,
                3,
                'Normalizing timestamps',
                progress=35,
                modules={"transcript": segments},
                module_status=modules_status
            )
            self.update_stage(job_id, 4, 'Building temporal model', progress=45, module_status=modules_status)

            # Stages 5-9: Fault-isolated downstream processing (at least metadata & transcript succeeded -> always PARTIAL on failure)
            from services.analysis_service import _ensure_complete_schema
            raw_analysis = None
            ai_failed = False

            try:
                # 6. Stage 5: Summary & Core Intelligence (Fault-Isolated)
                modules_status["summary"] = "RUNNING"
                self.update_stage(job_id, 5, 'Generating core intelligence', progress=60, module_status=modules_status)

                if simulate_failures.get("summary"):
                    ai_failed = True
                    modules_status["summary"] = "FAILED"
                    failed_modules["summary"] = "Simulated summary generation failure"
                    is_partial = True
                    raw_analysis = _ensure_complete_schema({}, duration_str, video_title, author_name)
                    raw_analysis["_ai_failed"] = True
                else:
                    try:
                        raw_analysis = run_videolens_analysis(
                            segments,
                            duration_str,
                            video_title,
                            author_name,
                            key_pool,
                            is_paid=is_paid
                        )
                    except Exception as e:
                        logger.warning(f"AI analysis failed for job {job_id}: {e}")
                        ai_failed = True
                        modules_status["summary"] = "FAILED"
                        failed_modules["summary"] = str(e)
                        is_partial = True
                        raw_analysis = _ensure_complete_schema({}, duration_str, video_title, author_name)
                        raw_analysis["_ai_failed"] = True

                if not ai_failed:
                    try:
                        sum_res = self.execute_with_retry(
                            lambda: run_summary_worker(segments, metadata, key_pool=key_pool, is_paid=is_paid, raw_analysis=raw_analysis),
                            task_name="summary",
                            job_id=job_id
                        )
                    except Exception as e:
                        sum_res = {"success": False, "error": str(e)}

                    if sum_res["success"] and not simulate_failures.get("summary"):
                        summary_data = sum_res["data"]
                        modules_status["summary"] = "COMPLETED"
                        with self.lock:
                            if job_id in self.jobs:
                                self.jobs[job_id]["modules"]["summary"] = summary_data["video_overview"]
                    else:
                        ai_failed = True
                        modules_status["summary"] = "FAILED"
                        if "summary" not in failed_modules:
                            failed_modules["summary"] = str(sum_res.get("error", "Summary worker failed"))
                        is_partial = True

                # 7. Stage 6: Chapter Worker (Essential with real-segment fallback)
                modules_status["chapters"] = "RUNNING"
                modules_status["timeline"] = "RUNNING"
                self.update_stage(job_id, 6, 'Generating research insights', progress=70, module_status=modules_status)
                try:
                    chap_res = self.execute_with_retry(
                        lambda: run_chapter_worker(segments, metadata, key_pool=key_pool, is_paid=is_paid, raw_analysis=raw_analysis),
                        task_name="chapters",
                        job_id=job_id
                    )
                except Exception as e:
                    chap_res = {"success": False, "error": str(e)}

                if chap_res["success"]:
                    chap_data = chap_res["data"]
                    if simulate_failures.get("chapters"):
                        modules_status["chapters"] = "FAILED"
                        failed_modules["chapters"] = "Simulated chapter generation failure"
                        is_partial = True
                    else:
                        modules_status["chapters"] = "COMPLETED"
                        with self.lock:
                            if job_id in self.jobs:
                                self.jobs[job_id]["modules"]["chapters"] = chap_data.get("chapters", [])
                        if isinstance(raw_analysis, dict):
                            raw_analysis["chapters"] = chap_data.get("chapters", [])

                    if simulate_failures.get("timeline"):
                        modules_status["timeline"] = "FAILED"
                        failed_modules["timeline"] = "Simulated timeline generation failure"
                        is_partial = True
                    else:
                        modules_status["timeline"] = "COMPLETED"
                        with self.lock:
                            if job_id in self.jobs:
                                self.jobs[job_id]["modules"]["timeline"] = chap_data.get("timeline", [])
                        if isinstance(raw_analysis, dict):
                            raw_analysis["timeline"] = chap_data.get("timeline", [])

                    if isinstance(raw_analysis, dict) and "creator_repurposing" in chap_data:
                        raw_analysis["creator_repurposing"] = chap_data["creator_repurposing"]
                else:
                    modules_status["chapters"] = "FAILED"
                    modules_status["timeline"] = "FAILED"
                    failed_modules["chapters"] = str(chap_res.get("error", "Chapter worker failed"))
                    failed_modules["timeline"] = str(chap_res.get("error", "Timeline worker failed"))
                    is_partial = True

                # 8. Stage 7: Claims, Learning & Entity Workers (Non-essential Auxiliary)
                self.update_stage(job_id, 7, 'Generating learning material', progress=80, module_status=modules_status)

                # Claims
                if simulate_failures.get("claims"):
                    modules_status["claims"] = "FAILED"
                    failed_modules["claims"] = "Simulated claims generation failure"
                    is_partial = True
                elif ai_failed:
                    modules_status["claims"] = "SKIPPED"
                    failed_modules["claims"] = "Skipped due to upstream AI analysis failure"
                    is_partial = True
                else:
                    modules_status["claims"] = "RUNNING"
                    try:
                        claim_res = self.execute_with_retry(
                            lambda: run_claim_worker(
                                segments,
                                {**metadata, "is_synthesized": is_synthesized},
                                key_pool=key_pool,
                                is_paid=is_paid,
                                raw_analysis=raw_analysis
                            ),
                            task_name="claims",
                            job_id=job_id
                        )
                    except Exception as e:
                        claim_res = {"success": False, "error": str(e)}

                    if claim_res["success"]:
                        modules_status["claims"] = "COMPLETED"
                        with self.lock:
                            if job_id in self.jobs:
                                self.jobs[job_id]["modules"]["claims"] = claim_res["data"]["claims"]
                                if "contradictions" in claim_res["data"]:
                                    self.jobs[job_id]["modules"]["contradictions"] = claim_res["data"]["contradictions"]
                                if "insights" in claim_res["data"]:
                                    self.jobs[job_id]["modules"]["insights"] = claim_res["data"]["insights"]
                        if isinstance(raw_analysis, dict):
                            raw_analysis["claims"] = claim_res["data"]["claims"]
                            raw_analysis["factual_claims"] = claim_res["data"].get("factual_claims", claim_res["data"]["claims"])
                            if "contradictions" in claim_res["data"]:
                                raw_analysis["contradictions"] = claim_res["data"]["contradictions"]
                            if "insights" in claim_res["data"]:
                                raw_analysis["insights"] = claim_res["data"]["insights"]
                    else:
                        modules_status["claims"] = "FAILED"
                        failed_modules["claims"] = str(claim_res.get("error", "Claims worker failed"))
                        is_partial = True

                # Learning
                if simulate_failures.get("learning"):
                    modules_status["learning"] = "FAILED"
                    failed_modules["learning"] = "Simulated learning material generation failure"
                    is_partial = True
                elif ai_failed:
                    modules_status["learning"] = "SKIPPED"
                    failed_modules["learning"] = "Skipped due to upstream AI analysis failure"
                    is_partial = True
                else:
                    modules_status["learning"] = "RUNNING"
                    try:
                        learn_res = self.execute_with_retry(
                            lambda: run_learning_worker(segments, metadata, key_pool=key_pool, is_paid=is_paid, raw_analysis=raw_analysis),
                            task_name="learning",
                            job_id=job_id
                        )
                    except Exception as e:
                        learn_res = {"success": False, "error": str(e)}

                    if learn_res["success"]:
                        modules_status["learning"] = "COMPLETED"
                        with self.lock:
                            if job_id in self.jobs:
                                self.jobs[job_id]["modules"]["learning"] = learn_res["data"]["learning"]
                        if isinstance(raw_analysis, dict):
                            raw_analysis["learning"] = learn_res["data"]["learning"]
                            if "flashcards" in learn_res["data"]:
                                raw_analysis["flashcards"] = learn_res["data"]["flashcards"]
                            if "quizzes" in learn_res["data"]:
                                raw_analysis["quizzes"] = learn_res["data"]["quizzes"]
                    else:
                        modules_status["learning"] = "FAILED"
                        failed_modules["learning"] = str(learn_res.get("error", "Learning worker failed"))
                        is_partial = True

                # Entity Intelligence & Knowledge Graph
                if simulate_failures.get("entities") or simulate_failures.get("knowledge_graph"):
                    if simulate_failures.get("entities"):
                        modules_status["entities"] = "FAILED"
                        failed_modules["entities"] = "Simulated entity generation failure"
                    else:
                        modules_status["entities"] = "SKIPPED"
                        failed_modules["entities"] = (
                            "Skipped due to upstream AI analysis failure"
                            if ai_failed
                            else "Skipped due to simulated knowledge graph generation failure"
                        )
                    if simulate_failures.get("knowledge_graph"):
                        modules_status["knowledge_graph"] = "FAILED"
                        failed_modules["knowledge_graph"] = "Simulated knowledge graph generation failure"
                    else:
                        modules_status["knowledge_graph"] = "SKIPPED"
                        failed_modules["knowledge_graph"] = (
                            "Skipped due to upstream AI analysis failure"
                            if ai_failed
                            else "Skipped due to simulated entity generation failure"
                        )
                    is_partial = True
                elif ai_failed:
                    modules_status["entities"] = "SKIPPED"
                    modules_status["knowledge_graph"] = "SKIPPED"
                    failed_modules["entities"] = "Skipped due to upstream AI analysis failure"
                    failed_modules["knowledge_graph"] = "Skipped due to upstream AI analysis failure"
                    is_partial = True
                else:
                    modules_status["entities"] = "RUNNING"
                    modules_status["knowledge_graph"] = "RUNNING"
                    try:
                        ent_res = self.execute_with_retry(
                            lambda: run_entity_worker(segments, metadata, key_pool=key_pool, is_paid=is_paid, raw_analysis=raw_analysis),
                            task_name="entities",
                            job_id=job_id
                        )
                    except Exception as e:
                        ent_res = {"success": False, "error": str(e)}

                    if ent_res["success"]:
                        modules_status["entities"] = "COMPLETED"
                        modules_status["knowledge_graph"] = "COMPLETED"
                        with self.lock:
                            if job_id in self.jobs:
                                self.jobs[job_id]["modules"]["entities"] = ent_res["data"]["entities"]
                                self.jobs[job_id]["modules"]["knowledge_graph"] = ent_res["data"]["knowledge_graph"]
                        if isinstance(raw_analysis, dict):
                            raw_analysis["entities"] = ent_res["data"]["entities"]
                            raw_analysis["knowledge_graph"] = ent_res["data"]["knowledge_graph"]
                    else:
                        modules_status["entities"] = "FAILED"
                        modules_status["knowledge_graph"] = "FAILED"
                        failed_modules["entities"] = str(ent_res.get("error", "Entity worker failed"))
                        failed_modules["knowledge_graph"] = str(ent_res.get("error", "Knowledge graph worker failed"))
                        is_partial = True

                # 9. Stage 8: Grounded AI Verification & Guardrails (VALIDATING)
                modules_status["verification"] = "RUNNING"
                self.update_stage(job_id, 8, 'Validating evidence & guardrails', progress=90, module_status=modules_status)
                if simulate_failures.get("verification"):
                    modules_status["verification"] = "FAILED"
                    failed_modules["verification"] = "Simulated verification failure"
                    is_partial = True
                elif ai_failed:
                    modules_status["verification"] = "SKIPPED"
                    failed_modules["verification"] = "Skipped due to upstream AI analysis failure"
                    is_partial = True
                else:
                    try:
                        import services.verification_service as verification_service
                        from services.verification_service import (
                            verify_grounded_claims,
                            verify_grounded_insights,
                            validate_bloom_quiz,
                            validate_flashcards,
                            classify_contradictions,
                        )
                        verify_summary_fn = getattr(verification_service, "verify_summary_evidence", None)

                        duration_sec = transcript_data.get("duration_seconds", 7200) if transcript_data else 7200
                        channel_author = metadata.get("author", "") if metadata else ""

                        # A. Verify Grounded Claims
                        raw_claims = raw_analysis.get("claims", []) if isinstance(raw_analysis, dict) else []
                        used_takeaways_fallback = False
                        if not raw_claims and isinstance(raw_analysis, dict) and raw_analysis.get("key_takeaways"):
                            raw_claims = list(raw_analysis.get("key_takeaways", []))
                            used_takeaways_fallback = True

                        verified_claims, claim_stats = _call_with_supported_kwargs(
                            verify_grounded_claims,
                            claims=raw_claims,
                            transcript_segments=segments or [],
                            max_duration=duration_sec,
                            channel_author=channel_author,
                            is_synthesized_transcript=is_synthesized,
                        )
                        if isinstance(raw_analysis, dict):
                            raw_analysis["claims"] = verified_claims
                            raw_analysis["factual_claims"] = verified_claims
                            if used_takeaways_fallback:
                                raw_analysis["key_takeaways"] = verified_claims
                            elif raw_analysis.get("key_takeaways"):
                                grounded_takeaways, _ = _call_with_supported_kwargs(
                                    verify_grounded_claims,
                                    claims=list(raw_analysis["key_takeaways"]),
                                    transcript_segments=segments or [],
                                    max_duration=duration_sec,
                                    channel_author=channel_author,
                                    is_synthesized_transcript=is_synthesized,
                                )
                                raw_analysis["key_takeaways"] = grounded_takeaways

                        # Also ground insights if present
                        raw_insights = raw_analysis.get("insights", []) if isinstance(raw_analysis, dict) else []
                        if raw_insights:
                            grounded_insights, _ = _call_with_supported_kwargs(
                                verify_grounded_insights,
                                insights=raw_insights,
                                transcript_segments=segments or [],
                                max_duration=duration_sec,
                                channel_author=channel_author,
                                is_synthesized_transcript=is_synthesized,
                            )
                            if isinstance(raw_analysis, dict):
                                raw_analysis["insights"] = grounded_insights

                        # Verify executive summary sentences if M2 verify_summary_evidence is available
                        summary_verification = None
                        if callable(verify_summary_fn) and isinstance(raw_analysis, dict):
                            summary_txt = (raw_analysis.get("video_overview") or {}).get("summary", "")
                            summary_ev_links, summary_verification = _call_with_supported_kwargs(
                                verify_summary_fn,
                                summary_text=summary_txt,
                                transcript_segments=segments or [],
                                max_duration=duration_sec,
                                is_synthesized_transcript=is_synthesized,
                            )
                            raw_analysis.setdefault("video_overview", {})["evidence_links"] = summary_ev_links

                        # B. Validate Bloom Quiz & Flashcards
                        raw_learning = raw_analysis.get("learning", {}) if isinstance(raw_analysis, dict) else {}
                        raw_quiz = raw_learning.get("quiz", []) if isinstance(raw_learning, dict) else []
                        raw_flashcards = raw_learning.get("flashcards", []) if isinstance(raw_learning, dict) else []

                        validated_quiz, is_quiz_valid = validate_bloom_quiz(raw_quiz)
                        validated_flashcards, is_fc_valid = validate_flashcards(raw_flashcards)

                        if isinstance(raw_learning, dict):
                            raw_learning["quiz"] = validated_quiz
                            raw_learning["flashcards"] = validated_flashcards
                        if isinstance(raw_analysis, dict):
                            raw_analysis["learning"] = raw_learning
                            raw_analysis["quizzes"] = validated_quiz
                            raw_analysis["flashcards"] = validated_flashcards

                        # C. Classify Contradictions
                        raw_contradictions = raw_analysis.get("contradictions", []) if isinstance(raw_analysis, dict) else []
                        verified_contradictions = _call_with_supported_kwargs(
                            classify_contradictions,
                            contradictions=raw_contradictions,
                            transcript_segments=segments or [],
                            max_duration=duration_sec,
                            is_synthesized_transcript=is_synthesized,
                        )
                        if isinstance(raw_analysis, dict):
                            raw_analysis["contradictions"] = verified_contradictions

                        # D. Attach Verification Metadata
                        claim_rate = claim_stats.get("grounding_rate", 1.0) if claim_stats else 1.0
                        bloom_rate = 1.0 if is_quiz_valid else (round(len(validated_quiz) / max(1, len(raw_quiz)), 2) if raw_quiz else 1.0)

                        verification_metadata = {
                            "status": "COMPLETED",
                            "claim_verification_rate": claim_rate,
                            "bloom_validity_rate": bloom_rate,
                            "claims_verified_count": len(verified_claims),
                            "quiz_questions_validated": len(validated_quiz),
                            "contradictions_classified_count": len(verified_contradictions),
                            "verified_contradictions": verified_contradictions,
                            "contradiction_breakdown": {
                                "DIRECT_CONTRADICTION": sum(1 for c in verified_contradictions if c.get("classification") == "DIRECT_CONTRADICTION"),
                                "TEMPORAL_EVOLUTION": sum(1 for c in verified_contradictions if c.get("classification") == "TEMPORAL_EVOLUTION"),
                                "CONDITIONAL_QUALIFICATION": sum(1 for c in verified_contradictions if c.get("classification") == "CONDITIONAL_QUALIFICATION"),
                                "PERSPECTIVE_DIVERGENCE": sum(1 for c in verified_contradictions if c.get("classification") == "PERSPECTIVE_DIVERGENCE"),
                            },
                            "is_synthesized_transcript": is_synthesized,
                            "verified_at": datetime.utcnow().isoformat()
                        }
                        if summary_verification is not None:
                            verification_metadata["summary_verification"] = summary_verification

                        if isinstance(raw_analysis, dict):
                            raw_analysis["_verification"] = verification_metadata
                            raw_analysis["claim_verification_rate"] = claim_rate
                            raw_analysis["bloom_validity_rate"] = bloom_rate
                            raw_analysis["claims_verified_count"] = len(verified_claims)
                            raw_analysis["quiz_questions_validated"] = len(validated_quiz)
                            raw_analysis["contradictions_classified_count"] = len(verified_contradictions)
                            raw_analysis["contradiction_breakdown"] = verification_metadata["contradiction_breakdown"]
                            raw_analysis["verified_contradictions"] = verified_contradictions

                        modules_status["verification"] = "COMPLETED"

                        with self.lock:
                            if job_id in self.jobs:
                                self.jobs[job_id]["modules"]["claims"] = verified_claims
                                self.jobs[job_id]["modules"]["contradictions"] = verified_contradictions
                                self.jobs[job_id]["modules"]["learning"] = raw_learning
                                self.jobs[job_id]["modules"]["verification"] = verification_metadata
                                if raw_insights and isinstance(raw_analysis, dict) and "insights" in raw_analysis:
                                    self.jobs[job_id]["modules"]["insights"] = raw_analysis["insights"]

                    except Exception as e:
                        logger.error(f"Error during validation stage for job {job_id}: {e}")
                        modules_status["verification"] = "FAILED"
                        failed_modules["verification"] = str(e)
                        is_partial = True

                # 10. Stage 9: Export Worker (Non-essential Auxiliary) - non-terminal VALIDATING until complete_job()
                modules_status["export_pdf"] = "RUNNING"
                self.update_stage(job_id, 9, 'Preparing dashboard', progress=95, module_status=modules_status)
                if simulate_failures.get("export_pdf"):
                    modules_status["export_pdf"] = "FAILED"
                    failed_modules["export_pdf"] = "Simulated ReportLab worker memory error"
                    is_partial = True
                else:
                    try:
                        exp_res = self.execute_with_retry(
                            lambda: run_export_worker(raw_analysis, video_id, user_id=user_id, session_key=session_key),
                            task_name="export_pdf",
                            job_id=job_id
                        )
                    except Exception as e:
                        exp_res = {"success": False, "error": str(e)}

                    if exp_res["success"]:
                        modules_status["export_pdf"] = "COMPLETED"
                    else:
                        modules_status["export_pdf"] = "FAILED"
                        failed_modules["export_pdf"] = str(exp_res.get("error", "Export worker failed"))
                        is_partial = True

            except Exception as stage_err:
                logger.error(f"Unexpected downstream error in Stages 5-9 for job {job_id}: {stage_err}")
                is_partial = True
                for mod_name in ALL_MODULES:
                    cur_st = modules_status.get(mod_name)
                    if cur_st == "RUNNING":
                        modules_status[mod_name] = "FAILED"
                        failed_modules.setdefault(mod_name, str(stage_err))
                    elif cur_st == "PENDING":
                        modules_status[mod_name] = "SKIPPED"
                        failed_modules.setdefault(mod_name, f"Skipped due to downstream error: {stage_err}")
                if not isinstance(raw_analysis, dict):
                    raw_analysis = _ensure_complete_schema({}, duration_str, video_title, author_name)

            # 11. Final Polish, Relational Persistence & Completion
            if not isinstance(raw_analysis, dict):
                raw_analysis = _ensure_complete_schema({}, duration_str, video_title, author_name)
            raw_analysis.pop("_ai_failed", None)

            model_name = raw_analysis.get("_model_used") or ("None" if ai_failed else "Gemini AI")
            raw_analysis["_meta"] = {
                "video_id": video_id,
                "video_url": f"https://www.youtube.com/watch?v={video_id}",
                "thumbnail_url": thumbnail_url,
                "author": author_name,
                "title": video_title,
                "duration": duration_str,
                "duration_seconds": transcript_data.get("duration_seconds", 0),
                "tier": "Premium Intelligence" if is_paid else "Standard Analysis",
                "model_used": model_name,
                "is_premium": is_paid,
                "is_synthesized": is_synthesized
            }
            raw_analysis["_is_synthesized"] = is_synthesized
            raw_analysis["_transcript_sample"] = transcript_data.get("ui_sample", [])
            raw_analysis["_module_status"] = dict(modules_status)
            raw_analysis["module_status"] = dict(modules_status)
            raw_analysis["core_ready_count"] = _compute_core_ready_count(modules_status)
            raw_analysis["core_total_count"] = len(CORE_MODULES)
            raw_analysis["_partial"] = is_partial
            raw_analysis["is_partial"] = is_partial
            raw_analysis["_is_partial"] = is_partial
            raw_analysis["transcript_segments"] = segments

            with self.lock:
                current_modules = dict(self.jobs.get(job_id, {}).get("modules", {}))
            raw_analysis["modules"] = current_modules
            if failed_modules:
                raw_analysis["_error_details"] = dict(failed_modules)
                raw_analysis["failed_modules"] = dict(failed_modules)

            cred_res = _deduct_credits(exact_credits, reason='analysis')
            if not cred_res.get('allowed') and not cred_res.get('is_owner'):
                err_msg = cred_res.get('reason') or 'Insufficient credits'
                if proc_event_id:
                    update_processing_event(proc_event_id, status="failed", error_info=err_msg)
                self.fail_job(job_id, err_msg)
                return

            if (
                "error" not in raw_analysis
                and modules_status.get("transcript") == "COMPLETED"
                and modules_status.get("summary") == "COMPLETED"
            ):
                save_analysis(video_id, video_title, author_name, duration_str, raw_analysis, user_id, session_key)
            elif (
                "error" not in raw_analysis
                and modules_status.get("transcript") == "COMPLETED"
                and (user_id or session_key)
            ):
                try:
                    from services import storage_service
                    if hasattr(storage_service, 'ensure_user_dossier'):
                        storage_service.ensure_user_dossier(
                            video_id,
                            title=video_title,
                            author=author_name,
                            duration=duration_str,
                            analysis=raw_analysis,
                            user_id=user_id,
                            session_key=session_key,
                            is_public=0,
                        )
                except Exception as dos_err:
                    logger.warning(f"Partial dossier persistence note for {video_id}: {dos_err}")

            if proc_event_id:
                update_processing_event(proc_event_id, status="success", duration=duration_str, model_used=model_name)

            self.complete_job(job_id, raw_analysis, is_partial=is_partial, failed_modules=failed_modules)

        except Exception as e:
            if proc_event_id:
                update_processing_event(proc_event_id, status="failed", error_info=str(e))
            self.fail_job(job_id, e)
