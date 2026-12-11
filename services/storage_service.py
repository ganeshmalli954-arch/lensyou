import os
import sqlite3
import json
import uuid
import secrets
import string
from collections import OrderedDict
from datetime import datetime, date

def resolve_database_path() -> str:
    env_path = os.getenv('DATABASE_PATH')
    if env_path:
        return env_path
    if os.path.exists('/var/data'):
        if os.path.exists('/var/data/lensyou.db'):
            return '/var/data/lensyou.db'
        if os.path.exists('/var/data/videolens.db'):
            return '/var/data/videolens.db'
        return '/var/data/lensyou.db'
    return os.path.join(os.path.dirname(__file__), '..', 'data', 'videolens.db')

DB_PATH = resolve_database_path()

class BoundedCache(OrderedDict):
    def __init__(self, maxsize=20, *args, **kwargs):
        self.maxsize = maxsize
        super().__init__(*args, **kwargs)

    def __getitem__(self, key):
        value = super().__getitem__(key)
        self.move_to_end(key)
        return value

    def __setitem__(self, key, value):
        super().__setitem__(key, value)
        if len(self) > self.maxsize:
            oldest = next(iter(self))
            del self[oldest]

CACHE = BoundedCache(20)

def get_db():
    db_path = resolve_database_path()
    parent_dir = os.path.dirname(db_path)
    if parent_dir:
        os.makedirs(parent_dir, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=10.0)
    conn.row_factory = sqlite3.Row
    return conn

def init_relational_db(conn=None):
    """Initializes the 12 normalized relational tables in SQLite for LensYou architecture."""
    close_conn = False
    if conn is None:
        conn = get_db()
        close_conn = True
    try:
        c = conn.cursor()
        # 1. users
        c.execute('''
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                provider TEXT,
                provider_id TEXT,
                email TEXT,
                name TEXT,
                avatar_url TEXT,
                plan TEXT,
                quota_used INTEGER DEFAULT 0,
                quota_limit INTEGER DEFAULT 5,
                role TEXT DEFAULT 'user',
                login_count INTEGER DEFAULT 0,
                created_at TEXT,
                last_active TEXT,
                UNIQUE(provider, provider_id)
            )
        ''')
        c.execute('CREATE INDEX IF NOT EXISTS idx_users_email ON users(email)')

        # 2. videos (MUST include idx_videos_video_id and analysis_json)
        c.execute('''
            CREATE TABLE IF NOT EXISTS videos (
                id TEXT PRIMARY KEY,
                video_id TEXT NOT NULL,
                title TEXT,
                author TEXT,
                duration TEXT,
                analysis_json TEXT,
                user_id TEXT,
                session_key TEXT,
                is_public INTEGER DEFAULT 0,
                share_token TEXT,
                shared_at TEXT,
                is_seed INTEGER DEFAULT 0,
                created_at TEXT
            )
        ''')
        c.execute('CREATE INDEX IF NOT EXISTS idx_videos_video_id ON videos(video_id)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_videos_user ON videos(user_id)')

        # Safe idempotent migrations on existing videos table
        c.execute("PRAGMA table_info(videos)")
        video_cols = {row['name'] for row in c.fetchall()}
        if 'is_public' not in video_cols:
            c.execute('ALTER TABLE videos ADD COLUMN is_public INTEGER DEFAULT 0')
        if 'share_token' not in video_cols:
            c.execute('ALTER TABLE videos ADD COLUMN share_token TEXT')
        if 'shared_at' not in video_cols:
            c.execute('ALTER TABLE videos ADD COLUMN shared_at TEXT')
        if 'is_seed' not in video_cols:
            c.execute('ALTER TABLE videos ADD COLUMN is_seed INTEGER DEFAULT 0')

        # 2b. user_dossiers (per-user ownership, privacy & token-gated sharing)
        c.execute('''
            CREATE TABLE IF NOT EXISTS user_dossiers (
                id TEXT PRIMARY KEY,
                user_id TEXT,
                session_key TEXT,
                video_id TEXT NOT NULL,
                title TEXT,
                author TEXT,
                duration TEXT,
                analysis_json TEXT,
                is_public INTEGER DEFAULT 0,
                share_token TEXT,
                shared_at TEXT,
                created_at TEXT,
                updated_at TEXT
            )
        ''')
        c.execute('CREATE INDEX IF NOT EXISTS idx_user_dossiers_owner ON user_dossiers(user_id, video_id)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_user_dossiers_session ON user_dossiers(session_key, video_id)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_user_dossiers_token ON user_dossiers(share_token)')

        # 2c. credit_ledger (auditable usage-based credit transactions)
        c.execute('''
            CREATE TABLE IF NOT EXISTS credit_ledger (
                id TEXT PRIMARY KEY,
                user_id TEXT,
                session_key TEXT,
                delta INTEGER NOT NULL,
                balance_after INTEGER,
                reason TEXT NOT NULL,
                video_id TEXT,
                job_id TEXT,
                created_at TEXT
            )
        ''')
        c.execute('CREATE INDEX IF NOT EXISTS idx_credit_ledger_user ON credit_ledger(user_id, created_at)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_credit_ledger_session ON credit_ledger(session_key, created_at)')

        # Ensure anon_sessions exists even when init_relational_db() is called standalone
        c.execute('''
            CREATE TABLE IF NOT EXISTS anon_sessions (
                session_key TEXT PRIMARY KEY,
                quota_used INTEGER DEFAULT 0,
                created_at TEXT
            )
        ''')

        # 3. analysis_jobs
        c.execute('''
            CREATE TABLE IF NOT EXISTS analysis_jobs (
                id TEXT PRIMARY KEY,
                video_id TEXT NOT NULL,
                user_id TEXT,
                session_key TEXT,
                status TEXT NOT NULL DEFAULT 'QUEUED',
                stage INTEGER DEFAULT 0,
                stage_name TEXT DEFAULT 'queued',
                progress INTEGER DEFAULT 0,
                error TEXT,
                result_summary TEXT,
                modules_completed TEXT DEFAULT '[]',
                retry_count INTEGER DEFAULT 0,
                created_at TEXT,
                updated_at TEXT,
                completed_at TEXT
            )
        ''')
        c.execute('CREATE INDEX IF NOT EXISTS idx_analysis_jobs_video_id ON analysis_jobs(video_id)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_analysis_jobs_status ON analysis_jobs(status)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_analysis_jobs_user ON analysis_jobs(user_id)')

        # 4. transcript_segments
        c.execute('''
            CREATE TABLE IF NOT EXISTS transcript_segments (
                id TEXT PRIMARY KEY,
                video_id TEXT NOT NULL,
                segment_index INTEGER NOT NULL,
                start_seconds REAL NOT NULL,
                duration REAL NOT NULL,
                end_seconds REAL,
                text TEXT NOT NULL,
                speaker TEXT,
                is_synthesized INTEGER DEFAULT 0,
                created_at TEXT
            )
        ''')
        c.execute('CREATE INDEX IF NOT EXISTS idx_transcript_segments_vid ON transcript_segments(video_id)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_transcript_segments_time ON transcript_segments(video_id, start_seconds)')

        # 5. summaries
        c.execute('''
            CREATE TABLE IF NOT EXISTS summaries (
                id TEXT PRIMARY KEY,
                video_id TEXT NOT NULL,
                summary_type TEXT DEFAULT 'overview',
                content TEXT NOT NULL,
                key_takeaways TEXT,
                target_audience TEXT,
                sentiment TEXT,
                model_used TEXT,
                created_at TEXT
            )
        ''')
        c.execute('CREATE INDEX IF NOT EXISTS idx_summaries_video_id ON summaries(video_id)')

        # 6. chapters
        c.execute('''
            CREATE TABLE IF NOT EXISTS chapters (
                id TEXT PRIMARY KEY,
                video_id TEXT NOT NULL,
                chapter_index INTEGER NOT NULL,
                title TEXT NOT NULL,
                start_seconds REAL NOT NULL,
                end_seconds REAL,
                timestamp_label TEXT,
                summary TEXT,
                key_points TEXT,
                created_at TEXT
            )
        ''')
        c.execute('CREATE INDEX IF NOT EXISTS idx_chapters_video_id ON chapters(video_id)')

        # 7. claims
        c.execute('''
            CREATE TABLE IF NOT EXISTS claims (
                id TEXT PRIMARY KEY,
                video_id TEXT NOT NULL,
                claim_text TEXT NOT NULL,
                category TEXT DEFAULT 'factual',
                timestamp_label TEXT,
                start_seconds REAL,
                end_seconds REAL,
                confidence_score REAL DEFAULT 1.0,
                verified INTEGER DEFAULT 1,
                verification_note TEXT,
                transcript_segment_id TEXT,
                speaker TEXT,
                created_at TEXT
            )
        ''')
        c.execute('CREATE INDEX IF NOT EXISTS idx_claims_video_id ON claims(video_id)')

        # 8. entities
        c.execute('''
            CREATE TABLE IF NOT EXISTS entities (
                id TEXT PRIMARY KEY,
                video_id TEXT NOT NULL,
                name TEXT NOT NULL,
                entity_type TEXT DEFAULT 'Concept',
                description TEXT,
                relevance_score REAL DEFAULT 1.0,
                mention_count INTEGER DEFAULT 1,
                first_seen_seconds REAL,
                metadata_json TEXT,
                created_at TEXT
            )
        ''')
        c.execute('CREATE INDEX IF NOT EXISTS idx_entities_video_id ON entities(video_id)')

        # 9. flashcards
        c.execute('''
            CREATE TABLE IF NOT EXISTS flashcards (
                id TEXT PRIMARY KEY,
                video_id TEXT NOT NULL,
                card_index INTEGER,
                front TEXT NOT NULL,
                back TEXT NOT NULL,
                topic TEXT,
                difficulty TEXT DEFAULT 'medium',
                bloom_level TEXT,
                review_interval INTEGER DEFAULT 1,
                ease_factor REAL DEFAULT 2.5,
                created_at TEXT
            )
        ''')
        c.execute('CREATE INDEX IF NOT EXISTS idx_flashcards_video_id ON flashcards(video_id)')

        # 10. quizzes
        c.execute('''
            CREATE TABLE IF NOT EXISTS quizzes (
                id TEXT PRIMARY KEY,
                video_id TEXT NOT NULL,
                question_index INTEGER,
                bloom_level TEXT DEFAULT 'Understand',
                question TEXT NOT NULL,
                options_json TEXT NOT NULL,
                correct_index INTEGER NOT NULL,
                explanation TEXT,
                timestamp_label TEXT,
                created_at TEXT
            )
        ''')
        c.execute('CREATE INDEX IF NOT EXISTS idx_quizzes_video_id ON quizzes(video_id)')

        # 11. exports
        c.execute('''
            CREATE TABLE IF NOT EXISTS exports (
                id TEXT PRIMARY KEY,
                video_id TEXT NOT NULL,
                user_id TEXT,
                session_key TEXT,
                export_type TEXT NOT NULL,
                file_path TEXT,
                file_size INTEGER,
                status TEXT DEFAULT 'completed',
                created_at TEXT
            )
        ''')
        c.execute('CREATE INDEX IF NOT EXISTS idx_exports_video_id ON exports(video_id)')

        # 12. usage_logs
        c.execute('''
            CREATE TABLE IF NOT EXISTS usage_logs (
                id TEXT PRIMARY KEY,
                user_id TEXT,
                session_key TEXT,
                ip_address TEXT,
                action TEXT NOT NULL,
                video_id TEXT,
                video_duration_seconds INTEGER,
                tokens_used INTEGER DEFAULT 0,
                plan TEXT,
                status TEXT DEFAULT 'allowed',
                details TEXT,
                created_at TEXT
            )
        ''')
        c.execute('CREATE INDEX IF NOT EXISTS idx_usage_logs_user ON usage_logs(user_id)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_usage_logs_ip ON usage_logs(ip_address)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_usage_logs_created ON usage_logs(created_at)')

        conn.commit()
    finally:
        if close_conn:
            conn.close()

def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    with get_db() as conn:
        init_relational_db(conn)
        c = conn.cursor()
        c.execute('''
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                provider TEXT,
                provider_id TEXT,
                email TEXT,
                name TEXT,
                avatar_url TEXT,
                plan TEXT,
                quota_used INTEGER DEFAULT 0,
                quota_limit INTEGER DEFAULT 5,
                created_at TEXT,
                last_active TEXT,
                UNIQUE(provider, provider_id)
            )
        ''')
        c.execute('''
            CREATE TABLE IF NOT EXISTS anon_sessions (
                session_key TEXT PRIMARY KEY,
                quota_used INTEGER DEFAULT 0,
                created_at TEXT
            )
        ''')
        c.execute('''
            CREATE TABLE IF NOT EXISTS videos (
                id TEXT PRIMARY KEY,
                video_id TEXT,
                title TEXT,
                author TEXT,
                duration TEXT,
                analysis_json TEXT,
                user_id TEXT,
                session_key TEXT,
                is_seed INTEGER DEFAULT 0,
                created_at TEXT
            )
        ''')
        c.execute('''
            CREATE TABLE IF NOT EXISTS redemption_codes (
                code TEXT PRIMARY KEY,
                plan TEXT,
                quota_grant INTEGER,
                used BOOLEAN DEFAULT 0,
                used_by TEXT,
                used_at TEXT,
                created_at TEXT
            )
        ''')
        c.execute('''
            CREATE TABLE IF NOT EXISTS api_key_stats (
                key_index INTEGER PRIMARY KEY,
                key_prefix TEXT,
                requests_today INTEGER DEFAULT 0,
                tokens_used_today INTEGER DEFAULT 0,
                last_error TEXT,
                last_used TEXT,
                status TEXT
            )
        ''')
        c.execute('''
            CREATE TABLE IF NOT EXISTS app_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                level TEXT,
                message TEXT,
                source TEXT,
                created_at TEXT
            )
        ''')
        c.execute('''
            CREATE TABLE IF NOT EXISTS user_activity_history (
                id TEXT PRIMARY KEY,
                user_id TEXT,
                session_key TEXT,
                content_id TEXT,
                content_title TEXT,
                content_type TEXT DEFAULT 'YouTube Video',
                action TEXT,
                status TEXT,
                query TEXT,
                plan_at_time TEXT,
                usage_amount INTEGER DEFAULT 1,
                duration TEXT,
                model_used TEXT,
                error_info TEXT,
                created_at TEXT
            )
        ''')
        c.execute('CREATE INDEX IF NOT EXISTS idx_uah_user ON user_activity_history(user_id)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_uah_content ON user_activity_history(content_id)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_uah_action ON user_activity_history(action)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_uah_created ON user_activity_history(created_at)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_videos_video_id ON videos(video_id)')

        c.execute('''
            CREATE TABLE IF NOT EXISTS payments (
                id TEXT PRIMARY KEY,
                user_id TEXT,
                payment_id TEXT,
                order_id TEXT,
                amount INTEGER,
                currency TEXT DEFAULT 'INR',
                plan TEXT,
                status TEXT,
                provider TEXT,
                created_at TEXT
            )
        ''')
        c.execute('CREATE INDEX IF NOT EXISTS idx_payments_user ON payments(user_id)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_payments_created ON payments(created_at)')

        c.execute('''
            CREATE TABLE IF NOT EXISTS system_settings (
                key TEXT PRIMARY KEY,
                value TEXT,
                updated_at TEXT
            )
        ''')

        c.execute('''
            CREATE TABLE IF NOT EXISTS notifications (
                id TEXT PRIMARY KEY,
                user_id TEXT,
                title TEXT,
                message TEXT,
                link TEXT,
                type TEXT,
                created_at TEXT,
                is_read INTEGER DEFAULT 0
            )
        ''')
        c.execute('CREATE INDEX IF NOT EXISTS idx_notif_user ON notifications(user_id)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_notif_created ON notifications(created_at)')

        conn.commit()
        # Migrations: add columns if missing
        try:
            c.execute('ALTER TABLE users ADD COLUMN login_count INTEGER DEFAULT 0')
            conn.commit()
        except Exception:
            pass  # Column already exists
        try:
            c.execute("ALTER TABLE users ADD COLUMN role TEXT DEFAULT 'user'")
            conn.commit()
        except Exception:
            pass  # Column already exists
        try:
            c.execute('ALTER TABLE videos ADD COLUMN is_seed INTEGER DEFAULT 0')
            conn.commit()
        except Exception:
            pass  # Column already exists

        # Backfill user_activity_history from videos if empty
        try:
            c.execute('SELECT COUNT(*) as count FROM user_activity_history')
            if c.fetchone()['count'] == 0:
                c.execute('SELECT id, video_id, title, duration, user_id, session_key, created_at FROM videos')
                rows = c.fetchall()
                for r in rows:
                    act_id = str(uuid.uuid4())
                    c.execute('''
                        INSERT INTO user_activity_history (id, user_id, session_key, content_id, content_title, content_type, action, status, query, plan_at_time, duration, created_at)
                        VALUES (?, ?, ?, ?, ?, 'YouTube Video', 'process', 'success', ?, 'free', ?, ?)
                    ''', (act_id, r['user_id'], r['session_key'], r['video_id'], r['title'] or r['video_id'], r['video_id'], r['duration'], r['created_at']))
                conn.commit()
        except Exception as e:
            print(f"Backfill notice: {e}")

def log_event(level, message, source='app'):
    with get_db() as conn:
        c = conn.cursor()
        c.execute('INSERT INTO app_logs (level, message, source, created_at) VALUES (?, ?, ?, ?)',
                  (level, message, source, datetime.utcnow().isoformat()))
        conn.commit()

def get_logs(limit=200) -> list:
    with get_db() as conn:
        c = conn.cursor()
        c.execute('SELECT * FROM app_logs ORDER BY created_at DESC LIMIT ?', (limit,))
        return [dict(row) for row in c.fetchall()]

def save_analysis_modular(video_id: str, modules: dict, user_id: str = None, session_key: str = None) -> bool:
    """Persists modular analysis records into relational tables in SQLite."""
    if not video_id or not isinstance(modules, dict):
        return False
    now = datetime.utcnow().isoformat()
    try:
        with get_db() as conn:
            c = conn.cursor()
            
            # 1. Summaries
            overview = modules.get('video_overview') or {}
            summary_content = overview.get('summary') if isinstance(overview, dict) else (modules.get('summary') or "")
            takeaways = modules.get('key_takeaways') or []
            target_aud = overview.get('target_audience', '') if isinstance(overview, dict) else ""
            sentiment = overview.get('sentiment_label', '') if isinstance(overview, dict) else ""
            model_used = modules.get('_meta', {}).get('model_used', '') if isinstance(modules.get('_meta'), dict) else ""
            
            if summary_content or takeaways:
                c.execute('DELETE FROM summaries WHERE video_id = ?', (video_id,))
                sum_id = f"sum_{video_id}_{uuid.uuid4().hex[:8]}"
                c.execute('''
                    INSERT INTO summaries (id, video_id, summary_type, content, key_takeaways, target_audience, sentiment, model_used, created_at)
                    VALUES (?, ?, 'overview', ?, ?, ?, ?, ?, ?)
                ''', (sum_id, video_id, str(summary_content), json.dumps(takeaways), target_aud, sentiment, model_used, now))

            # 2. Chapters
            raw_chapters = modules.get('chapters') or modules.get('timeline') or modules.get('timestamped_chapters') or []
            if isinstance(raw_chapters, list) and raw_chapters:
                c.execute('DELETE FROM chapters WHERE video_id = ?', (video_id,))
                for idx, chap in enumerate(raw_chapters):
                    chap_id = f"chap_{video_id}_{idx}"
                    title = chap.get('title') or chap.get('highlight') or f"Chapter {idx+1}"
                    sec = chap.get('seconds') or 0.0
                    end_sec = chap.get('end_seconds')
                    ts_label = chap.get('time') or chap.get('timestamp') or ""
                    summary = chap.get('summary') or ""
                    kp = json.dumps(chap.get('key_points', []))
                    c.execute('''
                        INSERT INTO chapters (id, video_id, chapter_index, title, start_seconds, end_seconds, timestamp_label, summary, key_points, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ''', (chap_id, video_id, idx, title, float(sec), float(end_sec) if end_sec is not None else None, str(ts_label), summary, kp, now))

            # 3. Claims
            raw_claims = modules.get('factual_claims') or modules.get('claims') or []
            if isinstance(raw_claims, list) and raw_claims:
                c.execute('DELETE FROM claims WHERE video_id = ?', (video_id,))
                for idx, clm in enumerate(raw_claims):
                    claim_id = f"claim_{video_id}_{idx}"
                    text = clm.get('claim') or clm.get('claim_text') or str(clm)
                    cat = clm.get('category', 'factual')
                    ts_label = clm.get('timestamp') or clm.get('time') or ""
                    sec = clm.get('seconds') or 0.0
                    end_sec = clm.get('end_seconds')
                    conf = clm.get('confidence_score', 1.0)
                    if isinstance(conf, str):
                        try:
                            conf = float(conf.replace('%', '')) / 100.0 if '%' in conf else float(conf)
                        except Exception:
                            conf = 1.0
                    verified = 1 if clm.get('verified', True) else 0
                    note = clm.get('verification_note', '')
                    seg_id = clm.get('transcript_segment_id')
                    speaker = clm.get('speaker', '')
                    c.execute('''
                        INSERT INTO claims (id, video_id, claim_text, category, timestamp_label, start_seconds, end_seconds, confidence_score, verified, verification_note, transcript_segment_id, speaker, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ''', (claim_id, video_id, text, cat, str(ts_label), float(sec), float(end_sec) if end_sec is not None else None, float(conf), verified, note, seg_id, speaker, now))

            # 4. Entities
            raw_entities = modules.get('key_concepts') or modules.get('entities') or []
            if isinstance(raw_entities, dict) and 'nodes' in raw_entities:
                raw_entities = raw_entities['nodes']
            if isinstance(raw_entities, list) and raw_entities:
                c.execute('DELETE FROM entities WHERE video_id = ?', (video_id,))
                for idx, ent in enumerate(raw_entities):
                    ent_id = f"ent_{video_id}_{idx}"
                    name = ent.get('concept') or ent.get('name') or ent.get('id') or f"Entity {idx+1}"
                    etype = ent.get('type') or ent.get('entity_type', 'Concept')
                    desc = ent.get('explanation') or ent.get('description', '')
                    rel = ent.get('relevance_score', 1.0)
                    mcount = ent.get('mention_count', 1)
                    first_sec = ent.get('first_seen_seconds')
                    c.execute('''
                        INSERT INTO entities (id, video_id, name, entity_type, description, relevance_score, mention_count, first_seen_seconds, metadata_json, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ''', (ent_id, video_id, name, etype, desc, float(rel), int(mcount), float(first_sec) if first_sec is not None else None, json.dumps(ent), now))

            # 5. Flashcards
            raw_learning = modules.get('learning') or {}
            raw_cards = raw_learning.get('flashcards') or modules.get('flashcards') or []
            if isinstance(raw_cards, list) and raw_cards:
                c.execute('DELETE FROM flashcards WHERE video_id = ?', (video_id,))
                for idx, fc in enumerate(raw_cards):
                    fc_id = f"fc_{video_id}_{idx}"
                    front = fc.get('front') or fc.get('question') or ""
                    back = fc.get('back') or fc.get('answer') or ""
                    topic = fc.get('topic', '')
                    diff = fc.get('difficulty', 'medium')
                    bloom = fc.get('bloom_level', '')
                    c.execute('''
                        INSERT INTO flashcards (id, video_id, card_index, front, back, topic, difficulty, bloom_level, review_interval, ease_factor, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, 2.5, ?)
                    ''', (fc_id, video_id, idx, front, back, topic, diff, bloom, now))

            # 6. Quizzes
            raw_quiz = raw_learning.get('quiz') or modules.get('quizzes') or []
            if isinstance(raw_quiz, list) and raw_quiz:
                c.execute('DELETE FROM quizzes WHERE video_id = ?', (video_id,))
                for idx, qz in enumerate(raw_quiz):
                    qz_id = f"quiz_{video_id}_{idx}"
                    q_text = qz.get('question') or ""
                    opts = qz.get('options') or []
                    corr = qz.get('correct_index', 0)
                    exp = qz.get('explanation', '')
                    bloom = qz.get('bloom_level', 'Understand')
                    ts = qz.get('timestamp', '')
                    c.execute('''
                        INSERT INTO quizzes (id, video_id, question_index, bloom_level, question, options_json, correct_index, explanation, timestamp_label, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ''', (qz_id, video_id, idx, bloom, q_text, json.dumps(opts), int(corr), exp, str(ts), now))

            # 7. Transcript segments
            raw_segments = modules.get('transcript_segments') or modules.get('transcript') or []
            if isinstance(raw_segments, dict) and 'segments' in raw_segments:
                raw_segments = raw_segments['segments']
            if isinstance(raw_segments, list) and raw_segments:
                c.execute('DELETE FROM transcript_segments WHERE video_id = ?', (video_id,))
                mod_synth = bool(
                    modules.get('_is_synthesized')
                    or (modules.get('_meta') or {}).get('is_synthesized')
                )
                for idx, seg in enumerate(raw_segments):
                    seg_id = f"seg_{video_id}_{idx}"
                    start = float(seg.get('start', 0.0))
                    dur = float(seg.get('duration', 0.0))
                    end = float(start + dur)
                    txt = seg.get('text', '')
                    spk = seg.get('speaker', '')
                    synth = 1 if (mod_synth or seg.get('is_synthesized')) else 0
                    c.execute('''
                        INSERT INTO transcript_segments (id, video_id, segment_index, start_seconds, duration, end_seconds, text, speaker, is_synthesized, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ''', (seg_id, video_id, idx, start, dur, end, txt, spk, synth, now))

            conn.commit()
            return True
    except Exception as e:
        print(f"  [Modular Save Error]: {e}", flush=True)
        return False

def get_modular_analysis(video_id: str) -> dict | None:
    """Reconstructs complete analysis dictionary from 12 normalized relational tables."""
    if not video_id:
        return None
    try:
        with get_db() as conn:
            c = conn.cursor()
            c.execute('SELECT * FROM videos WHERE video_id = ? ORDER BY created_at DESC LIMIT 1', (video_id,))
            v_row = c.fetchone()
            
            # Base data from videos table if analysis_json exists
            base_data = {}
            if v_row and v_row['analysis_json']:
                try:
                    base_data = json.loads(v_row['analysis_json'])
                except Exception:
                    base_data = {}

            # Fetch summaries
            c.execute('SELECT * FROM summaries WHERE video_id = ? ORDER BY created_at DESC LIMIT 1', (video_id,))
            s_row = c.fetchone()
            if s_row:
                if 'video_overview' not in base_data:
                    base_data['video_overview'] = {}
                base_data['video_overview']['summary'] = s_row['content']
                base_data['video_overview']['target_audience'] = s_row['target_audience']
                base_data['video_overview']['sentiment_label'] = s_row['sentiment']
                if s_row['key_takeaways']:
                    try:
                        base_data['key_takeaways'] = json.loads(s_row['key_takeaways'])
                    except Exception:
                        pass

            # Fetch chapters
            c.execute('SELECT * FROM chapters WHERE video_id = ? ORDER BY chapter_index ASC, start_seconds ASC', (video_id,))
            c_rows = c.fetchall()
            if c_rows:
                timeline = []
                for cr in c_rows:
                    kp = []
                    if cr['key_points']:
                        try:
                            kp = json.loads(cr['key_points'])
                        except Exception:
                            pass
                    timeline.append({
                        'title': cr['title'],
                        'time': cr['timestamp_label'],
                        'seconds': cr['start_seconds'],
                        'end_seconds': cr['end_seconds'],
                        'summary': cr['summary'],
                        'key_points': kp
                    })
                base_data['timeline'] = timeline
                base_data['chapters'] = timeline

            # Fetch claims
            c.execute('SELECT * FROM claims WHERE video_id = ? ORDER BY start_seconds ASC', (video_id,))
            cl_rows = c.fetchall()
            if cl_rows:
                claims = []
                for cl in cl_rows:
                    claims.append({
                        'id': cl['id'],
                        'claim': cl['claim_text'],
                        'claim_text': cl['claim_text'],
                        'category': cl['category'],
                        'timestamp': cl['timestamp_label'],
                        'seconds': cl['start_seconds'],
                        'end_seconds': cl['end_seconds'],
                        'confidence_score': cl['confidence_score'],
                        'verified': bool(cl['verified']),
                        'verification_note': cl['verification_note'],
                        'transcript_segment_id': cl['transcript_segment_id'],
                        'speaker': cl['speaker']
                    })
                base_data['factual_claims'] = claims

            # Fetch entities
            c.execute('SELECT * FROM entities WHERE video_id = ? ORDER BY relevance_score DESC', (video_id,))
            e_rows = c.fetchall()
            if e_rows:
                entities = []
                for er in e_rows:
                    entities.append({
                        'concept': er['name'],
                        'name': er['name'],
                        'type': er['entity_type'],
                        'explanation': er['description'],
                        'relevance_score': er['relevance_score'],
                        'mention_count': er['mention_count'],
                        'first_seen_seconds': er['first_seen_seconds']
                    })
                base_data['key_concepts'] = entities

            # Fetch flashcards and quizzes
            c.execute('SELECT * FROM flashcards WHERE video_id = ? ORDER BY card_index ASC', (video_id,))
            fc_rows = c.fetchall()
            c.execute('SELECT * FROM quizzes WHERE video_id = ? ORDER BY question_index ASC', (video_id,))
            qz_rows = c.fetchall()

            if fc_rows or qz_rows:
                if 'learning' not in base_data:
                    base_data['learning'] = {}
                if fc_rows:
                    cards = []
                    for fcr in fc_rows:
                        cards.append({
                            'front': fcr['front'],
                            'back': fcr['back'],
                            'topic': fcr['topic'],
                            'difficulty': fcr['difficulty'],
                            'bloom_level': fcr['bloom_level']
                        })
                    base_data['learning']['flashcards'] = cards
                    base_data['flashcards'] = cards
                if qz_rows:
                    quizzes = []
                    for qzr in qz_rows:
                        opts = []
                        if qzr['options_json']:
                            try:
                                opts = json.loads(qzr['options_json'])
                            except Exception:
                                pass
                        quizzes.append({
                            'question': qzr['question'],
                            'options': opts,
                            'correct_index': qzr['correct_index'],
                            'explanation': qzr['explanation'],
                            'bloom_level': qzr['bloom_level'],
                            'timestamp': qzr['timestamp_label']
                        })
                    base_data['learning']['quiz'] = quizzes
                    base_data['quizzes'] = quizzes

            # Fetch transcript segments
            c.execute('SELECT * FROM transcript_segments WHERE video_id = ? ORDER BY segment_index ASC, start_seconds ASC', (video_id,))
            seg_rows = c.fetchall()
            if seg_rows:
                segments = []
                for sr in seg_rows:
                    seg_id = sr['id'] if 'id' in sr.keys() else f"seg_{video_id}_{sr.get('segment_index', 0)}"
                    segments.append({
                        'id': seg_id,
                        'segment_id': seg_id,
                        'text': sr['text'],
                        'start': sr['start_seconds'],
                        'duration': sr['duration'],
                        'end': sr['end_seconds'],
                        'speaker': sr['speaker'],
                        'is_synthesized': bool(sr['is_synthesized'])
                    })
                base_data['transcript_segments'] = segments
                if any(s.get('is_synthesized') for s in segments):
                    base_data['_is_synthesized'] = True

            if not base_data and not v_row:
                return None

            # Ensure _meta is set
            if '_meta' not in base_data and v_row:
                base_data['_meta'] = {
                    'video_id': v_row['video_id'],
                    'title': v_row['title'],
                    'author': v_row['author'],
                    'duration': v_row['duration']
                }

            return base_data if base_data else None
    except Exception as e:
        print(f"  [Modular Retrieval Error]: {e}", flush=True)
        return None

def _extract_meta_fields(analysis, title="", author="", duration=""):
    if isinstance(analysis, dict):
        meta = analysis.get('_meta') or {}
        overview = analysis.get('video_overview') or {}
        if not title:
            title = meta.get('title') or overview.get('title', '')
        if not author:
            author = meta.get('author') or overview.get('channel', '')
        if not duration:
            duration = meta.get('duration') or overview.get('estimated_duration', '')
    return title or "", author or "", duration or ""


def ensure_user_dossier(video_id: str, title="", author: str = "", duration: str = "", analysis: dict = None, user_id: str = None, session_key: str = None, data: dict = None, is_public: int = 0) -> str:
    """
    Upserts a per-user/per-guest ownership row in user_dossiers (private by default: is_public=0).
    Supports both ensure_user_dossier(video_id, analysis_dict, user_id=..., session_key=...)
    and ensure_user_dossier(video_id, user_id=..., session_key=..., data=...).
    """
    if not video_id or (not user_id and not session_key):
        return ""
    if isinstance(title, dict) and analysis is None and data is None:
        analysis = title
        title = ""
    if analysis is None and isinstance(data, dict):
        analysis = data
    if analysis is None:
        analysis = get_cached_analysis(video_id) or {}

    title, author, duration = _extract_meta_fields(analysis, title, author, duration)
    raw_json = json.dumps(analysis) if isinstance(analysis, dict) and analysis else None
    now_str = datetime.utcnow().isoformat()
    pub_flag = 1 if is_public else 0

    try:
        with get_db() as conn:
            c = conn.cursor()
            if user_id:
                c.execute('''
                    SELECT id FROM user_dossiers
                    WHERE video_id = ? AND user_id = ?
                    ORDER BY updated_at DESC LIMIT 1
                ''', (video_id, user_id))
            else:
                c.execute('''
                    SELECT id FROM user_dossiers
                    WHERE video_id = ? AND session_key = ? AND (user_id IS NULL OR user_id = '')
                    ORDER BY updated_at DESC LIMIT 1
                ''', (video_id, session_key))
            existing = c.fetchone()
            if existing:
                c.execute('''
                    UPDATE user_dossiers
                    SET title = COALESCE(NULLIF(?, ''), title),
                        author = COALESCE(NULLIF(?, ''), author),
                        duration = COALESCE(NULLIF(?, ''), duration),
                        analysis_json = COALESCE(?, analysis_json),
                        updated_at = ?
                    WHERE id = ?
                ''', (title, author, duration, raw_json, now_str, existing['id']))
                conn.commit()
                return existing['id']

            dossier_id = f"dos_{uuid.uuid4().hex[:12]}"
            c.execute('''
                INSERT INTO user_dossiers (
                    id, user_id, session_key, video_id, title, author, duration,
                    analysis_json, is_public, share_token, shared_at, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?)
            ''', (dossier_id, user_id, session_key, video_id, title, author, duration, raw_json, pub_flag, now_str, now_str))
            conn.commit()
            return dossier_id
    except Exception as e:
        print(f"  [User Dossier Upsert Error]: {e}", flush=True)
        return ""


def _is_poisoned_cached_payload(data) -> bool:
    if not isinstance(data, dict) or not data:
        return True
    if "error" in data:
        return True
    mod_status = data.get("_module_status") or data.get("module_status") or {}
    if isinstance(mod_status, dict):
        if mod_status.get("transcript") == "FAILED" or mod_status.get("summary") == "FAILED":
            return True
    return False


def save_cached_analysis(video_id: str, title: str = "", author: str = "", duration: str = "", analysis: dict = None, user_id: str = None, session_key: str = None, **kwargs) -> str:
    """Save completed video analysis to SQLite database for instant caching and scoped ownership.
    Saves both the relational records, videos.analysis_json, and user_dossiers (is_public=0)."""
    if not video_id:
        return ""
    if isinstance(title, dict) and analysis is None:
        analysis = title
        title = ""
    if not analysis:
        return ""
    title, author, duration = _extract_meta_fields(analysis, title, author, duration)

    CACHE[video_id] = analysis
    record_id = str(uuid.uuid4())
    now_str = datetime.utcnow().isoformat()
    clean_uid = user_id or None
    clean_skey = session_key or None
    try:
        raw_json = json.dumps(analysis)
        with get_db() as conn:
            c = conn.cursor()
            c.execute('SELECT id, user_id, session_key, is_seed FROM videos WHERE video_id = ?', (video_id,))
            existing = c.fetchone()
            if existing:
                has_owner = bool(existing['user_id'] or existing['session_key'])
                if not has_owner:
                    # Unowned seed row: allow claiming user_id/session_key (test_08 compat)
                    # while keeping is_seed=1 so public_seed access remains intact (test_r5_01).
                    c.execute('''
                        UPDATE videos
                        SET title = ?, author = ?, duration = ?, analysis_json = ?,
                            user_id = COALESCE(?, user_id), session_key = COALESCE(?, session_key),
                            is_public = COALESCE(is_public, 0),
                            is_seed = 1,
                            created_at = ?
                        WHERE video_id = ?
                    ''', (title, author, duration, raw_json, clean_uid, clean_skey, now_str, video_id))
                else:
                    # Already owned: never overwrite owner or sharing metadata across users.
                    c.execute('''
                        UPDATE videos
                        SET title = ?, author = ?, duration = ?, analysis_json = ?,
                            created_at = ?
                        WHERE video_id = ?
                    ''', (title, author, duration, raw_json, now_str, video_id))
                ret_id = existing['id']
            else:
                is_seed_val = 1 if (clean_uid is None and clean_skey is None) else 0
                c.execute('''
                    INSERT INTO videos (id, video_id, title, author, duration, analysis_json, user_id, session_key, is_public, is_seed, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                ''', (record_id, video_id, title, author, duration, raw_json, clean_uid, clean_skey, is_seed_val, now_str))
                ret_id = record_id
            conn.commit()

        # Save into normalized relational tables
        save_analysis_modular(video_id, analysis, user_id=clean_uid, session_key=clean_skey)

        # Upsert private user_dossiers ownership record whenever user_id or session_key is present
        if clean_uid or clean_skey:
            ensure_user_dossier(
                video_id,
                title=title,
                author=author,
                duration=duration,
                analysis=analysis,
                user_id=clean_uid,
                session_key=clean_skey,
                is_public=0,
            )

        return ret_id
    except Exception as e:
        print(f"  [Cache Save Error]: {e}", flush=True)
        return ""

save_analysis = save_cached_analysis

def get_cached_analysis(video_id: str) -> dict | None:
    """Retrieve cached analysis JSON from memory or SQLite database. Zero network calls or Gemini API tokens needed."""
    if not video_id:
        return None
    if video_id in CACHE:
        mem_data = CACHE[video_id]
        if not _is_poisoned_cached_payload(mem_data):
            return mem_data
        CACHE.pop(video_id, None)
    try:
        with get_db() as conn:
            c = conn.cursor()
            c.execute('SELECT analysis_json FROM videos WHERE video_id = ? ORDER BY created_at DESC LIMIT 1', (video_id,))
            row = c.fetchone()
            if row and row['analysis_json']:
                data = json.loads(row['analysis_json'])
                if not _is_poisoned_cached_payload(data):
                    CACHE[video_id] = data
                    return data
            c.execute('SELECT analysis_json FROM user_dossiers WHERE video_id = ? AND analysis_json IS NOT NULL ORDER BY updated_at DESC LIMIT 1', (video_id,))
            d_row = c.fetchone()
            if d_row and d_row['analysis_json']:
                data = json.loads(d_row['analysis_json'])
                if not _is_poisoned_cached_payload(data):
                    CACHE[video_id] = data
                    return data
        # Fallback to modular reconstruction if analysis_json missing
        modular_data = get_modular_analysis(video_id)
        if modular_data and not _is_poisoned_cached_payload(modular_data):
            CACHE[video_id] = modular_data
            return modular_data
    except Exception as e:
        print(f"  [Cache Retrieval Error]: {e}", flush=True)
    return None

get_analysis = get_cached_analysis


def _decode_dossier_row(row, video_id: str) -> dict | None:
    if row is not None:
        raw = row['analysis_json'] if 'analysis_json' in row.keys() else None
        if raw:
            try:
                data = json.loads(raw)
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
    return get_modular_analysis(video_id) or get_cached_analysis(video_id)


def can_access_dossier(video_id: str, user_id: str = None, ownership_key: str = None, share_token: str = None) -> tuple:
    """
    Enforces strict per-account / per-guest isolation and token-gated sharing for video dossiers.
    Returns: (allowed: bool, dossier_data: dict | None, access_mode: str)
    access_mode in {'owner', 'shared_token', 'public_seed', 'forbidden', 'not_found'}.
    """
    if not video_id:
        return False, None, 'not_found'
    clean_token = share_token.strip() if isinstance(share_token, str) and share_token.strip() else None

    try:
        with get_db() as conn:
            c = conn.cursor()

            # 1. Owner match in user_dossiers
            if user_id:
                c.execute('''
                    SELECT * FROM user_dossiers
                    WHERE video_id = ? AND user_id = ?
                    ORDER BY updated_at DESC LIMIT 1
                ''', (video_id, user_id))
                row = c.fetchone()
                if row:
                    return True, _decode_dossier_row(row, video_id), 'owner'
            elif ownership_key:
                c.execute('''
                    SELECT * FROM user_dossiers
                    WHERE video_id = ? AND session_key = ? AND (user_id IS NULL OR user_id = '')
                    ORDER BY updated_at DESC LIMIT 1
                ''', (video_id, ownership_key))
                row = c.fetchone()
                if row:
                    return True, _decode_dossier_row(row, video_id), 'owner'

            # 2. Owner match in videos (backward compat for rows without user_dossiers)
            if user_id:
                c.execute('''
                    SELECT * FROM videos
                    WHERE video_id = ? AND user_id = ?
                    ORDER BY created_at DESC LIMIT 1
                ''', (video_id, user_id))
                v_row = c.fetchone()
                if v_row:
                    return True, _decode_dossier_row(v_row, video_id), 'owner'
            elif ownership_key:
                c.execute('''
                    SELECT * FROM videos
                    WHERE video_id = ? AND session_key = ? AND (user_id IS NULL OR user_id = '')
                    ORDER BY created_at DESC LIMIT 1
                ''', (video_id, ownership_key))
                v_row = c.fetchone()
                if v_row:
                    return True, _decode_dossier_row(v_row, video_id), 'owner'

            # 3. Valid secret share_token match
            if clean_token:
                c.execute('''
                    SELECT * FROM user_dossiers
                    WHERE video_id = ? AND share_token = ?
                    LIMIT 1
                ''', (video_id, clean_token))
                t_row = c.fetchone()
                if t_row:
                    return True, _decode_dossier_row(t_row, video_id), 'shared_token'

                c.execute('''
                    SELECT * FROM videos
                    WHERE video_id = ? AND share_token = ?
                    LIMIT 1
                ''', (video_id, clean_token))
                tv_row = c.fetchone()
                if tv_row:
                    return True, _decode_dossier_row(tv_row, video_id), 'shared_token'

            # 4. Explicit public listing (is_public = 1)
            c.execute('''
                SELECT * FROM user_dossiers
                WHERE video_id = ? AND COALESCE(is_public, 0) = 1
                ORDER BY updated_at DESC LIMIT 1
            ''', (video_id,))
            pub_d = c.fetchone()
            if pub_d:
                return True, _decode_dossier_row(pub_d, video_id), 'public_seed'

            c.execute('''
                SELECT * FROM videos
                WHERE video_id = ? AND COALESCE(is_public, 0) = 1
                ORDER BY created_at DESC LIMIT 1
            ''', (video_id,))
            pub_v = c.fetchone()
            if pub_v:
                return True, _decode_dossier_row(pub_v, video_id), 'public_seed'

            # 5. Legacy / unowned seed row in videos (is_seed = 1 or user_id/session_key unowned)
            c.execute('''
                SELECT * FROM videos
                WHERE video_id = ?
                  AND (
                      COALESCE(is_seed, 0) = 1
                      OR ((user_id IS NULL OR user_id = '') AND (session_key IS NULL OR session_key = ''))
                  )
                ORDER BY created_at DESC LIMIT 1
            ''', (video_id,))
            seed_v = c.fetchone()
            if seed_v:
                return True, _decode_dossier_row(seed_v, video_id), 'public_seed'

            # 6. Check if a private dossier exists for another owner
            c.execute('SELECT 1 FROM user_dossiers WHERE video_id = ? LIMIT 1', (video_id,))
            if c.fetchone():
                return False, None, 'forbidden'
            c.execute('SELECT 1 FROM videos WHERE video_id = ? LIMIT 1', (video_id,))
            if c.fetchone():
                return False, None, 'forbidden'

            return False, None, 'not_found'
    except Exception as e:
        print(f"  [Access Check Error]: {e}", flush=True)
        return False, None, 'not_found'


def _get_or_materialize_owner_dossier(conn, video_id: str, user_id: str = None, ownership_key: str = None):
    """Find caller's owned user_dossiers row, or materialize from owned videos row. Returns (status, row_dict)."""
    c = conn.cursor()
    if user_id:
        c.execute('SELECT * FROM user_dossiers WHERE video_id = ? AND user_id = ? ORDER BY updated_at DESC LIMIT 1', (video_id, user_id))
        row = c.fetchone()
        if row:
            return 'ok', dict(row)
        c.execute('SELECT * FROM videos WHERE video_id = ? AND user_id = ? ORDER BY created_at DESC LIMIT 1', (video_id, user_id))
        v_row = c.fetchone()
        if v_row:
            now_str = datetime.utcnow().isoformat()
            dos_id = f"dos_{uuid.uuid4().hex[:12]}"
            c.execute('''
                INSERT INTO user_dossiers (
                    id, user_id, session_key, video_id, title, author, duration,
                    analysis_json, is_public, share_token, shared_at, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (
                dos_id, user_id, v_row['session_key'], video_id,
                v_row['title'], v_row['author'], v_row['duration'], v_row['analysis_json'],
                v_row['is_public'] or 0, v_row['share_token'], v_row['shared_at'],
                v_row['created_at'] or now_str, now_str
            ))
            conn.commit()
            c.execute('SELECT * FROM user_dossiers WHERE id = ?', (dos_id,))
            return 'ok', dict(c.fetchone())
    elif ownership_key:
        c.execute('''
            SELECT * FROM user_dossiers
            WHERE video_id = ? AND session_key = ? AND (user_id IS NULL OR user_id = '')
            ORDER BY updated_at DESC LIMIT 1
        ''', (video_id, ownership_key))
        row = c.fetchone()
        if row:
            return 'ok', dict(row)
        c.execute('''
            SELECT * FROM videos
            WHERE video_id = ? AND session_key = ? AND (user_id IS NULL OR user_id = '')
            ORDER BY created_at DESC LIMIT 1
        ''', (video_id, ownership_key))
        v_row = c.fetchone()
        if v_row:
            now_str = datetime.utcnow().isoformat()
            dos_id = f"dos_{uuid.uuid4().hex[:12]}"
            c.execute('''
                INSERT INTO user_dossiers (
                    id, user_id, session_key, video_id, title, author, duration,
                    analysis_json, is_public, share_token, shared_at, created_at, updated_at
                )
                VALUES (?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (
                dos_id, ownership_key, video_id,
                v_row['title'], v_row['author'], v_row['duration'], v_row['analysis_json'],
                v_row['is_public'] or 0, v_row['share_token'], v_row['shared_at'],
                v_row['created_at'] or now_str, now_str
            ))
            conn.commit()
            c.execute('SELECT * FROM user_dossiers WHERE id = ?', (dos_id,))
            return 'ok', dict(c.fetchone())

    c.execute('SELECT 1 FROM user_dossiers WHERE video_id = ? LIMIT 1', (video_id,))
    if c.fetchone():
        return 'forbidden', None
    c.execute('SELECT 1 FROM videos WHERE video_id = ? LIMIT 1', (video_id,))
    if c.fetchone():
        return 'forbidden', None
    return 'not_found', None


def get_dossier_share_status(video_id: str, user_id: str = None, ownership_key: str = None) -> tuple:
    """Returns ('ok'|'forbidden'|'not_found', share_info_dict | None)."""
    with get_db() as conn:
        status, row = _get_or_materialize_owner_dossier(conn, video_id, user_id=user_id, ownership_key=ownership_key)
        if status != 'ok' or not row:
            return status, None
        return 'ok', {
            'video_id': video_id,
            'is_public': bool(row.get('is_public')),
            'share_token': row.get('share_token'),
            'shared_at': row.get('shared_at'),
        }


def set_dossier_share_state(video_id: str, user_id: str = None, ownership_key: str = None, enabled: bool = True, public_listing: bool = False, regenerate: bool = False) -> tuple:
    """Enables (token-gated by default, is_public=0 unless public_listing=True) or revokes dossier sharing."""
    with get_db() as conn:
        status, row = _get_or_materialize_owner_dossier(conn, video_id, user_id=user_id, ownership_key=ownership_key)
        if status != 'ok' or not row:
            return status, None

        now_str = datetime.utcnow().isoformat()
        if enabled:
            token = row.get('share_token')
            if regenerate or not token:
                token = secrets.token_urlsafe(24)
            is_pub = 1 if public_listing else 0
            shared_at = now_str
        else:
            token = None
            is_pub = 0
            shared_at = None

        c = conn.cursor()
        c.execute('''
            UPDATE user_dossiers
            SET is_public = ?, share_token = ?, shared_at = ?, updated_at = ?
            WHERE id = ?
        ''', (is_pub, token, shared_at, now_str, row['id']))

        # Sync videos row only if caller owns it
        if user_id:
            c.execute('''
                UPDATE videos SET is_public = ?, share_token = ?, shared_at = ?
                WHERE video_id = ? AND user_id = ?
            ''', (is_pub, token, shared_at, video_id, user_id))
        elif ownership_key:
            c.execute('''
                UPDATE videos SET is_public = ?, share_token = ?, shared_at = ?
                WHERE video_id = ? AND session_key = ? AND (user_id IS NULL OR user_id = '')
            ''', (is_pub, token, shared_at, video_id, ownership_key))

        conn.commit()
        return 'ok', {
            'video_id': video_id,
            'is_public': bool(is_pub),
            'share_token': token,
            'shared_at': shared_at,
        }


def _purge_orphaned_video_children(conn, video_id: str):
    """Deletes relational child tables and CACHE entry if no remaining owner holds a dossier for video_id."""
    c = conn.cursor()
    c.execute('SELECT COUNT(*) as cnt FROM user_dossiers WHERE video_id = ?', (video_id,))
    d_cnt = c.fetchone()['cnt']
    c.execute('SELECT COUNT(*) as cnt FROM videos WHERE video_id = ?', (video_id,))
    v_cnt = c.fetchone()['cnt']
    if d_cnt == 0 and v_cnt == 0:
        for tbl in ('summaries', 'chapters', 'claims', 'entities', 'flashcards', 'quizzes', 'transcript_segments'):
            c.execute(f'DELETE FROM {tbl} WHERE video_id = ?', (video_id,))
        CACHE.pop(video_id, None)


def delete_history_item(item_id: str, user_id: str = None, ownership_key: str = None) -> str:
    """Deletes a single history record strictly scoped to caller. Returns 'deleted'|'forbidden'|'not_found'."""
    if not item_id:
        return 'not_found'
    with get_db() as conn:
        c = conn.cursor()
        c.execute('SELECT id, user_id, session_key FROM user_activity_history WHERE id = ?', (item_id,))
        row = c.fetchone()
        if not row:
            return 'not_found'
        r_uid = row['user_id']
        r_skey = row['session_key']
        is_owner_row = False
        if user_id and r_uid == user_id:
            is_owner_row = True
        elif not user_id and ownership_key and (not r_uid) and r_skey == ownership_key:
            is_owner_row = True
        if not is_owner_row:
            return 'forbidden'
        c.execute('DELETE FROM user_activity_history WHERE id = ?', (item_id,))
        conn.commit()
        return 'deleted'


def _purge_in_memory_jobs(user_id: str = None, ownership_key: str = None, video_id: str = None):
    """Removes matching in-memory job records from orchestrator.jobs / active_jobs."""
    try:
        from services.job_service import orchestrator
        if hasattr(orchestrator, 'purge_jobs'):
            orchestrator.purge_jobs(user_id=user_id, session_key=ownership_key, video_id=video_id)
            return

        def _do_purge():
            jobs_map = getattr(orchestrator, 'jobs', None)
            if isinstance(jobs_map, dict):
                to_del = []
                for jid, job in list(jobs_map.items()):
                    if not isinstance(job, dict):
                        continue
                    if video_id and job.get('video_id') != video_id:
                        continue
                    j_uid = job.get('user_id')
                    j_skey = job.get('session_key')
                    if user_id:
                        if j_uid == user_id:
                            to_del.append(jid)
                    elif ownership_key:
                        if (not j_uid) and j_skey == ownership_key:
                            to_del.append(jid)
                for jid in to_del:
                    jobs_map.pop(jid, None)
            active_map = getattr(orchestrator, 'active_jobs', None)
            if isinstance(active_map, dict):
                owner_scope = str(user_id) if user_id else str(ownership_key or '')
                for k in list(active_map.keys()):
                    if isinstance(k, tuple) and len(k) == 2:
                        k_vid, k_scope = k
                        if k_scope == owner_scope and (not video_id or k_vid == video_id):
                            active_map.pop(k, None)

        lock = getattr(orchestrator, 'lock', None)
        if lock is not None:
            with lock:
                _do_purge()
        else:
            _do_purge()
    except Exception as e:
        print(f"  [In-Memory Job Purge Notice]: {e}", flush=True)


def delete_user_dossier(video_id: str, user_id: str = None, ownership_key: str = None) -> str:
    """Deletes caller's dossier, owned videos/jobs/exports, and orphaned child tables. Returns 'deleted'|'forbidden'|'not_found'."""
    if not video_id:
        return 'not_found'
    with get_db() as conn:
        status, _ = _get_or_materialize_owner_dossier(conn, video_id, user_id=user_id, ownership_key=ownership_key)
        if status != 'ok':
            return status

        c = conn.cursor()
        if user_id:
            c.execute('DELETE FROM user_dossiers WHERE video_id = ? AND user_id = ?', (video_id, user_id))
            c.execute('DELETE FROM videos WHERE video_id = ? AND user_id = ?', (video_id, user_id))
            c.execute('DELETE FROM analysis_jobs WHERE video_id = ? AND user_id = ?', (video_id, user_id))
            c.execute('DELETE FROM exports WHERE video_id = ? AND user_id = ?', (video_id, user_id))
            c.execute('DELETE FROM user_activity_history WHERE content_id = ? AND user_id = ?', (video_id, user_id))
        else:
            c.execute("DELETE FROM user_dossiers WHERE video_id = ? AND session_key = ? AND (user_id IS NULL OR user_id = '')", (video_id, ownership_key))
            c.execute("DELETE FROM videos WHERE video_id = ? AND session_key = ? AND (user_id IS NULL OR user_id = '')", (video_id, ownership_key))
            c.execute("DELETE FROM analysis_jobs WHERE video_id = ? AND session_key = ? AND (user_id IS NULL OR user_id = '')", (video_id, ownership_key))
            c.execute("DELETE FROM exports WHERE video_id = ? AND session_key = ? AND (user_id IS NULL OR user_id = '')", (video_id, ownership_key))
            c.execute("DELETE FROM user_activity_history WHERE content_id = ? AND session_key = ? AND (user_id IS NULL OR user_id = '')", (video_id, ownership_key))

        CACHE.pop(video_id, None)
        _purge_orphaned_video_children(conn, video_id)
        conn.commit()
    _purge_in_memory_jobs(user_id=user_id, ownership_key=ownership_key, video_id=video_id)
    return 'deleted'


def delete_account_data(user_id: str = None, ownership_key: str = None, delete_account: bool = False) -> dict:
    """
    Purges all personal data for the caller (dossiers, videos, history, jobs, exports,
    notifications, usage_logs, credit_ledger, payments, and optionally users row).
    Preserves anon_sessions.quota_used so guests cannot reset free credit limits.
    """
    if not user_id and not ownership_key:
        return {'deleted': False, 'video_ids_purged': []}

    with get_db() as conn:
        c = conn.cursor()
        affected_vids = set()

        if user_id:
            c.execute('SELECT DISTINCT video_id FROM user_dossiers WHERE user_id = ?', (user_id,))
            affected_vids.update(r['video_id'] for r in c.fetchall() if r['video_id'])
            c.execute('SELECT DISTINCT video_id FROM videos WHERE user_id = ?', (user_id,))
            affected_vids.update(r['video_id'] for r in c.fetchall() if r['video_id'])

            for tbl in ('user_activity_history', 'user_dossiers', 'videos', 'analysis_jobs', 'exports', 'notifications', 'usage_logs', 'credit_ledger', 'payments'):
                c.execute(f'DELETE FROM {tbl} WHERE user_id = ?', (user_id,))
            if delete_account:
                c.execute('DELETE FROM users WHERE id = ?', (user_id,))
        else:
            c.execute("SELECT DISTINCT video_id FROM user_dossiers WHERE session_key = ? AND (user_id IS NULL OR user_id = '')", (ownership_key,))
            affected_vids.update(r['video_id'] for r in c.fetchall() if r['video_id'])
            c.execute("SELECT DISTINCT video_id FROM videos WHERE session_key = ? AND (user_id IS NULL OR user_id = '')", (ownership_key,))
            affected_vids.update(r['video_id'] for r in c.fetchall() if r['video_id'])

            for tbl in ('user_activity_history', 'user_dossiers', 'videos', 'analysis_jobs', 'exports', 'usage_logs', 'credit_ledger'):
                c.execute(f"DELETE FROM {tbl} WHERE session_key = ? AND (user_id IS NULL OR user_id = '')", (ownership_key,))

        for vid in affected_vids:
            CACHE.pop(vid, None)
            _purge_orphaned_video_children(conn, vid)

        conn.commit()
    _purge_in_memory_jobs(user_id=user_id, ownership_key=ownership_key, video_id=None)
    return {
        'deleted': True,
        'account_deleted': bool(delete_account and user_id),
        'video_ids_purged': sorted(affected_vids),
    }

# --- Persistent Analysis Jobs State Machine ---

def create_analysis_job(job_id: str = None, video_id: str = "", user_id: str = None, session_key: str = None) -> dict:
    """Creates a persistent job record in SQLite table analysis_jobs."""
    if not job_id:
        job_id = f"job_{uuid.uuid4().hex[:12]}"
    now = datetime.utcnow().isoformat()
    with get_db() as conn:
        c = conn.cursor()
        c.execute('''
            INSERT INTO analysis_jobs (id, video_id, user_id, session_key, status, stage, stage_name, progress, retry_count, created_at, updated_at)
            VALUES (?, ?, ?, ?, 'QUEUED', 0, 'queued', 0, 0, ?, ?)
        ''', (job_id, video_id, user_id, session_key, now, now))
        conn.commit()
    return {
        'id': job_id,
        'video_id': video_id,
        'user_id': user_id,
        'session_key': session_key,
        'status': 'QUEUED',
        'stage': 0,
        'stage_name': 'queued',
        'progress': 0,
        'error': None,
        'result_summary': {},
        'modules_completed': [],
        'retry_count': 0,
        'created_at': now,
        'updated_at': now,
        'completed_at': None
    }

def update_job_status(job_id: str, status: str, stage: int = None, stage_name: str = None, error: str = None, result_summary: dict = None, modules_completed: list = None, progress: int = None, retry_count: int = None) -> bool:
    """Updates persistent job status in table analysis_jobs."""
    now = datetime.utcnow().isoformat()
    is_terminal = str(status).upper() in ('COMPLETED', 'PARTIAL', 'FAILED', 'ERROR') or str(status).lower() in ('completed', 'partial', 'failed', 'error')
    completed_at = now if is_terminal else None

    with get_db() as conn:
        c = conn.cursor()
        updates = ["status = ?", "updated_at = ?"]
        params = [status, now]

        if stage is not None:
            updates.append("stage = ?")
            params.append(stage)
        if stage_name is not None:
            updates.append("stage_name = ?")
            params.append(stage_name)
        if progress is not None:
            updates.append("progress = ?")
            params.append(progress)
        if error is not None:
            updates.append("error = ?")
            params.append(str(error))
        if result_summary is not None:
            updates.append("result_summary = ?")
            params.append(json.dumps(result_summary) if isinstance(result_summary, (dict, list)) else str(result_summary))
        if modules_completed is not None:
            updates.append("modules_completed = ?")
            params.append(json.dumps(modules_completed) if isinstance(modules_completed, list) else str(modules_completed))
        if retry_count is not None:
            updates.append("retry_count = ?")
            params.append(retry_count)
        if completed_at is not None:
            updates.append("completed_at = COALESCE(completed_at, ?)")
            params.append(completed_at)

        params.append(job_id)
        where_clause = "WHERE id = ?"
        if not is_terminal:
            where_clause += " AND UPPER(status) NOT IN ('COMPLETED', 'PARTIAL', 'FAILED', 'ERROR')"
        sql = f"UPDATE analysis_jobs SET {', '.join(updates)} {where_clause}"
        c.execute(sql, params)
        conn.commit()
        return c.rowcount > 0

def get_analysis_job(job_id: str) -> dict | None:
    """Retrieves persistent analysis job record by id."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute("SELECT * FROM analysis_jobs WHERE id = ?", (job_id,))
        row = c.fetchone()
        if not row:
            return None
        job = dict(row)
        if job.get('result_summary'):
            try:
                job['result_summary'] = json.loads(job['result_summary'])
            except Exception:
                pass
        else:
            job['result_summary'] = {}

        if job.get('modules_completed'):
            try:
                job['modules_completed'] = json.loads(job['modules_completed'])
            except Exception:
                job['modules_completed'] = []
        else:
            job['modules_completed'] = []
        return job

def list_analysis_jobs(limit: int = 50, status: str = None, user_id: str = None) -> list:
    """Lists recent persistent analysis jobs."""
    with get_db() as conn:
        c = conn.cursor()
        clauses = []
        params = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if user_id:
            clauses.append("user_id = ?")
            params.append(user_id)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        c.execute(f"SELECT * FROM analysis_jobs{where} ORDER BY created_at DESC LIMIT ?", params)
        jobs = []
        for row in c.fetchall():
            j = dict(row)
            if j.get('result_summary'):
                try:
                    j['result_summary'] = json.loads(j['result_summary'])
                except Exception:
                    pass
            if j.get('modules_completed'):
                try:
                    j['modules_completed'] = json.loads(j['modules_completed'])
                except Exception:
                    pass
            jobs.append(j)
        return jobs

# --- Usage Logs & Export Management ---

def log_usage_entry(user_id=None, session_key=None, ip_address=None, action="", video_id=None, video_duration_seconds=0, tokens_used=0, plan="free", status="allowed", details=None) -> str:
    """Records granular usage events in table usage_logs to track resource consumption."""
    log_id = f"usg_{uuid.uuid4().hex[:12]}"
    now = datetime.utcnow().isoformat()
    det_str = json.dumps(details) if isinstance(details, (dict, list)) else (str(details) if details else None)
    with get_db() as conn:
        c = conn.cursor()
        c.execute('''
            INSERT INTO usage_logs (id, user_id, session_key, ip_address, action, video_id, video_duration_seconds, tokens_used, plan, status, details, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (log_id, user_id, session_key, ip_address, action, video_id, video_duration_seconds, tokens_used, plan, status, det_str, now))
        conn.commit()
    return log_id

def get_usage_logs(user_id=None, ip_address=None, action=None, limit=50) -> list:
    """Retrieves usage logs from table usage_logs."""
    with get_db() as conn:
        c = conn.cursor()
        clauses = []
        params = []
        if user_id:
            clauses.append("user_id = ?")
            params.append(user_id)
        if ip_address:
            clauses.append("ip_address = ?")
            params.append(ip_address)
        if action:
            clauses.append("action = ?")
            params.append(action)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        c.execute(f"SELECT * FROM usage_logs{where} ORDER BY created_at DESC LIMIT ?", params)
        return [dict(r) for r in c.fetchall()]

def record_export(video_id: str, export_type: str, file_path: str = None, file_size: int = 0, user_id: str = None, session_key: str = None, status: str = 'completed') -> str:
    """Stores record of generated export file in table exports."""
    exp_id = f"exp_{uuid.uuid4().hex[:12]}"
    now = datetime.utcnow().isoformat()
    with get_db() as conn:
        c = conn.cursor()
        c.execute('''
            INSERT INTO exports (id, video_id, user_id, session_key, export_type, file_path, file_size, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (exp_id, video_id, user_id, session_key, export_type, file_path, file_size, status, now))
        conn.commit()
    return exp_id

def get_exports_for_video(video_id: str) -> list:
    """Retrieves all export records for a given video."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute('SELECT * FROM exports WHERE video_id = ? ORDER BY created_at DESC', (video_id,))
        return [dict(r) for r in c.fetchall()]

# --- Relational Entity Select Queries ---

def get_transcript_segments(video_id: str) -> list:
    with get_db() as conn:
        c = conn.cursor()
        c.execute('SELECT * FROM transcript_segments WHERE video_id = ? ORDER BY segment_index ASC, start_seconds ASC', (video_id,))
        return [dict(r) for r in c.fetchall()]

def get_chapters(video_id: str) -> list:
    with get_db() as conn:
        c = conn.cursor()
        c.execute('SELECT * FROM chapters WHERE video_id = ? ORDER BY chapter_index ASC, start_seconds ASC', (video_id,))
        return [dict(r) for r in c.fetchall()]

def get_claims(video_id: str) -> list:
    with get_db() as conn:
        c = conn.cursor()
        c.execute('SELECT * FROM claims WHERE video_id = ? ORDER BY start_seconds ASC', (video_id,))
        return [dict(r) for r in c.fetchall()]

def get_entities(video_id: str) -> list:
    with get_db() as conn:
        c = conn.cursor()
        c.execute('SELECT * FROM entities WHERE video_id = ? ORDER BY relevance_score DESC', (video_id,))
        return [dict(r) for r in c.fetchall()]

def get_flashcards(video_id: str) -> list:
    with get_db() as conn:
        c = conn.cursor()
        c.execute('SELECT * FROM flashcards WHERE video_id = ? ORDER BY card_index ASC', (video_id,))
        return [dict(r) for r in c.fetchall()]

def get_quizzes(video_id: str) -> list:
    with get_db() as conn:
        c = conn.cursor()
        c.execute('SELECT * FROM quizzes WHERE video_id = ? ORDER BY question_index ASC', (video_id,))
        return [dict(r) for r in c.fetchall()]

def get_summaries(video_id: str) -> list:
    with get_db() as conn:
        c = conn.cursor()
        c.execute('SELECT * FROM summaries WHERE video_id = ? ORDER BY created_at DESC', (video_id,))
        return [dict(r) for r in c.fetchall()]

def record_export(video_id: str, export_type: str, user_id: str = None, session_key: str = None, file_path: str = None, file_size: int = 0, status: str = 'completed') -> str:
    export_id = f"exp_{uuid.uuid4().hex[:12]}"
    now = datetime.utcnow().isoformat()
    with get_db() as conn:
        c = conn.cursor()
        c.execute('''
            INSERT INTO exports (id, video_id, user_id, session_key, export_type, file_path, file_size, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (export_id, video_id, user_id, session_key, export_type, file_path, file_size, status, now))
        conn.commit()
    return export_id

def get_exports(video_id: str) -> list:
    with get_db() as conn:
        c = conn.cursor()
        c.execute('SELECT * FROM exports WHERE video_id = ? ORDER BY created_at DESC', (video_id,))
        return [dict(r) for r in c.fetchall()]


def get_recent_videos(limit=100) -> list:
    """Retrieve list of recently analyzed videos for admin portal and caching overview."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute('SELECT id, video_id, title, author, duration, user_id, created_at FROM videos ORDER BY created_at DESC LIMIT ?', (limit,))
        return [dict(row) for row in c.fetchall()]

def get_all_videos(limit=100) -> list:
    return get_recent_videos(limit)

def get_user(user_id) -> dict:
    with get_db() as conn:
        c = conn.cursor()
        c.execute('SELECT * FROM users WHERE id = ?', (user_id,))
        row = c.fetchone()
        return dict(row) if row else None

def get_user_by_provider(provider, provider_id, email=None, name=None, avatar_url=None) -> dict:
    owner_emails = [e.strip().lower() for e in os.getenv('OWNER_EMAIL', 'ganeshmalli954@gmail.com').split(',') if e.strip()]
    is_admin_owner = bool(email and email.strip().lower() in owner_emails)
    with get_db() as conn:
        c = conn.cursor()
        c.execute('SELECT * FROM users WHERE provider = ? AND provider_id = ?', (provider, provider_id))
        row = c.fetchone()
        if row:
            user_id = dict(row)['id']
            now = datetime.utcnow().isoformat()
            plan_clause = ", plan = 'unlimited', quota_limit = -1, role = 'admin'" if is_admin_owner else ""
            c.execute(f'''
                UPDATE users 
                SET last_active = ?, 
                    login_count = COALESCE(login_count, 0) + 1,
                    email = COALESCE(NULLIF(?, ''), email),
                    name = COALESCE(NULLIF(?, ''), name),
                    avatar_url = COALESCE(NULLIF(?, ''), avatar_url)
                    {plan_clause}
                WHERE id = ?
            ''', (now, email, name, avatar_url, user_id))
            conn.commit()
            c.execute('SELECT * FROM users WHERE id = ?', (user_id,))
            updated_row = c.fetchone()
            return dict(updated_row) if updated_row else dict(row)
        return None

def create_user(provider, provider_id, email, name, avatar_url) -> str:
    user_id = str(uuid.uuid4())
    now = datetime.utcnow().isoformat()
    owner_emails = [e.strip().lower() for e in os.getenv('OWNER_EMAIL', 'ganeshmalli954@gmail.com').split(',') if e.strip()]
    is_admin_owner = bool(email and email.strip().lower() in owner_emails)
    plan = 'unlimited' if is_admin_owner else 'free'
    quota_limit = -1 if is_admin_owner else 5
    role = 'admin' if is_admin_owner else 'user'
    with get_db() as conn:
        c = conn.cursor()
        c.execute('''
            INSERT INTO users (id, provider, provider_id, email, name, avatar_url, plan, quota_used, quota_limit, role, created_at, last_active, login_count)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
        ''', (user_id, provider, provider_id, email, name, avatar_url, plan, 0, quota_limit, role, now, now))
        conn.commit()
    return user_id

def update_user_quota(user_id, increment=1):
    with get_db() as conn:
        c = conn.cursor()
        c.execute('UPDATE users SET quota_used = quota_used + ? WHERE id = ?', (increment, user_id))
        conn.commit()

def update_user_plan(user_id, plan, quota_limit):
    with get_db() as conn:
        c = conn.cursor()
        c.execute('UPDATE users SET plan = ?, quota_limit = ? WHERE id = ?', (plan, quota_limit, user_id))
        conn.commit()

def get_anon_session(session_key) -> dict:
    with get_db() as conn:
        c = conn.cursor()
        c.execute('SELECT * FROM anon_sessions WHERE session_key = ?', (session_key,))
        row = c.fetchone()
        if row:
            return dict(row)
        c.execute('INSERT INTO anon_sessions (session_key, quota_used, created_at) VALUES (?, 0, ?)', (session_key, datetime.utcnow().isoformat()))
        conn.commit()
        return {'session_key': session_key, 'quota_used': 0, 'created_at': datetime.utcnow().isoformat()}

def increment_anon_quota(session_key, amount=1):
    with get_db() as conn:
        c = conn.cursor()
        c.execute('UPDATE anon_sessions SET quota_used = quota_used + ? WHERE session_key = ?', (amount, session_key))
        conn.commit()


def record_credit_ledger_entry(user_id: str = None, session_key: str = None, delta: int = 0, balance_after: int = None, reason: str = 'adjustment', video_id: str = None, job_id: str = None) -> str:
    """Inserts an audit row into credit_ledger."""
    entry_id = f"crd_{uuid.uuid4().hex[:12]}"
    now_str = datetime.utcnow().isoformat()
    with get_db() as conn:
        c = conn.cursor()
        c.execute('''
            INSERT INTO credit_ledger (id, user_id, session_key, delta, balance_after, reason, video_id, job_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (entry_id, user_id, session_key, int(delta), balance_after, reason, video_id, job_id, now_str))
        conn.commit()
    return entry_id


def get_credit_ledger(user_id: str = None, session_key: str = None, limit: int = 50) -> list:
    """Retrieves credit ledger history strictly scoped to caller."""
    if not user_id and not session_key:
        return []
    with get_db() as conn:
        c = conn.cursor()
        if user_id:
            c.execute('''
                SELECT * FROM credit_ledger
                WHERE user_id = ?
                ORDER BY created_at DESC LIMIT ?
            ''', (user_id, int(limit)))
        else:
            c.execute('''
                SELECT * FROM credit_ledger
                WHERE session_key = ? AND (user_id IS NULL OR user_id = '')
                ORDER BY created_at DESC LIMIT ?
            ''', (session_key, int(limit)))
        return [dict(r) for r in c.fetchall()]


def consume_credits_atomic(
    user_id: str = None,
    session_key: str = None,
    amount: int = 1,
    reason: str = 'analysis',
    video_id: str = None,
    job_id: str = None,
    anon_limit: int = 3,
    legacy_cap: int = 120
) -> dict:
    """
    Atomically verifies and deducts usage-based credits inside a SQLite IMMEDIATE transaction
    and writes a corresponding credit_ledger entry. Prevents concurrent overspending races.
    """
    amt = max(1, int(amount or 1))
    now_str = datetime.utcnow().isoformat()
    owner_emails = [e.strip().lower() for e in os.getenv('OWNER_EMAIL', 'ganeshmalli954@gmail.com').split(',') if e.strip()]

    conn = get_db()
    try:
        conn.isolation_level = None
        c = conn.cursor()
        c.execute('BEGIN IMMEDIATE')

        if user_id:
            c.execute('SELECT id, email, plan, quota_used, quota_limit FROM users WHERE id = ?', (user_id,))
            row = c.fetchone()
            if not row:
                c.execute('ROLLBACK')
                return {'allowed': False, 'reason': 'User not found', 'remaining': 0, 'required_credits': amt, 'is_owner': False}

            email = (row['email'] or '').strip().lower()
            cur_used = int(row['quota_used'] or 0)
            raw_limit = int(row['quota_limit'] if row['quota_limit'] is not None else 5)
            plan = row['plan'] or 'free'

            if email and email in owner_emails:
                c.execute('UPDATE users SET quota_used = COALESCE(quota_used, 0) + ? WHERE id = ?', (amt, user_id))
                new_used = cur_used + amt
                entry_id = f"crd_{uuid.uuid4().hex[:12]}"
                c.execute('''
                    INSERT INTO credit_ledger (id, user_id, session_key, delta, balance_after, reason, video_id, job_id, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''', (entry_id, user_id, session_key, -amt, None, reason, video_id, job_id, now_str))
                c.execute('COMMIT')
                return {
                    'allowed': True,
                    'is_owner': True,
                    'used': new_used,
                    'limit': -1,
                    'remaining': 999999,
                    'required_credits': amt,
                    'plan': 'unlimited (owner)',
                    'ledger_id': entry_id
                }

            effective_limit = legacy_cap if (plan == 'unlimited' or raw_limit == -1) else max(0, raw_limit)
            c.execute('''
                UPDATE users
                SET quota_used = COALESCE(quota_used, 0) + ?
                WHERE id = ? AND (? - COALESCE(quota_used, 0)) >= ?
            ''', (amt, user_id, effective_limit, amt))

            if c.rowcount == 0:
                c.execute('ROLLBACK')
                return {
                    'allowed': False,
                    'reason': 'Insufficient credits',
                    'is_owner': False,
                    'used': cur_used,
                    'limit': effective_limit,
                    'remaining': max(0, effective_limit - cur_used),
                    'required_credits': amt,
                    'plan': plan
                }

            new_used = cur_used + amt
            balance_after = max(0, effective_limit - new_used)
            entry_id = f"crd_{uuid.uuid4().hex[:12]}"
            c.execute('''
                INSERT INTO credit_ledger (id, user_id, session_key, delta, balance_after, reason, video_id, job_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (entry_id, user_id, session_key, -amt, balance_after, reason, video_id, job_id, now_str))
            c.execute('COMMIT')
            return {
                'allowed': True,
                'is_owner': False,
                'used': new_used,
                'limit': effective_limit,
                'remaining': balance_after,
                'required_credits': amt,
                'plan': plan,
                'ledger_id': entry_id
            }

        elif session_key:
            c.execute('INSERT OR IGNORE INTO anon_sessions (session_key, quota_used, created_at) VALUES (?, 0, ?)', (session_key, now_str))
            c.execute('SELECT quota_used FROM anon_sessions WHERE session_key = ?', (session_key,))
            s_row = c.fetchone()
            cur_used = int(s_row['quota_used'] or 0) if s_row else 0

            c.execute('''
                UPDATE anon_sessions
                SET quota_used = COALESCE(quota_used, 0) + ?
                WHERE session_key = ? AND (? - COALESCE(quota_used, 0)) >= ?
            ''', (amt, session_key, anon_limit, amt))

            if c.rowcount == 0:
                c.execute('ROLLBACK')
                return {
                    'allowed': False,
                    'reason': 'Insufficient credits',
                    'is_owner': False,
                    'used': cur_used,
                    'limit': anon_limit,
                    'remaining': max(0, anon_limit - cur_used),
                    'required_credits': amt,
                    'plan': 'anonymous'
                }

            new_used = cur_used + amt
            balance_after = max(0, anon_limit - new_used)
            entry_id = f"crd_{uuid.uuid4().hex[:12]}"
            c.execute('''
                INSERT INTO credit_ledger (id, user_id, session_key, delta, balance_after, reason, video_id, job_id, created_at)
                VALUES (?, NULL, ?, ?, ?, ?, ?, ?, ?)
            ''', (entry_id, session_key, -amt, balance_after, reason, video_id, job_id, now_str))
            c.execute('COMMIT')
            return {
                'allowed': True,
                'is_owner': False,
                'used': new_used,
                'limit': anon_limit,
                'remaining': balance_after,
                'required_credits': amt,
                'plan': 'anonymous',
                'ledger_id': entry_id
            }
        else:
            c.execute('ROLLBACK')
            return {'allowed': False, 'reason': 'No actor identity provided', 'remaining': 0, 'required_credits': amt, 'is_owner': False}
    except Exception:
        try:
            conn.execute('ROLLBACK')
        except Exception:
            pass
        raise
    finally:
        conn.close()

def get_redemption_code(code) -> dict:
    with get_db() as conn:
        c = conn.cursor()
        c.execute('SELECT * FROM redemption_codes WHERE code = ?', (code,))
        row = c.fetchone()
        return dict(row) if row else None

def mark_code_used(code, user_id):
    with get_db() as conn:
        c = conn.cursor()
        c.execute('UPDATE redemption_codes SET used = 1, used_by = ?, used_at = ? WHERE code = ?',
                  (user_id, datetime.utcnow().isoformat(), code))
        conn.commit()

def create_redemption_code(plan, quota_grant) -> str:
    code = ''.join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(12))
    with get_db() as conn:
        c = conn.cursor()
        c.execute('''
            INSERT INTO redemption_codes (code, plan, quota_grant, created_at)
            VALUES (?, ?, ?, ?)
        ''', (code, plan, quota_grant, datetime.utcnow().isoformat()))
        conn.commit()
    return code

def get_all_codes(limit=100) -> list:
    with get_db() as conn:
        c = conn.cursor()
        c.execute('SELECT * FROM redemption_codes ORDER BY created_at DESC LIMIT ?', (limit,))
        return [dict(row) for row in c.fetchall()]

def get_all_users(limit=100) -> list:
    with get_db() as conn:
        c = conn.cursor()
        c.execute('SELECT * FROM users ORDER BY created_at DESC LIMIT ?', (limit,))
        return [dict(row) for row in c.fetchall()]

def get_stats() -> dict:
    from datetime import timedelta
    with get_db() as conn:
        c = conn.cursor()
        c.execute('SELECT COUNT(*) as count FROM users')
        total_users = c.fetchone()['count']
        
        c.execute('SELECT COUNT(*) as count FROM videos')
        total_videos = c.fetchone()['count']
        
        today_utc = datetime.utcnow().strftime('%Y-%m-%d')
        c.execute("SELECT COUNT(*) as count FROM videos WHERE created_at LIKE ?", (f"{today_utc}%",))
        today_videos = c.fetchone()['count']
        
        c.execute("SELECT COUNT(*) as count FROM users WHERE created_at LIKE ?", (f"{today_utc}%",))
        today_users = c.fetchone()['count']
        
        # Weekly (last 7 days)
        week_start = (datetime.utcnow() - timedelta(days=7)).strftime('%Y-%m-%d')
        c.execute("SELECT COUNT(*) as count FROM users WHERE created_at >= ?", (week_start,))
        week_users = c.fetchone()['count']
        c.execute("SELECT COUNT(*) as count FROM videos WHERE created_at >= ?", (week_start,))
        week_videos = c.fetchone()['count']
        
        # Monthly (last 30 days)
        month_start = (datetime.utcnow() - timedelta(days=30)).strftime('%Y-%m-%d')
        c.execute("SELECT COUNT(*) as count FROM users WHERE created_at >= ?", (month_start,))
        month_users = c.fetchone()['count']
        c.execute("SELECT COUNT(*) as count FROM videos WHERE created_at >= ?", (month_start,))
        month_videos = c.fetchone()['count']
        
        # Plan breakdown
        c.execute("SELECT plan, COUNT(*) as count FROM users GROUP BY plan")
        plan_rows = c.fetchall()
        plan_breakdown = {row['plan']: row['count'] for row in plan_rows}
        
        # Active users (last_active in last 7 days)
        c.execute("SELECT COUNT(*) as count FROM users WHERE last_active >= ?", (week_start,))
        active_users_week = c.fetchone()['count']
        
        # Code redemptions
        c.execute("SELECT COUNT(*) as count FROM redemption_codes WHERE used = 1")
        total_redemptions = c.fetchone()['count']
        
        # Total logins
        c.execute('SELECT COALESCE(SUM(login_count), 0) as total_logins FROM users')
        total_logins = c.fetchone()['total_logins']
        
        # Search & Processing stats
        c.execute("SELECT COUNT(*) as count FROM user_activity_history WHERE action = 'search'")
        total_searches = c.fetchone()['count']
        
        c.execute("SELECT COUNT(DISTINCT content_id) as count FROM user_activity_history WHERE action = 'search'")
        unique_search_content = c.fetchone()['count']

        c.execute("SELECT COUNT(DISTINCT COALESCE(user_id, session_key)) as count FROM user_activity_history WHERE action = 'search'")
        unique_searchers = c.fetchone()['count']

        c.execute("SELECT COUNT(*) as count FROM user_activity_history WHERE action = 'process'")
        total_processing = c.fetchone()['count']

        c.execute("SELECT COUNT(*) as count FROM user_activity_history WHERE action = 'process' AND status = 'success'")
        processing_success = c.fetchone()['count']

        c.execute("SELECT COUNT(*) as count FROM user_activity_history WHERE action = 'process' AND status = 'failed'")
        processing_failed = c.fetchone()['count']

        c.execute("SELECT COUNT(*) as count FROM users WHERE provider = 'google'")
        google_users = c.fetchone()['count']

        c.execute("SELECT COALESCE(SUM(amount), 0) as revenue FROM payments WHERE status = 'verified'")
        verified_revenue = c.fetchone()['revenue']

        c.execute("SELECT COUNT(DISTINCT user_id) as count FROM payments WHERE status = 'verified'")
        paying_users = c.fetchone()['count']
        
        return {
            'total_users': total_users,
            'google_users': google_users,
            'total_videos': total_videos,
            'today_videos': today_videos,
            'today_users': today_users,
            'week_users': week_users,
            'week_videos': week_videos,
            'month_users': month_users,
            'month_videos': month_videos,
            'plan_breakdown': plan_breakdown,
            'active_users_week': active_users_week,
            'total_redemptions': total_redemptions,
            'total_logins': total_logins,
            'total_searches': total_searches,
            'unique_search_content': unique_search_content,
            'unique_searchers': unique_searchers,
            'total_processing': total_processing,
            'processing_success': processing_success,
            'processing_failed': processing_failed,
            'verified_revenue': verified_revenue,
            'paying_users': paying_users
        }

def get_login_stats() -> dict:
    with get_db() as conn:
        c = conn.cursor()
        c.execute('SELECT SUM(COALESCE(login_count, 0)) as total_logins FROM users')
        row = c.fetchone()
        total_logins = row['total_logins'] or 0
        return {'total_logins': total_logins}

def update_api_key_stat(key_index, key_prefix, increment_requests=1, increment_tokens=0, error=None):
    with get_db() as conn:
        c = conn.cursor()
        c.execute('SELECT * FROM api_key_stats WHERE key_index = ?', (key_index,))
        row = c.fetchone()
        now = datetime.utcnow().isoformat()
        status = 'error' if error else 'active'
        
        # Reset if it's a new day
        reset = False
        if row:
            last_used = row['last_used']
            if last_used and last_used[:10] != now[:10]:
                reset = True
                
        if not row:
            c.execute('''
                INSERT INTO api_key_stats (key_index, key_prefix, requests_today, tokens_used_today, last_error, last_used, status)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            ''', (key_index, key_prefix, increment_requests, increment_tokens, error, now, status))
        else:
            reqs = increment_requests if reset else row['requests_today'] + increment_requests
            toks = increment_tokens if reset else row['tokens_used_today'] + increment_tokens
            c.execute('''
                UPDATE api_key_stats 
                SET requests_today = ?, tokens_used_today = ?, last_error = ?, last_used = ?, status = ?
                WHERE key_index = ?
            ''', (reqs, toks, error, now, status, key_index))
        conn.commit()

def get_api_key_stats() -> list:
    with get_db() as conn:
        c = conn.cursor()
        c.execute('SELECT * FROM api_key_stats ORDER BY key_index ASC')
        return [dict(row) for row in c.fetchall()]

# --- User Activity History (Searches & Processing) ---

def record_search_event(user_id=None, session_key=None, query="", content_id="", content_title="", content_type="YouTube Video", plan="free") -> str:
    event_id = str(uuid.uuid4())
    now = datetime.utcnow().isoformat()
    with get_db() as conn:
        c = conn.cursor()
        c.execute('''
            INSERT INTO user_activity_history (id, user_id, session_key, content_id, content_title, content_type, action, status, query, plan_at_time, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 'search', 'completed', ?, ?, ?)
        ''', (event_id, user_id, session_key, content_id, content_title or content_id or query, content_type, query, plan, now))
        conn.commit()
    return event_id

def update_search_event_content(event_id: str, content_id=None, content_title=None):
    with get_db() as conn:
        c = conn.cursor()
        c.execute('''
            UPDATE user_activity_history
            SET content_id = COALESCE(?, content_id),
                content_title = COALESCE(?, content_title)
            WHERE id = ?
        ''', (content_id, content_title, event_id))
        conn.commit()

def update_search_events_for_content(content_id: str, content_title: str):
    if not content_id or not content_title:
        return
    with get_db() as conn:
        c = conn.cursor()
        c.execute('''
            UPDATE user_activity_history
            SET content_title = ?
            WHERE content_id = ? AND (content_title LIKE 'YouTube Video (%' OR content_title = ? OR content_title = '')
        ''', (content_title, content_id, content_id))
        conn.commit()

def record_processing_event(user_id=None, session_key=None, content_id="", content_title="", content_type="YouTube Video", status="pending", duration=None, model_used=None, plan="free", error_info=None) -> str:
    event_id = str(uuid.uuid4())
    now = datetime.utcnow().isoformat()
    with get_db() as conn:
        c = conn.cursor()
        c.execute('''
            INSERT INTO user_activity_history (id, user_id, session_key, content_id, content_title, content_type, action, status, query, plan_at_time, duration, model_used, error_info, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 'process', ?, ?, ?, ?, ?, ?, ?)
        ''', (event_id, user_id, session_key, content_id, content_title or content_id, content_type, status, content_id, plan, duration, model_used, error_info, now))
        conn.commit()
    return event_id

def update_processing_event(event_id: str, status: str, error_info=None, duration=None, model_used=None):
    with get_db() as conn:
        c = conn.cursor()
        c.execute('''
            UPDATE user_activity_history
            SET status = ?,
                error_info = COALESCE(?, error_info),
                duration = COALESCE(?, duration),
                model_used = COALESCE(?, model_used)
            WHERE id = ?
        ''', (status, error_info, duration, model_used, event_id))
        conn.commit()

def get_user_history(user_id=None, session_key=None, action=None, status=None, search_query=None, sort_by='newest', limit=50, offset=0, plan_limit=None) -> dict:
    if not user_id and not session_key:
        return {'total': 0, 'items': [], 'limit': limit, 'offset': offset, 'summary': {}}

    with get_db() as conn:
        c = conn.cursor()
        query_parts = []
        params = []

        if user_id:
            query_parts.append("user_id = ?")
            params.append(user_id)
        else:
            query_parts.append("session_key = ? AND (user_id IS NULL OR user_id = '')")
            params.append(session_key)

        if action and action != 'all':
            query_parts.append("action = ?")
            params.append(action)

        if status and status != 'all':
            query_parts.append("status = ?")
            params.append(status)

        if search_query:
            query_parts.append("(content_title LIKE ? OR content_id LIKE ? OR query LIKE ?)")
            wildcard = f"%{search_query}%"
            params.extend([wildcard, wildcard, wildcard])

        where_clause = " WHERE " + " AND ".join(query_parts) if query_parts else ""

        # Order by - strictly scoped to this user/session to avoid leaking global search patterns
        if sort_by == 'oldest':
            order_clause = " ORDER BY created_at ASC"
        elif sort_by == 'most_searched':
            order_clause = " ORDER BY (SELECT COUNT(*) FROM user_activity_history h2 WHERE h2.content_id = user_activity_history.content_id AND COALESCE(h2.user_id, h2.session_key) = COALESCE(user_activity_history.user_id, user_activity_history.session_key) AND h2.action = 'search') DESC, created_at DESC"
        elif sort_by == 'most_processed':
            order_clause = " ORDER BY (SELECT COUNT(*) FROM user_activity_history h2 WHERE h2.content_id = user_activity_history.content_id AND COALESCE(h2.user_id, h2.session_key) = COALESCE(user_activity_history.user_id, user_activity_history.session_key) AND h2.action = 'process') DESC, created_at DESC"
        else:
            order_clause = " ORDER BY created_at DESC"

        # Count total in DB
        count_sql = f"SELECT COUNT(*) as total FROM user_activity_history{where_clause}"
        c.execute(count_sql, params)
        db_total = c.fetchone()['total']

        # Enforce plan limits strictly on pagination: user cannot bypass history retention
        effective_total = db_total
        if plan_limit is not None and plan_limit > 0:
            effective_total = min(db_total, plan_limit)
            if offset >= plan_limit:
                summary = get_user_activity_summary(user_id=user_id, session_key=session_key)
                return {'total': effective_total, 'unlimited_total': db_total, 'items': [], 'limit': limit, 'offset': offset, 'summary': summary}
            if offset + limit > plan_limit:
                limit = max(0, plan_limit - offset)

        # Fetch items
        data_sql = f"SELECT * FROM user_activity_history{where_clause}{order_clause} LIMIT ? OFFSET ?"
        data_params = list(params) + [limit, offset]
        c.execute(data_sql, data_params)
        items = [dict(row) for row in c.fetchall()]

        summary = get_user_activity_summary(user_id=user_id, session_key=session_key)

        return {
            'total': effective_total,
            'unlimited_total': db_total,
            'items': items,
            'limit': limit,
            'offset': offset,
            'summary': summary
        }

def get_user_activity_summary(user_id: str = None, session_key: str = None) -> dict:
    if not user_id and not session_key:
        return {
            'total_searches': 0, 'unique_content': 0, 'total_processing': 0,
            'successful_processing': 0, 'failed_processing': 0, 'last_activity': None
        }

    with get_db() as conn:
        c = conn.cursor()
        if user_id:
            where_user = "user_id = ?"
            param = (user_id,)
        else:
            where_user = "session_key = ? AND (user_id IS NULL OR user_id = '')"
            param = (session_key,)

        c.execute(f"SELECT COUNT(*) as total_searches FROM user_activity_history WHERE {where_user} AND action = 'search'", param)
        total_searches = c.fetchone()['total_searches']

        c.execute(f"SELECT COUNT(DISTINCT content_id) as unique_content FROM user_activity_history WHERE {where_user}", param)
        unique_content = c.fetchone()['unique_content']

        c.execute(f"SELECT COUNT(*) as total_processing FROM user_activity_history WHERE {where_user} AND action = 'process'", param)
        total_processing = c.fetchone()['total_processing']

        c.execute(f"SELECT COUNT(*) as successful_processing FROM user_activity_history WHERE {where_user} AND action = 'process' AND status = 'success'", param)
        successful_processing = c.fetchone()['successful_processing']

        c.execute(f"SELECT COUNT(*) as failed_processing FROM user_activity_history WHERE {where_user} AND action = 'process' AND status = 'failed'", param)
        failed_processing = c.fetchone()['failed_processing']

        c.execute(f"SELECT MAX(created_at) as last_activity FROM user_activity_history WHERE {where_user}", param)
        row = c.fetchone()
        last_activity = row['last_activity'] if row else None

        return {
            'total_searches': total_searches,
            'unique_content': unique_content,
            'total_processing': total_processing,
            'successful_processing': successful_processing,
            'failed_processing': failed_processing,
            'last_activity': last_activity
        }

def get_content_analytics(content_id=None, limit=50):
    with get_db() as conn:
        c = conn.cursor()
        if content_id:
            c.execute('''
                SELECT 
                    content_id,
                    content_title,
                    content_type,
                    COUNT(CASE WHEN action = 'search' THEN 1 END) as total_searches,
                    COUNT(DISTINCT COALESCE(user_id, session_key)) as unique_users,
                    COUNT(DISTINCT CASE WHEN action = 'search' THEN COALESCE(user_id, session_key) END) as unique_searchers,
                    COUNT(CASE WHEN action = 'process' THEN 1 END) as total_processing,
                    COUNT(CASE WHEN action = 'process' AND status = 'success' THEN 1 END) as successful_processing,
                    COUNT(CASE WHEN action = 'process' AND status = 'failed' THEN 1 END) as failed_processing,
                    MIN(created_at) as first_seen,
                    MAX(created_at) as last_seen
                FROM user_activity_history
                WHERE content_id = ?
                GROUP BY content_id
            ''', (content_id,))
            row = c.fetchone()
            if not row:
                return None
            res = dict(row)

            # Get user interactions breakdown
            c.execute('''
                SELECT 
                    COALESCE(u.name, 'Guest') as user_name,
                    COALESCE(u.email, 'Anonymous') as user_email,
                    COALESCE(h.user_id, h.session_key) as account_id,
                    COUNT(CASE WHEN h.action = 'search' THEN 1 END) as search_count,
                    COUNT(CASE WHEN h.action = 'process' THEN 1 END) as process_count,
                    MAX(h.created_at) as last_interacted
                FROM user_activity_history h
                LEFT JOIN users u ON h.user_id = u.id
                WHERE h.content_id = ?
                GROUP BY account_id
                ORDER BY last_interacted DESC
                LIMIT 50
            ''', (content_id,))
            res['users_breakdown'] = [dict(r) for r in c.fetchall()]
            return res
        else:
            c.execute('''
                SELECT 
                    content_id,
                    MAX(content_title) as content_title,
                    MAX(content_type) as content_type,
                    COUNT(CASE WHEN action = 'search' THEN 1 END) as total_searches,
                    COUNT(DISTINCT COALESCE(user_id, session_key)) as unique_users,
                    COUNT(DISTINCT CASE WHEN action = 'search' THEN COALESCE(user_id, session_key) END) as unique_searchers,
                    COUNT(CASE WHEN action = 'process' THEN 1 END) as total_processing,
                    COUNT(CASE WHEN action = 'process' AND status = 'success' THEN 1 END) as successful_processing,
                    COUNT(CASE WHEN action = 'process' AND status = 'failed' THEN 1 END) as failed_processing,
                    MAX(created_at) as last_activity
                FROM user_activity_history
                GROUP BY content_id
                ORDER BY (total_searches + total_processing) DESC
                LIMIT ?
            ''', (limit,))
            return [dict(row) for row in c.fetchall()]

def get_search_analytics(limit=20) -> dict:
    from datetime import date, timedelta
    with get_db() as conn:
        c = conn.cursor()
        c.execute("SELECT COUNT(*) as total FROM user_activity_history WHERE action = 'search'")
        total_searches = c.fetchone()['total']

        c.execute("SELECT COUNT(DISTINCT COALESCE(user_id, session_key)) as unique_searchers FROM user_activity_history WHERE action = 'search'")
        unique_searchers = c.fetchone()['unique_searchers']

        today = date.today().isoformat()
        c.execute("SELECT COUNT(*) as today FROM user_activity_history WHERE action = 'search' AND created_at LIKE ?", (f"{today}%",))
        searches_today = c.fetchone()['today']

        week_start = (date.today() - timedelta(days=7)).isoformat()
        c.execute("SELECT COUNT(*) as week FROM user_activity_history WHERE action = 'search' AND created_at >= ?", (week_start,))
        searches_week = c.fetchone()['week']

        month_start = (date.today() - timedelta(days=30)).isoformat()
        c.execute("SELECT COUNT(*) as month FROM user_activity_history WHERE action = 'search' AND created_at >= ?", (month_start,))
        searches_month = c.fetchone()['month']

        # Most searched content
        c.execute('''
            SELECT 
                content_id,
                MAX(content_title) as content_title,
                COUNT(*) as search_count,
                COUNT(DISTINCT COALESCE(user_id, session_key)) as unique_searchers,
                MAX(created_at) as last_searched
            FROM user_activity_history
            WHERE action = 'search'
            GROUP BY content_id
            ORDER BY search_count DESC
            LIMIT ?
        ''', (limit,))
        most_searched = [dict(r) for r in c.fetchall()]

        # Recent searches
        c.execute('''
            SELECT 
                h.id,
                h.content_id,
                h.content_title,
                h.query,
                h.created_at,
                COALESCE(u.name, 'Guest') as user_name,
                COALESCE(u.email, 'Anonymous') as user_email
            FROM user_activity_history h
            LEFT JOIN users u ON h.user_id = u.id
            WHERE h.action = 'search'
            ORDER BY h.created_at DESC
            LIMIT 25
        ''')
        recent_searches = [dict(r) for r in c.fetchall()]

        return {
            'total_searches': total_searches,
            'unique_searchers': unique_searchers,
            'searches_today': searches_today,
            'searches_week': searches_week,
            'searches_month': searches_month,
            'most_searched': most_searched,
            'recent_searches': recent_searches
        }

# --- Payments & Subscriptions ---

def record_payment(user_id, payment_id, order_id, amount, currency='INR', plan='pack10', status='verified', provider='razorpay') -> str:
    pay_id = str(uuid.uuid4())
    now = datetime.utcnow().isoformat()
    with get_db() as conn:
        c = conn.cursor()
        c.execute('''
            INSERT INTO payments (id, user_id, payment_id, order_id, amount, currency, plan, status, provider, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (pay_id, user_id, payment_id, order_id, amount, currency, plan, status, provider, now))
        conn.commit()
    log_event('INFO', f"Payment recorded: {currency} {amount} for plan {plan} by user {user_id}", source='payment')
    return pay_id

def get_all_payments(limit=100) -> list:
    with get_db() as conn:
        c = conn.cursor()
        c.execute('''
            SELECT p.*, COALESCE(u.name, 'Unknown') as user_name, COALESCE(u.email, 'Unknown') as user_email
            FROM payments p
            LEFT JOIN users u ON p.user_id = u.id
            ORDER BY p.created_at DESC
            LIMIT ?
        ''', (limit,))
        return [dict(row) for row in c.fetchall()]

def get_payment_stats() -> dict:
    with get_db() as conn:
        c = conn.cursor()
        c.execute("SELECT COUNT(*) as count, COALESCE(SUM(amount), 0) as total_rev FROM payments WHERE status = 'verified'")
        row = c.fetchone()
        verified_count = row['count']
        total_revenue = row['total_rev']

        c.execute("SELECT COUNT(DISTINCT user_id) as count FROM payments WHERE status = 'verified'")
        paying_users = c.fetchone()['count']

        c.execute("SELECT plan, COUNT(*) as count, SUM(amount) as revenue FROM payments WHERE status = 'verified' GROUP BY plan")
        plan_rows = [dict(r) for r in c.fetchall()]

        return {
            'verified_count': verified_count,
            'total_revenue': total_revenue,
            'paying_users': paying_users,
            'plans': plan_rows
        }

def get_system_setting(key: str, default=None) -> str:
    """Retrieve a persistent system configuration setting from SQLite."""
    try:
        with get_db() as conn:
            c = conn.cursor()
            c.execute("SELECT value FROM system_settings WHERE key = ?", (key,))
            row = c.fetchone()
            return row['value'] if row else default
    except Exception:
        return default

def set_system_setting(key: str, value: str):
    """Store or update a persistent system configuration setting in SQLite."""
    now = datetime.utcnow().isoformat()
    with get_db() as conn:
        c = conn.cursor()
        c.execute("""
            INSERT INTO system_settings (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
        """, (key, str(value), now))
        conn.commit()


def create_notification(user_id: str, title: str, message: str, link: str = None, notif_type: str = 'retention') -> str:
    """Create a persistent in-app notification for a user."""
    notif_id = f"notif_{uuid.uuid4().hex[:12]}"
    now = datetime.utcnow().isoformat()
    with get_db() as conn:
        c = conn.cursor()
        c.execute("""
            INSERT INTO notifications (id, user_id, title, message, link, type, created_at, is_read)
            VALUES (?, ?, ?, ?, ?, ?, ?, 0)
        """, (notif_id, user_id, title, message, link, notif_type, now))
        conn.commit()
    return notif_id


def get_user_notifications(user_id: str, unread_only: bool = True, limit: int = 5) -> list:
    """Retrieve notifications for a given user."""
    with get_db() as conn:
        c = conn.cursor()
        if unread_only:
            c.execute("""
                SELECT id, user_id, title, message, link, type, created_at, is_read
                FROM notifications
                WHERE user_id = ? AND is_read = 0
                ORDER BY created_at DESC
                LIMIT ?
            """, (user_id, limit))
        else:
            c.execute("""
                SELECT id, user_id, title, message, link, type, created_at, is_read
                FROM notifications
                WHERE user_id = ?
                ORDER BY created_at DESC
                LIMIT ?
            """, (user_id, limit))
        return [dict(r) for r in c.fetchall()]


def mark_notification_read(notification_id: str, user_id: str = None) -> bool:
    """Mark a notification as read, strictly scoped to the owning user_id."""
    if not notification_id or not user_id:
        return False
    with get_db() as conn:
        c = conn.cursor()
        c.execute("UPDATE notifications SET is_read = 1 WHERE id = ? AND user_id = ?", (notification_id, user_id))
        conn.commit()
        return c.rowcount > 0


def get_all_users_with_email() -> list:
    """Retrieve all users with legitimate email stored in SQLite."""
    with get_db() as conn:
        c = conn.cursor()
        c.execute("SELECT id, provider, provider_id, email, name, plan, created_at, last_active FROM users WHERE email IS NOT NULL AND email != ''")
        return [dict(r) for r in c.fetchall()]



