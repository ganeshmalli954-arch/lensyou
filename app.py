import os
import sys
import re
import secrets
import hashlib
import threading
import time
import urllib.parse
from datetime import datetime, timedelta
from flask import Flask, render_template, request, jsonify, send_file, session, redirect, url_for, send_from_directory, Response
from dotenv import load_dotenv
from authlib.integrations.flask_client import OAuth
from waitress import serve

# Import local modules
from config import FEATURES, SECRET_KEY, ADMIN_PASSWORD, BMC_URL
from services.storage_service import (
    init_db, get_stats, get_user, get_user_history,
    record_search_event, record_payment, update_user_plan,
    get_analysis, update_search_event_content, get_cached_analysis,
    get_user_notifications, mark_notification_read,
    can_access_dossier, get_dossier_share_status, set_dossier_share_state,
    delete_history_item, delete_user_dossier, delete_account_data,
    get_credit_ledger, get_transcript_segments
)
from services.retention_service import (
    generate_weekly_digest_for_user, run_weekly_retention_cycle,
    get_weekly_trending_podcasts
)
from services.metadata_service import extract_video_id, get_video_oembed, search_youtube
from services.job_service import create_job, get_job, start_job, submit_or_attach, JOBS
from services.auth_service import (
    get_session_key, check_quota, get_or_create_user,
    is_owner, PLAN_CONFIG, get_plan_history_limit,
    consume_credits_atomic, apply_credit_topup
)
from services.code_service import redeem_code
from routes.admin_routes import admin_bp
from services.analysis_service import call_gemini_with_fallback
from utils.json_utils import safe_json_parse, sanitize_data_strings
from utils.time_utils import prepare_transcript_for_analysis, search_transcript_segments
from pdf_generator import generate_detailed_pdf

# Fix Windows console encoding for unicode
if sys.platform == 'win32':
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')

load_dotenv()

# Only allow insecure transport in local development
if os.getenv('RENDER') or os.getenv('PRODUCTION'):
    os.environ.pop('OAUTHLIB_INSECURE_TRANSPORT', None)

app = Flask(__name__)
app.secret_key = os.getenv("FLASK_SECRET_KEY") or secrets.token_hex(32)

# Enable ProxyFix to correctly resolve https scheme and client IPs on Render
from werkzeug.middleware.proxy_fix import ProxyFix
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

# Secure application cookie settings & persistent sessions
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['SESSION_COOKIE_SECURE'] = bool(os.getenv('RENDER') or os.getenv('PRODUCTION'))
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(days=30)

# Init DB
init_db()

# Register Admin blueprint
app.register_blueprint(admin_bp)

# OAuth setup
oauth = OAuth(app)
if FEATURES.get('google_login'):
    oauth.register('google',
        client_id=os.getenv('GOOGLE_CLIENT_ID'),
        client_secret=os.getenv('GOOGLE_CLIENT_SECRET'),
        server_metadata_url='https://accounts.google.com/.well-known/openid-configuration',
        client_kwargs={'scope': 'openid email profile'}
    )

if FEATURES.get('twitter_login'):
    pass # Add twitter setup if needed
if FEATURES.get('facebook_login'):
    pass # Add facebook setup if needed

def get_key_pool():
    keys = os.getenv('GEMINI_API_KEYS')
    if keys:
        pool = [(i, k.strip()) for i, k in enumerate(keys.split(',')) if k.strip()]
        if pool: return pool
    key = os.getenv('GEMINI_API_KEY')
    if key and key != "your_key_here":
        return [(0, key)]
    return []

@app.before_request
def assign_anon_session():
    if 'guest_id' not in session:
        session['guest_id'] = secrets.token_urlsafe(24)
    if 'session_key' not in session:
        ip = request.headers.get("X-Forwarded-For", request.remote_addr or "").split(",")[0].strip()
        ua = request.headers.get("User-Agent", "")
        session['session_key'] = get_session_key(ip, ua)


def resolve_actor():
    """
    Separates authenticated/guest ownership identity from IP+UA quota accounting:
    - user_id: authenticated Google account ID (or None)
    - ownership_key: per-cookie guest_id when anonymous (or None when logged in)
    - quota_session_key: IP+UA hash for persistent guest credit enforcement
    """
    user_id = session.get('user_id')
    quota_session_key = session.get('session_key')
    if not quota_session_key:
        ip = request.headers.get("X-Forwarded-For", request.remote_addr or "").split(",")[0].strip()
        ua = request.headers.get("User-Agent", "")
        quota_session_key = get_session_key(ip, ua)
    guest_id = session.get('guest_id')
    ownership_key = None if user_id else (guest_id or quota_session_key)
    return user_id, ownership_key, quota_session_key

@app.context_processor
def inject_global_vars():
    url = str(BMC_URL).strip()
    is_upi = ('@' in url and not url.startswith('http')) or url.startswith('upi://')
    clean_upi = url.replace('upi://pay?pa=', '').split('&')[0] if url.startswith('upi://') else url
    upi_intent = url if url.startswith('upi://') else f"upi://pay?pa={clean_upi}&pn=LensYou&cu=INR"
    site_url = (os.getenv('RENDER_EXTERNAL_URL') or 'https://lensyou.onrender.com').rstrip('/')
    return {
        'bmc_url': BMC_URL,
        'is_upi': is_upi,
        'clean_upi': clean_upi,
        'upi_intent': upi_intent,
        'site_url': site_url
    }

# --- View Routes ---

@app.route("/")
def index():
    return render_template("index.html")

@app.route("/v/<video_id>", strict_slashes=False)
def shared_dossier(video_id):
    user_id, ownership_key, _ = resolve_actor()
    share_token = (request.args.get('token') or '').strip() or None
    allowed, cached, mode = can_access_dossier(
        video_id,
        user_id=user_id,
        ownership_key=ownership_key,
        share_token=share_token
    )
    dossier_meta = None
    if allowed and cached:
        meta = cached.get('_meta') or {}
        overview = cached.get('video_overview') or {}
        dossier_meta = {
            "title": meta.get('title') or f"Video Dossier ({video_id})",
            "description": overview.get('summary') or f"Explore the AI intelligence dossier and study notes for this YouTube video.",
            "image": meta.get('thumbnail_url') or f"https://img.youtube.com/vi/{video_id}/hqdefault.jpg",
            "url": f"{request.host_url.rstrip('/')}/v/{video_id}"
        }
    return render_template(
        "index.html",
        dossier_meta=dossier_meta,
        is_shared_dossier=True,
        shared_video_id=video_id,
        dossier_private=(mode == 'forbidden')
    )

@app.route("/history")
def history_page():
    return render_template("history.html")

@app.route("/owner")
def owner_redirect():
    return redirect("/admin/")

@app.route("/favicon.ico")
def favicon():
    return send_from_directory(app.static_folder, "logo.svg", mimetype="image/svg+xml")

@app.route("/manifest.json")
def manifest():
    return send_from_directory(app.static_folder, "manifest.json", mimetype="application/manifest+json")

@app.route("/robots.txt")
def robots_txt():
    site_url = (os.getenv('RENDER_EXTERNAL_URL') or 'https://lensyou.onrender.com').rstrip('/')
    content = f"""User-agent: *
Allow: /
Disallow: /admin/
Disallow: /api/

Sitemap: {site_url}/sitemap.xml
"""
    return Response(content, mimetype="text/plain")

@app.route("/sitemap.xml")
def sitemap_xml():
    site_url = (os.getenv('RENDER_EXTERNAL_URL') or 'https://lensyou.onrender.com').rstrip('/')
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url>
    <loc>{site_url}/</loc>
    <changefreq>daily</changefreq>
    <priority>1.0</priority>
  </url>
  <url>
    <loc>{site_url}/history</loc>
    <changefreq>daily</changefreq>
    <priority>0.8</priority>
  </url>
</urlset>"""
    return Response(xml, mimetype="application/xml")

# --- Auth Routes ---

def get_google_redirect_uri():
    render_url = os.getenv('RENDER_EXTERNAL_URL')
    if render_url and 'onrender.com' in render_url:
        base = render_url.rstrip('/')
        if not base.startswith('http'):
            base = 'https://' + base
        elif base.startswith('http://'):
            base = base.replace('http://', 'https://', 1)
        return f"{base}/auth/google/callback"
    
    proto = request.headers.get('X-Forwarded-Proto', 'https' if request.is_secure or os.getenv('RENDER') else request.scheme)
    host = request.headers.get('X-Forwarded-Host', request.host)
    if os.getenv('RENDER') or os.getenv('PRODUCTION'):
        proto = 'https'
    return f"{proto}://{host}/auth/google/callback"

@app.route('/auth/google/info')
def auth_google_info():
    uri = get_google_redirect_uri()
    return f"""
    <!DOCTYPE html>
    <html lang="en">
    <head>
        <meta charset="UTF-8">
        <title>LensYou — Google OAuth Configuration</title>
        <style>
            body {{ background: #050505; color: #F5F5F5; font-family: -apple-system, BlinkMacSystemFont, sans-serif; display: flex; align-items: center; justify-content: center; min-height: 100vh; margin: 0; padding: 20px; }}
            .card {{ background: #0C0C0D; border: 1px solid #222226; border-radius: 12px; padding: 32px; max-width: 580px; width: 100%; text-align: center; box-shadow: 0 10px 30px rgba(0,0,0,0.5); }}
            h2 {{ margin-top: 0; font-size: 20px; }}
            p {{ color: #A1A1AA; font-size: 14px; line-height: 1.6; }}
            .uri-box {{ background: #141416; border: 1px solid #27272A; border-radius: 8px; padding: 14px; font-family: monospace; font-size: 14px; color: #22C55E; word-break: break-all; margin: 20px 0; }}
            .btn {{ display: inline-block; background: #4285F4; color: #FFF; padding: 10px 20px; border-radius: 8px; text-decoration: none; font-weight: 600; font-size: 13px; margin-top: 10px; }}
        </style>
    </head>
    <body>
        <div class="card">
            <h2>Google OAuth Whitelist Link</h2>
            <p>To prevent <strong>Error 400: redirect_uri_mismatch</strong>, add this exact URL into your Google Cloud Console under <strong>Authorized redirect URIs</strong>:</p>
            <div class="uri-box">{uri}</div>
            <p>Once added and saved in Google Cloud Console, Google Sign-In will work immediately.</p>
            <a href="https://console.cloud.google.com/apis/credentials" target="_blank" class="btn">Open Google Cloud Console ↗</a>
            <div style="margin-top: 20px;">
                <a href="/" style="color: #71717A; font-size: 12px; text-decoration: none;">← Return to LensYou</a>
            </div>
        </div>
    </body>
    </html>
    """

@app.route('/auth/google')
def auth_google():
    if not FEATURES.get('google_login'):
        return "Google login not configured", 400
    redirect_uri = get_google_redirect_uri()
    return oauth.google.authorize_redirect(redirect_uri)

@app.route('/auth/google/callback')
def auth_google_callback():
    if not FEATURES.get('google_login'):
        return "Google login not configured", 400
    try:
        token = oauth.google.authorize_access_token()
        userinfo = token.get('userinfo')
        if userinfo:
            user = get_or_create_user(
                provider='google',
                provider_id=userinfo['sub'],
                email=userinfo.get('email', ''),
                name=userinfo.get('name', ''),
                avatar_url=userinfo.get('picture', '')
            )
            session.permanent = True
            session['user_id'] = user['id']
            if is_owner(user.get('email', '')):
                session['is_admin'] = True
    except Exception as e:
        print(f'OAuth callback error: {e}')
        return redirect('/?auth_error=1')
    return redirect('/')

@app.route('/auth/dev-login', methods=['GET', 'POST'])
def dev_login():
    """Development/Testing simulated Google OAuth login for multi-account testing."""
    if os.getenv('RENDER') or os.getenv('PRODUCTION'):
        return jsonify({'error': 'Dev login disabled in strict production'}), 403
    email = (request.args.get('email') or (request.get_json(silent=True) or {}).get('email') or 'user_alpha@example.com').strip().lower()
    name = request.args.get('name') or (request.get_json(silent=True) or {}).get('name') or 'User Alpha'
    sub = f"dev_google_{hashlib.sha256(email.encode()).hexdigest()[:16]}"
    user = get_or_create_user(
        provider='google',
        provider_id=sub,
        email=email,
        name=name,
        avatar_url=''
    )
    session.permanent = True
    session['user_id'] = user['id']
    if is_owner(email):
        session['is_admin'] = True
    return redirect(request.args.get('redirect', '/'))

@app.route('/auth/logout', methods=['POST', 'GET'])
def logout():
    session.pop('user_id', None)
    session.pop('is_admin', None)
    return redirect('/')

# --- API Routes ---

@app.route('/api/health')
def health():
    return jsonify({
        "status": "ok",
        "service": "lensyou",
        "timestamp": datetime.utcnow().isoformat()
    }), 200

@app.route('/api/dossier/<video_id>', strict_slashes=False)
def api_dossier(video_id):
    user_id, ownership_key, _ = resolve_actor()
    share_token = (request.args.get('token') or '').strip() or None
    allowed, cached, mode = can_access_dossier(
        video_id,
        user_id=user_id,
        ownership_key=ownership_key,
        share_token=share_token
    )
    if mode == 'forbidden':
        return jsonify({
            "found": True,
            "cached": False,
            "error": "Access denied: this dossier is private."
        }), 403
    if not allowed or not cached:
        return jsonify({
            "found": False,
            "cached": False,
            "error": f"No cached dossier found for video '{video_id}'."
        }), 404
    return jsonify({
        "found": True,
        "cached": True,
        "video_id": video_id,
        "access_mode": mode,
        "analysis": cached,
        "result": cached
    })


@app.route('/api/dossier/<video_id>/share', methods=['GET', 'POST', 'DELETE'])
def api_dossier_share(video_id):
    user_id, ownership_key, _ = resolve_actor()
    if not user_id and not ownership_key:
        return jsonify({"error": "Authentication or active session required."}), 401

    if request.method == 'GET':
        status, info = get_dossier_share_status(video_id, user_id=user_id, ownership_key=ownership_key)
    elif request.method == 'DELETE':
        status, info = set_dossier_share_state(
            video_id, user_id=user_id, ownership_key=ownership_key, enabled=False
        )
    else:
        payload = request.get_json(silent=True) or {}
        enabled = bool(payload.get('enabled', True))
        public_listing = bool(payload.get('public_listing', False))
        regenerate = bool(payload.get('regenerate', False))
        status, info = set_dossier_share_state(
            video_id,
            user_id=user_id,
            ownership_key=ownership_key,
            enabled=enabled,
            public_listing=public_listing,
            regenerate=regenerate
        )

    if status == 'forbidden':
        return jsonify({"error": "Access denied: only the dossier owner can manage sharing."}), 403
    if status == 'not_found' or not info:
        return jsonify({"error": f"Dossier not found for video '{video_id}'."}), 404

    base_url = request.host_url.rstrip('/')
    token = info.get('share_token')
    if token:
        share_url = f"{base_url}/v/{video_id}?token={urllib.parse.quote(token)}"
    elif info.get('is_public'):
        share_url = f"{base_url}/v/{video_id}"
    else:
        share_url = ""

    resp = {
        "success": True,
        "video_id": video_id,
        "is_public": bool(info.get('is_public')),
        "share_token": token,
        "share_url": share_url,
        "shared_at": info.get('shared_at')
    }
    return jsonify(resp)


@app.route('/api/dossier/<video_id>', methods=['DELETE'])
def api_delete_dossier(video_id):
    user_id, ownership_key, _ = resolve_actor()
    if not user_id and not ownership_key:
        return jsonify({"error": "Authentication or active session required."}), 401
    res = delete_user_dossier(video_id, user_id=user_id, ownership_key=ownership_key)
    if res == 'forbidden':
        return jsonify({"error": "Access denied: cannot delete another user's dossier."}), 403
    if res == 'not_found':
        return jsonify({"error": f"Dossier not found for video '{video_id}'."}), 404
    return jsonify({"success": True, "video_id": video_id})


@app.route('/api/credits', methods=['GET'])
def api_credits():
    user_id, ownership_key, quota_session_key = resolve_actor()
    quota = check_quota(user_id=user_id, session_key=quota_session_key)
    ledger = get_credit_ledger(
        user_id=user_id,
        session_key=None if user_id else quota_session_key,
        limit=30
    )
    return jsonify({
        "plan": quota.get('plan', 'anonymous'),
        "credits_used": quota.get('used', 0),
        "credits_limit": quota.get('limit', 0),
        "credits_remaining": quota.get('remaining', 0),
        "is_owner": bool(quota.get('is_owner', False)),
        "credit_cost_rule": "1 credit per 15-min block",
        "ledger": ledger
    })


@app.route('/api/config')
def get_config():
    return jsonify({'features': FEATURES, 'bmc_url': BMC_URL})

@app.route('/api/me')
def api_me():
    user_id, ownership_key, quota_session_key = resolve_actor()
    
    quota = check_quota(user_id=user_id, session_key=quota_session_key)
    if user_id:
        user = get_user(user_id)
        if user:
            # hide sensitive
            safe_user = {k: v for k, v in user.items() if k not in ['provider_id']}
            safe_user['is_owner'] = is_owner(user.get('email', ''))
            safe_user['history_limit'] = get_plan_history_limit(user.get('plan', 'free'))
            safe_user['quota_info'] = quota
            return jsonify({'logged_in': True, 'user': safe_user, 'quota': quota, 'quota_info': quota})
            
    return jsonify({
        'logged_in': False,
        'quota': quota,
        'quota_info': quota,
        'history_limit': get_plan_history_limit('anonymous')
    })

@app.route('/api/search', methods=['GET', 'POST'])
def api_search():
    """Unified search endpoint: records account-level search event and returns matching videos."""
    if request.method == 'POST':
        data = request.get_json(silent=True) or {}
        raw_query = data.get('query', '').strip()
    else:
        raw_query = request.args.get('q', '').strip()

    if not raw_query:
        return jsonify({'error': 'No search query provided'}), 400

    user_id, ownership_key, _ = resolve_actor()
    user = get_user(user_id) if user_id else None
    user_plan = user.get('plan', 'free') if user else 'anonymous'

    # Check if direct YouTube video URL or ID
    vid_id = extract_video_id(raw_query)
    if vid_id:
        meta = get_video_oembed(vid_id)
        video_title = meta.get('title') or f"YouTube Video ({vid_id})"
        event_id = record_search_event(
            user_id=user_id,
            session_key=ownership_key,
            query=raw_query,
            content_id=vid_id,
            content_title=video_title,
            content_type="YouTube Video",
            plan=user_plan
        )
        return jsonify({
            'is_direct_video': True,
            'video_id': vid_id,
            'title': video_title,
            'event_id': event_id,
            'results': [{
                'video_id': vid_id,
                'title': video_title,
                'author': meta.get('author_name', 'YouTube Creator'),
                'thumbnail_url': meta.get('thumbnail_url') or f"https://img.youtube.com/vi/{vid_id}/mqdefault.jpg"
            }]
        })

    # Record search event for keyword/topic query
    event_id = record_search_event(
        user_id=user_id,
        session_key=ownership_key,
        query=raw_query,
        content_id=raw_query,
        content_title=raw_query.title(),
        content_type="Topic Search",
        plan=user_plan
    )

    # Scrape top YouTube video candidates for this query
    results = search_youtube(raw_query, limit=6)
    return jsonify({
        'is_direct_video': False,
        'query': raw_query,
        'event_id': event_id,
        'results': results
    })

@app.route('/api/record-search', methods=['POST'])
def api_record_search():
    data = request.get_json() or {}
    raw_query = data.get('query', '').strip()
    content_id = data.get('content_id', '').strip()
    content_title = data.get('content_title', '').strip()
    content_type = data.get('content_type', 'YouTube Video')

    if not raw_query and not content_id:
        return jsonify({'error': 'No search query or content ID provided'}), 400

    user_id, ownership_key, _ = resolve_actor()

    user = get_user(user_id) if user_id else None
    plan = user.get('plan', 'free') if user else 'anonymous'

    # If YouTube video ID, try fetching real title
    if content_id and (not content_title or content_title == content_id):
        meta = get_video_oembed(content_id)
        if meta and meta.get('title'):
            content_title = meta['title']

    event_id = record_search_event(
        user_id=user_id,
        session_key=ownership_key,
        query=raw_query or content_id,
        content_id=content_id or raw_query,
        content_title=content_title or raw_query,
        content_type=content_type,
        plan=plan
    )
    return jsonify({'success': True, 'event_id': event_id})

@app.route('/api/history', methods=['GET'])
def api_history():
    user_id, ownership_key, _ = resolve_actor()

    if not user_id and not ownership_key:
        return jsonify({'total': 0, 'items': [], 'plan_limit': 5, 'summary': {}})

    action = request.args.get('action')
    status = request.args.get('status')
    search_query = request.args.get('q')
    sort_by = request.args.get('sort', 'newest')

    if user_id:
        user = get_user(user_id)
        user_plan = user.get('plan', 'free') if user else 'free'
    else:
        user_plan = 'anonymous'

    plan_limit = get_plan_history_limit(user_plan)
    default_limit = plan_limit if plan_limit > 0 else 50
    raw_limit = request.args.get('limit')
    raw_offset = request.args.get('offset')
    try:
        req_limit = int(raw_limit) if raw_limit is not None else default_limit
        offset = int(raw_offset) if raw_offset is not None else 0
    except (ValueError, TypeError):
        return jsonify({'error': 'Invalid integer parameter for limit or offset.'}), 400
    if req_limit < 1:
        req_limit = 1
    if offset < 0:
        offset = 0
    limit = min(req_limit, plan_limit) if plan_limit > 0 else req_limit

    history = get_user_history(
        user_id=user_id,
        session_key=ownership_key,
        action=action,
        status=status,
        search_query=search_query,
        sort_by=sort_by,
        limit=limit,
        offset=offset,
        plan_limit=plan_limit
    )
    history['plan'] = user_plan
    history['plan_limit'] = plan_limit
    return jsonify(history)


@app.route('/api/history/<item_id>', methods=['DELETE'])
def api_delete_history_item(item_id):
    user_id, ownership_key, _ = resolve_actor()
    if not user_id and not ownership_key:
        return jsonify({'error': 'Authentication or active session required.'}), 401
    res = delete_history_item(item_id, user_id=user_id, ownership_key=ownership_key)
    if res == 'forbidden':
        return jsonify({'error': 'Access denied: cannot delete another user history item.'}), 403
    if res == 'not_found':
        return jsonify({'error': 'History item not found.'}), 404
    return jsonify({'success': True, 'deleted_id': item_id})


@app.route('/api/account/data', methods=['DELETE'])
@app.route('/api/account/delete', methods=['POST', 'DELETE'])
def api_delete_account_data():
    user_id, ownership_key, _ = resolve_actor()
    if not user_id and not ownership_key:
        return jsonify({'error': 'Authentication or active session required.'}), 401
    payload = request.get_json(silent=True) or {}
    delete_account = bool(payload.get('delete_account', False))
    res = delete_account_data(user_id=user_id, ownership_key=ownership_key, delete_account=delete_account)
    if delete_account and user_id:
        session.pop('user_id', None)
        session.pop('is_admin', None)
    return jsonify({'success': True, **res})

@app.route('/api/payment/plans')
def api_payment_plans():
    return jsonify({'plans': PLAN_CONFIG})

@app.route('/api/payment/verify', methods=['POST'])
def api_payment_verify():
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'success': False, 'error': 'You must be logged in to upgrade.'}), 401

    data = request.get_json() or {}
    plan = data.get('plan')
    payment_id = data.get('payment_id') or f"PAY-{secrets.token_hex(6).upper()}"
    order_id = data.get('order_id') or f"ORD-{secrets.token_hex(4).upper()}"
    provider = data.get('provider', 'razorpay')
    currency = (data.get('currency') or 'INR').upper()

    if plan not in PLAN_CONFIG or plan in ['anonymous', 'free']:
        return jsonify({'success': False, 'error': 'Invalid plan selected'}), 400

    cfg = PLAN_CONFIG[plan]
    if currency == 'USD':
        amount = float(data.get('amount') or cfg.get('price_usd') or (2.99 if plan == 'pack10' else (4.99 if plan in ('pro120', 'unlimited') else 3.99)))
    else:
        currency = 'INR'
        amount = cfg['price']

    # Record in payments table
    record_payment(
        user_id=user_id,
        payment_id=payment_id,
        order_id=order_id,
        amount=amount,
        currency=currency,
        plan=plan,
        status='verified',
        provider=provider
    )

    if plan in ('pack10', 'pack50', 'pro120'):
        quota_grant = int(cfg.get('quota_grant') or cfg.get('quota') or 0)
        topup_res = apply_credit_topup(user_id, plan, quota_grant, reason=f'purchase_{plan}')
        return jsonify({
            'success': True,
            'message': f"Successfully added {quota_grant} credits ({cfg['name']})!",
            'plan': plan,
            'amount': amount,
            'currency': currency,
            'payment_id': payment_id,
            'credits_added': quota_grant,
            'quota_limit': topup_res.get('quota_limit')
        })

    # Legacy 'unlimited' API compatibility (enforced at LEGACY_UNLIMITED_CREDIT_CAP in check_quota)
    quota_limit = cfg['quota']
    update_user_plan(user_id, plan, quota_limit)

    return jsonify({
        'success': True,
        'message': f"Successfully upgraded to {cfg['name']}!",
        'plan': plan,
        'amount': amount,
        'currency': currency,
        'payment_id': payment_id
    })

@app.route('/api/payment/webhook', methods=['POST'])
def api_payment_webhook():
    """Server-to-server webhook endpoint for payment confirmation from Razorpay/Stripe."""
    payload = request.get_json(silent=True) or {}
    payment_entity = payload.get('payload', {}).get('payment', {}).get('entity', {}) or payload.get('data', {}).get('object', {})
    user_id = payment_entity.get('notes', {}).get('user_id') or payment_entity.get('metadata', {}).get('user_id') or session.get('user_id')
    plan = payment_entity.get('notes', {}).get('plan') or payment_entity.get('metadata', {}).get('plan') or 'pack10'
    payment_id = payment_entity.get('id', f"PAY-WH-{secrets.token_hex(4).upper()}")
    provider = payload.get('provider') or ('stripe' if 'data' in payload else 'razorpay')

    if user_id and plan in PLAN_CONFIG and plan not in ('anonymous', 'free'):
        cfg = PLAN_CONFIG[plan]
        record_payment(
            user_id=user_id,
            payment_id=payment_id,
            order_id=f"ORD-WH-{secrets.token_hex(4).upper()}",
            amount=cfg['price'],
            currency='INR',
            plan=plan,
            status='verified',
            provider=provider
        )
        if plan in ('pack10', 'pack50', 'pro120'):
            quota_grant = int(cfg.get('quota_grant') or cfg.get('quota') or 0)
            apply_credit_topup(user_id, plan, quota_grant, reason=f'webhook_{plan}')
        else:
            update_user_plan(user_id, plan, cfg['quota'])
        return jsonify({'success': True, 'user_id': user_id, 'plan': plan})

    return jsonify({'success': False, 'message': 'Webhook acknowledged without plan update'}), 200

@app.route('/api/notifications/retention', methods=['GET'])
def api_retention_notifications():
    """Returns active retention notifications (spaced repetition flashcards or weekly trending podcasts)."""
    user_id = session.get('user_id')
    if user_id:
        notifs = get_user_notifications(user_id, unread_only=True, limit=3)
        if not notifs:
            user = get_user(user_id)
            email = (user.get('email') or '') if user else ''
            digest = generate_weekly_digest_for_user(user_id, email, user.get('name') if user else '')
            notifs = [{
                'id': 'weekly_digest_auto',
                'title': digest['title'],
                'message': digest['message'],
                'link': digest['link'],
                'type': digest['type'],
                'is_read': 0
            }]
        return jsonify({'notifications': notifs, 'has_unread': len(notifs) > 0})
    else:
        top = get_weekly_trending_podcasts(3)
        primary = top[0] if top else {'video_id': 'aircAruvnKk', 'title': 'Foundational Video'}
        return jsonify({
            'notifications': [{
                'id': 'trending_podcasts_guest',
                'title': 'Here are the 3 most analyzed podcasts on LensYou this week.',
                'message': f"Explore high-stakes takeaways, timeline heatmaps, and Bloom's taxonomy quizzes: \"{primary['title']}\" and more.",
                'link': f"/v/{primary['video_id']}",
                'type': 'weekly_digest',
                'is_read': 0
            }],
            'has_unread': True
        })

@app.route('/api/notifications/mark-read/<notif_id>', methods=['POST'])
def api_mark_notification_read(notif_id):
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({'success': False, 'error': 'Authentication required.'}), 401
    success = mark_notification_read(notif_id, user_id=user_id)
    return jsonify({'success': success})

@app.route('/api/cron/weekly-retention', methods=['GET', 'POST'])
def api_cron_weekly_retention():
    """Trigger weekly retention email and notification digest across all Google accounts in SQLite."""
    auth_header = request.headers.get('Authorization', '')
    cron_token = os.getenv('CRON_SECRET_TOKEN', '')
    if cron_token and auth_header != f"Bearer {cron_token}":
        return jsonify({'error': 'Unauthorized'}), 401
    result = run_weekly_retention_cycle()
    return jsonify(result)

@app.route('/api/analyze', methods=['POST'])
def api_analyze():
    data = request.get_json()
    if not data or "url" not in data:
        return jsonify({"error": "No URL provided"}), 400

    raw_url = data.get("url", "").strip()
    video_id = extract_video_id(raw_url)
    if not video_id:
        return jsonify({"error": "Invalid YouTube URL"}), 400
        
    user_id, ownership_key, quota_session_key = resolve_actor()
    
    user = get_user(user_id) if user_id else None
    user_plan = user.get('plan', 'free') if user else 'anonymous'

    cached = get_cached_analysis(video_id)
    if cached:
        c_mod_status = (cached.get("_module_status") or cached.get("module_status") or {}) if isinstance(cached, dict) else {}
        if (
            not isinstance(cached, dict)
            or "error" in cached
            or c_mod_status.get("transcript") == "FAILED"
            or c_mod_status.get("summary") == "FAILED"
        ):
            cached = None

    est_duration = None
    if cached:
        cached_meta = cached.get('_meta') or {}
        est_duration = cached_meta.get('duration') or cached_meta.get('duration_seconds')

    from services.usage_service import calculate_credit_cost
    required_credits = calculate_credit_cost(est_duration, tier=user_plan) if est_duration else 1

    quota = check_quota(user_id=user_id, session_key=quota_session_key, required_credits=required_credits)
    if not quota['allowed']:
        return jsonify({"error": "Quota exceeded", "required_credits": required_credits, "quota_info": quota}), 402
        
    key_pool = get_key_pool()
    if not cached and not key_pool:
         return jsonify({"error": "Gemini API keys not configured"}), 500

    # If cached, serve title immediately with 0 YouTube network requests
    if cached:
        cached_meta = cached.get('_meta') or {}
        video_title = cached_meta.get('title') or f"YouTube Video ({video_id})"
    else:
        # Fetch official video title so search event has the real title immediately
        meta = get_video_oembed(video_id)
        video_title = meta.get('title') or f"YouTube Video ({video_id})"

    # Record search event immediately (scoped by ownership_key when anonymous)
    record_search_event(
        user_id=user_id,
        session_key=ownership_key,
        query=raw_url,
        content_id=video_id,
        content_title=video_title,
        content_type="YouTube Video",
        plan=user_plan
    )

    job_id, is_new = submit_or_attach(video_id, user_id=user_id, session_key=ownership_key)
    if is_new:
        start_job(
            job_id,
            video_id=video_id,
            user_id=user_id,
            session_key=ownership_key,
            key_pool=key_pool,
            quota_session_key=quota_session_key
        )
    
    return jsonify({"job_id": job_id})

@app.route('/api/job/<job_id>')
def api_job(job_id):
    job = get_job(job_id)
    if not job:
        return jsonify({"error": "Job not found"}), 404
    user_id, ownership_key, _ = resolve_actor()
    job_uid = job.get('user_id')
    job_skey = job.get('session_key')
    if job_uid:
        if user_id != job_uid:
            return jsonify({"error": "Access denied: job belongs to another account."}), 403
    elif job_skey:
        if user_id or (ownership_key != job_skey):
            return jsonify({"error": "Access denied: job belongs to another session."}), 403
    return jsonify(job)

@app.route('/api/analysis/<video_id>')
def api_get_analysis(video_id):
    user_id, ownership_key, _ = resolve_actor()
    share_token = (request.args.get('token') or '').strip() or None
    allowed, analysis, mode = can_access_dossier(
        video_id,
        user_id=user_id,
        ownership_key=ownership_key,
        share_token=share_token
    )
    if mode == 'forbidden':
        return jsonify({"error": "Access denied: this dossier is private."}), 403
    if not allowed or not analysis:
        return jsonify({"error": "Analysis not found for this video"}), 404
    return jsonify(analysis)

@app.route('/api/redeem', methods=['POST'])
def api_redeem():
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({"success": False, "message": "You must be logged in to redeem a code."}), 401
        
    data = request.get_json()
    code = data.get('code', '')
    if not code:
         return jsonify({"success": False, "message": "No code provided"}), 400
         
    res = redeem_code(code, user_id)
    return jsonify(res)

@app.route("/api/chat", methods=["POST"])
def chat():
    user_id, ownership_key, quota_session_key = resolve_actor()
    quota = check_quota(user_id=user_id, session_key=quota_session_key, required_credits=1)
    if not quota['allowed']:
        return jsonify({"error": "Quota limit reached. Please sign in or upgrade your plan."}), 402

    data = request.get_json()
    if not data or "question" not in data:
        return jsonify({"error": "No question provided"}), 400

    question = data["question"].strip()
    video_id = data.get("video_id", "").strip()
    share_token = (data.get("token") or request.args.get("token") or "").strip() or None

    # Hydrate directly from SQLite database if video_id is present, enforcing dossier isolation
    cached = None
    if video_id:
        allowed, cached_data, access_mode = can_access_dossier(
            video_id,
            user_id=user_id,
            ownership_key=ownership_key,
            share_token=share_token
        )
        if access_mode == 'forbidden':
            return jsonify({"error": "Access denied: this dossier is private."}), 403
        if allowed and isinstance(cached_data, dict):
            cached = cached_data

    # Retrieve video metadata
    meta = (cached.get("_meta") or {}) if cached else {}
    title = meta.get("title") or data.get("title", "YouTube Video")
    author = meta.get("author") or meta.get("author_name") or data.get("author", "Creator")
    duration = meta.get("duration") or data.get("duration", "")

    # Retrieve intelligence sections (favoring verified database record)
    ov = (cached.get("video_overview") or {}) if cached else {}
    summary = ov.get("summary") or data.get("summary", "")

    takeaways = (cached.get("key_takeaways") if cached else None) or data.get("key_takeaways") or data.get("takeaways", [])
    chapters = (cached.get("chapters") if cached else None) or (cached.get("timeline") if cached else None) or data.get("chapters", [])
    claims = (cached.get("claims") if cached else None) or data.get("claims", [])
    quotes = (cached.get("quotes") if cached else None) or data.get("quotes", [])
    insights = (cached.get("insights") if cached else None) or data.get("insights", [])
    
    learning = (cached.get("learning") or {}) if cached else {}
    study_notes = learning.get("study_notes") or data.get("concepts", [])
    definitions = learning.get("key_definitions") or []
    
    # Transcript segments (prefer full transcript_segments over truncated sample)
    raw_snippets = (
        (cached.get("transcript_segments") if cached else None)
        or (get_transcript_segments(video_id) if (cached and video_id) else None)
        or (cached.get("_transcript_sample") if cached else None)
        or data.get("snippets", [])
    )

    # Assemble structured intelligence context
    context_sections = []
    if summary:
        context_sections.append(f"EXECUTIVE SUMMARY:\n{summary}")

    if chapters:
        ch_lines = []
        for ch in chapters[:20]:
            if isinstance(ch, dict):
                t = ch.get("timestamp") or ch.get("start_time") or ch.get("time") or ""
                tit = ch.get("title") or ch.get("point") or ""
                summ = ch.get("summary", "")
                ch_lines.append(f"• [{t}] {tit}" + (f": {summ}" if summ else ""))
            else:
                ch_lines.append(f"• {ch}")
        if ch_lines:
            context_sections.append("CHAPTER TIMELINE & STRUCTURE:\n" + "\n".join(ch_lines))

    if takeaways:
        t_lines = []
        for t in takeaways[:12]:
            if isinstance(t, dict):
                tit = t.get("title") or t.get("takeaway") or ""
                desc = t.get("description", "")
                ts = t.get("timestamp", "")
                imp = t.get("importance", "")
                prefix = f"[{ts}] " if ts else ""
                suffix = f" (Priority: {imp})" if imp else ""
                t_lines.append(f"• {prefix}{tit}{suffix}: {desc}")
            else:
                t_lines.append(f"• {t}")
        if t_lines:
            context_sections.append("KEY TAKEAWAYS & EVIDENCE:\n" + "\n".join(t_lines))

    if claims:
        cl_lines = []
        for cl in claims[:10]:
            if isinstance(cl, dict):
                c_text = cl.get("claim", "")
                c_type = cl.get("type", "Claim")
                c_conf = cl.get("confidence", "")
                c_ts = cl.get("timestamp", "")
                cl_lines.append(f"• [{c_ts}] ({c_type}, Confidence: {c_conf}): {c_text}")
        if cl_lines:
            context_sections.append("VERIFIED CLAIMS & FACTUAL STATEMENTS:\n" + "\n".join(cl_lines))

    if quotes:
        q_lines = []
        for q in quotes[:8]:
            if isinstance(q, dict):
                q_text = q.get("quote", "")
                q_spk = q.get("speaker", author)
                q_ts = q.get("timestamp", "")
                q_lines.append(f"• [{q_ts}] {q_spk}: \"{q_text}\"")
        if q_lines:
            context_sections.append("DIRECT MEMORABLE QUOTES:\n" + "\n".join(q_lines))

    if definitions:
        d_lines = [f"• {d.get('term')}: {d.get('definition')} [{d.get('timestamp', '')}]" for d in definitions[:8] if isinstance(d, dict)]
        if d_lines:
            context_sections.append("KEY TERMINOLOGY & DEFINITIONS:\n" + "\n".join(d_lines))

    if study_notes:
        sn_lines = []
        for sn in study_notes[:8]:
            if isinstance(sn, dict):
                h = sn.get("heading") or sn.get("concept") or ""
                bullets = sn.get("bullets", [])
                if isinstance(bullets, list):
                    b_str = " ".join(bullets)
                else:
                    b_str = str(bullets)
                sn_lines.append(f"• {h}: {b_str}")
        if sn_lines:
            context_sections.append("STUDY NOTES & MECHANISMS:\n" + "\n".join(sn_lines))

    if insights:
        in_lines = [f"• [{i.get('timestamp', '')}] {i.get('text', '')}: {i.get('explanation', '')}" for i in insights[:6] if isinstance(i, dict)]
        if in_lines:
            context_sections.append("HIGH-LEVERAGE INSIGHTS:\n" + "\n".join(in_lines))

    analysis_context = "\n\n".join(context_sections)

    # Transcript RAG: Retrieve top matching segment windows for this specific question
    targeted_text = ""
    overview_transcript = ""
    if isinstance(raw_snippets, list) and raw_snippets:
        targeted_segments = search_transcript_segments(raw_snippets, question, max_segments=16)
        targeted_text = "\n".join([f"[{s.get('timestamp', '')}] {s.get('text', '')}" for s in targeted_segments if isinstance(s, dict)])
        overview_transcript = prepare_transcript_for_analysis(raw_snippets, max_chars=180000)
    elif isinstance(raw_snippets, str):
        overview_transcript = raw_snippets[:180000]

    # Format multi-turn conversation history
    history = data.get("history", [])
    history_str = ""
    if isinstance(history, list) and history:
        h_lines = []
        for turn in history[-6:]:
            role = "User" if turn.get("role") in ["user", "human"] else "Copilot"
            content = turn.get("content") or turn.get("text") or ""
            if content.strip():
                h_lines.append(f"{role}: {content.strip()}")
        if h_lines:
            history_str = "PREVIOUS CONVERSATION HISTORY:\n" + "\n".join(h_lines) + "\n\n"

    copilot_prompt = f"""You are LensYou Copilot, an elite AI video intelligence researcher, executive analyst, and master tutor with photographic recall of this video.

VIDEO TITLE: {title}
CHANNEL / SPEAKER: {author}
{f"DURATION: {duration}" if duration else ""}

{analysis_context}

{"HIGH-RELEVANCE TRANSCRIPT PASSAGES MATCHING USER'S QUERY:" if targeted_text else ""}
{targeted_text}

FULL TIMELINE EVIDENCE & TRANSCRIPT SAMPLE:
---
{overview_transcript}
---

{history_str}CURRENT USER QUESTION:
{question}

CRITICAL ACCURACY GUIDELINES:
1. Deliver comprehensive, rich, authoritative, and 100% video-grounded answers.
2. CITATION REQUIREMENT: For EVERY claim, insight, or quote, you MUST cite the exact timestamp in brackets like [MM:SS] (or [HH:MM:SS]) so the user can verify it directly in the video player.
3. DIRECT QUOTES: When referencing what was said, include verbatim quotes from the speaker wherever possible.
4. ACTIONABLE PROTOCOLS: When the user asks for a guide, routine, habit breakdown, or action plan: organize it logically into phases (e.g. Phase 1 / Morning, Phase 2 / Deep Work, Phase 3 / Evening) with explicit biological/practical rationale and corresponding video timestamps.
5. NO DISCLAIMERS: Never refuse to answer or output generic excuses like "the transcript is brief". Use all the chapter intelligence, claims, takeaways, and your analytical mastery to provide a definitive, high-value answer.
6. FORMATTING: Use clean markdown with clear subheadings (###), bullet points, and bold key terms. Never output raw hashtag symbols (#) as prefixes or section headers (e.g. write "### Phase 1: ...", never "#### Phase" or "# Phase").
"""

    try:
        key_pool = get_key_pool()
        res = call_gemini_with_fallback(copilot_prompt, key_pool=key_pool)
        ans_text = res.text.strip()
        # Normalize any #### or deeper markdown headers to ### and clean raw hash prefixes
        ans_text = re.sub(r'^\s*#{4,6}\s*', '### ', ans_text, flags=re.MULTILINE)

        from services.verification_service import ground_copilot_response
        from services.usage_service import parse_duration_seconds
        dur_secs = (meta.get("duration_seconds") if isinstance(meta, dict) else None) or parse_duration_seconds(duration)
        if not dur_secs or float(dur_secs) <= 0:
            if isinstance(raw_snippets, list) and raw_snippets:
                try:
                    dur_secs = max(
                        (
                            float(s.get("end") or (float(s.get("start") or 0) + float(s.get("duration") or 0)))
                            for s in raw_snippets
                            if isinstance(s, dict)
                        ),
                        default=0.0,
                    )
                except (TypeError, ValueError):
                    dur_secs = 0.0
        if not dur_secs or float(dur_secs) <= 0:
            dur_secs = 7200.0
        is_synthesized = bool(
            (cached.get("_is_synthesized") if cached else False)
            or (meta.get("is_synthesized") if isinstance(meta, dict) else False)
            or (isinstance(raw_snippets, list) and any(isinstance(s, dict) and s.get("is_synthesized") for s in raw_snippets))
        )
        strict_mode = bool(data.get("reject_ungrounded") or data.get("mode") == "evidence")

        ans_text, citations, grounding_summary = ground_copilot_response(
            ans_text,
            raw_snippets if isinstance(raw_snippets, list) else [],
            max_duration=float(dur_secs),
            reject_ungrounded=strict_mode,
            is_synthesized_transcript=is_synthesized
        )

        credit_res = consume_credits_atomic(
            user_id=user_id,
            session_key=quota_session_key,
            amount=1,
            reason='copilot_chat',
            video_id=video_id or None
        )
        if not credit_res.get('allowed') and 'limit' in quota:
            return jsonify({"error": "Insufficient credits.", "quota_info": credit_res}), 402

        return jsonify({
            "answer": ans_text,
            "video_id": video_id,
            "title": title,
            "citations": citations,
            "grounding_summary": grounding_summary
        })
    except Exception as e:
        return jsonify({"error": f"Copilot error: {str(e)}"}), 500

@app.route("/api/compare", methods=["POST"])
def compare():
    user_id, ownership_key, quota_session_key = resolve_actor()
    quota = check_quota(user_id=user_id, session_key=quota_session_key, required_credits=1)
    if not quota['allowed']:
        return jsonify({"error": "Quota limit reached. Please sign in or upgrade your plan.", "quota_info": quota}), 402

    data = request.get_json()
    if not data or "video_a" not in data or "video_b" not in data:
        return jsonify({"error": "No comparison data provided"}), 400

    title_a = data["video_a"].get("title", "Video A")
    title_b = data["video_b"].get("title", "Video B")
    summary_a = data["video_a"].get("video_overview", {}).get("summary", "")
    summary_b = data["video_b"].get("video_overview", {}).get("summary", "")
    
    prompt = f"""Compare these two videos: A: {title_a}, Summary A: {summary_a}, B: {title_b}, Summary B: {summary_b}. Return JSON with "title_a", "title_b", "comparison_matrix", "common_themes", "key_disagreements", "synthesis_verdict"."""
    try:
        key_pool = get_key_pool()
        res = call_gemini_with_fallback(prompt, response_mime_type="application/json", key_pool=key_pool)
        result = safe_json_parse(res.text)
        credit_res = consume_credits_atomic(
            user_id=user_id,
            session_key=quota_session_key,
            amount=1,
            reason='compare'
        )
        if not credit_res.get('allowed') and 'limit' in quota:
            return jsonify({"error": "Insufficient credits.", "quota_info": credit_res}), 402
        return jsonify(sanitize_data_strings(result))
    except Exception as e:
        return jsonify({"error": f"Comparison error: {str(e)}"}), 500

@app.route("/api/export-pdf", methods=["POST"])
def export_pdf():
    try:
        user_id, ownership_key, quota_session_key = resolve_actor()
        quota = check_quota(user_id=user_id, session_key=quota_session_key)
        if not quota['allowed'] and not user_id:
            return jsonify({"error": "Export requires active quota or an authenticated account. Please sign in or upgrade."}), 402

        data = request.get_json()
        if not data:
            return jsonify({"error": "No data provided"}), 400

        pdf_buf = generate_detailed_pdf(data)
        meta = data.get("_meta", {})
        video_id = meta.get("video_id", "analysis")
        import re
        title_slug = re.sub(r'[^a-zA-Z0-9_-]', '_', meta.get("title", video_id))[:30]
        filename = f"LensYou_{title_slug}_Report.pdf"

        return send_file(
            pdf_buf,
            mimetype="application/pdf",
            as_attachment=True,
            download_name=filename
        )
    except Exception as e:
        return jsonify({"error": f"Failed to generate PDF: {str(e)}"}), 500

@app.route("/api/usage-stats", methods=["GET"])
def usage_stats():
    # Return simple stats from DB
    return jsonify(get_stats())

_keepalive_started = False

def start_keepalive_daemon():
    """Background keep-alive daemon thread that pings <site_url>/api/health every 8 minutes on Render to prevent 50s cold-start spin-down."""
    global _keepalive_started
    if _keepalive_started:
        return

    site_url = os.getenv('RENDER_EXTERNAL_URL') or os.getenv('RENDER_EXTERNAL_HOSTNAME') or os.getenv('SITE_URL')
    is_render = bool(os.getenv('RENDER'))
    target_url = site_url or ('https://lensyou.onrender.com' if is_render else None)

    if not target_url:
        return

    _keepalive_started = True
    clean_target = target_url.strip().rstrip('/')
    if not clean_target.startswith(('http://', 'https://')):
        clean_target = f"https://{clean_target}"
    health_endpoint = f"{clean_target}/api/health"

    def _pinger():
        import requests
        print(f"  [Keepalive Daemon]: Started for {health_endpoint} (interval 8m)", flush=True)
        # Short initial delay to let server socket bind before initial warm-up ping
        time.sleep(15)
        while True:
            try:
                res = requests.get(health_endpoint, timeout=15)
                print(f"  [Keepalive Daemon]: Pinged {health_endpoint} -> HTTP {res.status_code}", flush=True)
            except Exception as e:
                print(f"  [Keepalive Daemon]: Ping attempt error: {e}", flush=True)
            time.sleep(480)  # 8 minutes

    t = threading.Thread(target=_pinger, daemon=True, name="lensyou-keepalive")
    t.start()

start_keepalive_daemon()

def find_available_port(preferred_port=5000):
    import socket
    for port in [preferred_port, 5500, 5050, 8080]:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(('0.0.0.0', port))
                return port
            except OSError:
                continue
    return preferred_port

if __name__ == '__main__':
    port = int(os.getenv('PORT', find_available_port(5000)))
    print(f"\n==========================================================")
    print(f" LensYou v2 — AI YouTube Video Intelligence Platform")
    print(f" Local: http://localhost:{port}")
    serve(app, host='0.0.0.0', port=port, threads=8)
