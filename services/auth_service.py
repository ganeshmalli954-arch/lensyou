import hashlib
import os
from services.storage_service import (
    get_user, get_user_by_provider, create_user,
    get_anon_session, increment_anon_quota, update_user_quota, update_user_plan,
    log_event, consume_credits_atomic as _storage_consume_credits_atomic,
    record_credit_ledger_entry
)

QUOTA_ANONYMOUS = 3
QUOTA_FREE = 5
LEGACY_UNLIMITED_CREDIT_CAP = 120
PLAN_QUOTAS = {'free': 5, 'pack10': 15, 'pack50': 55, 'pro120': 120, 'unlimited': -1}

def get_session_key(ip: str, fingerprint: str = '') -> str:
    raw = f'{ip}:{fingerprint}'
    return hashlib.sha256(raw.encode()).hexdigest()[:32]

def get_owner_emails() -> list:
    raw = os.getenv('OWNER_EMAIL', 'ganeshmalli954@gmail.com')
    return [e.strip().lower() for e in raw.split(',') if e.strip()]

def is_owner(email: str) -> bool:
    if not email: return False
    return email.strip().lower() in get_owner_emails()

def check_quota(user_id=None, session_key=None, required_credits: int = 1) -> dict:
    if required_credits is None or required_credits < 1:
        required_credits = 1

    if user_id:
        user = get_user(user_id)
        if not user:
            return {'allowed': False, 'reason': 'User not found', 'remaining': 0, 'required_credits': required_credits, 'is_owner': False}
        
        # Check if owner email
        user_email = (user.get('email') or '').lower()
        if user_email and is_owner(user_email):
            if user.get('plan') != 'unlimited' or user.get('quota_limit') != -1:
                update_user_plan(user_id, 'unlimited', -1)
            return {
                'allowed': True,
                'used': user.get('quota_used', 0),
                'quota_used': user.get('quota_used', 0),
                'limit': -1,
                'quota_limit': -1,
                'remaining': 999999,
                'required_credits': required_credits,
                'plan': 'unlimited (owner)',
                'is_owner': True
            }

        quota_used = int(user.get('quota_used') or 0)
        raw_limit = int(user.get('quota_limit') if user.get('quota_limit') is not None else QUOTA_FREE)

        # Non-owner users on legacy 'unlimited' / -1 are capped at finite LEGACY_UNLIMITED_CREDIT_CAP
        if user.get('plan') == 'unlimited' or raw_limit == -1:
            remaining = max(0, LEGACY_UNLIMITED_CREDIT_CAP - quota_used)
            allowed = remaining >= required_credits
            return {
                'allowed': allowed,
                'used': quota_used,
                'quota_used': quota_used,
                'limit': LEGACY_UNLIMITED_CREDIT_CAP,
                'quota_limit': LEGACY_UNLIMITED_CREDIT_CAP,
                'remaining': remaining,
                'required_credits': required_credits,
                'plan': user.get('plan', 'unlimited'),
                'is_owner': False
            }

        quota_limit = max(0, raw_limit)
        remaining = max(0, quota_limit - quota_used)
        allowed = remaining >= required_credits
        return {
            'allowed': allowed,
            'used': quota_used,
            'quota_used': quota_used,
            'limit': quota_limit,
            'quota_limit': quota_limit,
            'remaining': remaining,
            'required_credits': required_credits,
            'plan': user['plan'],
            'is_owner': False
        }
    else:
        session = get_anon_session(session_key)
        quota_used = int(session.get('quota_used') or 0)
        quota_limit = QUOTA_ANONYMOUS
        remaining = max(0, quota_limit - quota_used)
        allowed = remaining >= required_credits
        return {
            'allowed': allowed,
            'used': quota_used,
            'quota_used': quota_used,
            'limit': quota_limit,
            'quota_limit': quota_limit,
            'remaining': remaining,
            'required_credits': required_credits,
            'plan': 'anonymous',
            'is_owner': False
        }

def increment_quota(user_id=None, session_key=None, amount: int = 1):
    if amount is None or amount < 1:
        amount = 1
    if user_id:
        update_user_quota(user_id, increment=amount)
    elif session_key:
        increment_anon_quota(session_key, amount=amount)


def consume_credits_atomic(
    user_id=None,
    session_key=None,
    amount: int = 1,
    reason: str = 'analysis',
    video_id: str = None,
    job_id: str = None
) -> dict:
    return _storage_consume_credits_atomic(
        user_id=user_id,
        session_key=session_key,
        amount=amount,
        reason=reason,
        video_id=video_id,
        job_id=job_id,
        anon_limit=QUOTA_ANONYMOUS,
        legacy_cap=LEGACY_UNLIMITED_CREDIT_CAP,
    )


def apply_credit_topup(user_id: str, plan: str, quota_grant: int, reason: str = 'purchase') -> dict:
    """
    Applies an additive credit top-up to a user account, normalizing legacy -1 limits
    so users never compute `-1 + N` and always receive full purchased credits.
    """
    user = get_user(user_id)
    if not user:
        return {'success': False, 'error': 'User not found'}
    cur_limit = int(user.get('quota_limit') if user.get('quota_limit') is not None else QUOTA_FREE)
    cur_used = int(user.get('quota_used') or 0)
    if cur_limit == -1:
        base_limit = max(LEGACY_UNLIMITED_CREDIT_CAP, cur_used)
    else:
        base_limit = max(0, cur_limit)
    new_limit = base_limit + int(quota_grant)
    update_user_plan(user_id, plan, new_limit)
    balance_after = max(0, new_limit - cur_used)
    record_credit_ledger_entry(
        user_id=user_id,
        delta=int(quota_grant),
        balance_after=balance_after,
        reason=reason,
    )
    return {
        'success': True,
        'plan': plan,
        'quota_limit': new_limit,
        'quota_used': cur_used,
        'remaining': balance_after,
    }


def get_or_create_user(provider, provider_id, email, name, avatar_url) -> dict:
    existing = get_user_by_provider(provider, provider_id, email=email, name=name, avatar_url=avatar_url)
    if existing:
        if email and is_owner(email) and existing.get('plan') != 'unlimited':
            update_user_plan(existing['id'], 'unlimited', -1)
            existing = get_user(existing['id'])
        log_event('INFO', f"User {email or existing.get('name', 'Anonymous')} signed in via {provider}", source='auth')
        return existing

    user_id = create_user(provider, provider_id, email, name, avatar_url)
    if email and is_owner(email):
        update_user_plan(user_id, 'unlimited', -1)
    new_user = get_user(user_id)
    log_event('INFO', f"New user registered: {email or name} via {provider}", source='auth')
    return new_user

PLAN_CONFIG = {
    'anonymous': {
        'name': 'Guest',
        'quota': 3,
        'history_limit': 5,
        'price': 0,
        'price_display': 'Free',
        'features': ['Standard 9-stage analysis', '3 free analyses', '5 history items', 'Unlimited video length (lectures & podcasts)']
    },
    'free': {
        'name': 'Free Tier',
        'quota': 5,
        'history_limit': 10,
        'price': 0,
        'price_display': 'Free',
        'features': ['Google Account Sync', '5 video analyses', '10 history items', 'PDF dossier export', 'Unlimited video length (1-4+ hr lectures)']
    },
    'pack10': {
        'name': '10-Video Pack',
        'quota': 15,
        'quota_grant': 10,
        'history_limit': 50,
        'price': 50,
        'price_display': '₹50',
        'price_usd': 2.99,
        'price_display_usd': '$2.99',
        'features': ['15 video analyses (+10 extra)', '50 history items', 'Priority model inference', 'Full PDF dossier export', 'Unlimited video length (1-4+ hr lectures)']
    },
    'pack50': {
        'name': '50-Video Pack',
        'quota': 55,
        'quota_grant': 50,
        'history_limit': 100,
        'price': 70,
        'price_display': '₹70',
        'price_usd': 3.99,
        'price_display_usd': '$3.99',
        'features': ['55 video analyses (+50 extra)', '100 history items', 'Priority model inference', 'Deep Copilot evidence mode', 'Unlimited video length (1-4+ hr lectures)']
    },
    'pro120': {
        'name': 'Pro 120 Credit Pack',
        'quota': 120,
        'quota_grant': 120,
        'history_limit': 500,
        'price': 99,
        'price_display': '₹99',
        'price_usd': 4.99,
        'price_display_usd': '$4.99',
        'features': ['120 analysis credits (1 credit per 15-min block)', 'Full 500-item history retention', 'Priority Model Intelligence', 'PDF dossier exports', 'Grounded Copilot Evidence Mode', 'Unlimited video length (1-4+ hr lectures)']
    },
    'unlimited': {
        'name': 'Unlimited Pro (Legacy)',
        'quota': -1,
        'history_limit': 500,
        'price': 99,
        'price_display': '₹99/mo',
        'price_usd': 4.99,
        'price_display_usd': '$4.99/mo',
        'is_legacy': True,
        'hidden_from_ui': True,
        'features': ['Legacy plan (capped at 120 credits)', 'Full 500-item history retention', 'Priority Model Intelligence', 'PDF dossiers', 'Grounded Copilot Evidence Mode', 'Unlimited video length (1-4+ hr lectures)']
    }
}

def get_plan_history_limit(plan: str) -> int:
    cfg = PLAN_CONFIG.get(plan, PLAN_CONFIG['free'])
    return cfg.get('history_limit', 10)

def is_admin(password: str = None, user_id: str = None) -> bool:
    if user_id:
        user = get_user(user_id)
        if user and is_owner(user.get('email', '')):
            return True
    admin_pass = os.getenv('ADMIN_PASSWORD', '')
    if not admin_pass or not password:
        return False
    return password == admin_pass
