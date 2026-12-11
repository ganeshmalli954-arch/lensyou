import os
import secrets
import string
from services.storage_service import (
    get_redemption_code, mark_code_used, create_redemption_code,
    update_user_plan, get_user, log_event
)
from services.auth_service import apply_credit_topup, LEGACY_UNLIMITED_CREDIT_CAP

PLAN_CONFIG = {
    'pack10': {'quota_grant': 10, 'display': '10-Credit Pack', 'price': '₹50'},
    'pack50': {'quota_grant': 50, 'display': '50-Credit Pack', 'price': '₹70'},
    'pro120': {'quota_grant': 120, 'display': 'Pro 120 Credit Pack', 'price': '₹99'},
    'unlimited': {'quota_grant': 120, 'display': 'Pro 120 Credit Pack (Legacy)', 'price': '₹99', 'is_legacy': True},
}

def redeem_code(code: str, user_id: str) -> dict:
    code = (code or '').strip().upper()
    if not code:
        return {'success': False, 'message': 'Invalid code. Please check and try again.'}

    record = get_redemption_code(code)
    if not record:
        return {'success': False, 'message': 'Invalid code. Please check and try again.'}
    if record['used']:
        return {'success': False, 'message': 'This code has already been used.'}

    plan = record['plan']
    quota_grant = int(record.get('quota_grant') or 0)
    user = get_user(user_id)
    if not user:
        return {'success': False, 'message': 'User account not found.'}

    # Normalize legacy unlimited grants to finite 120-credit top-up
    if plan == 'unlimited' or quota_grant <= 0:
        plan = 'pro120'
        quota_grant = LEGACY_UNLIMITED_CREDIT_CAP

    topup_res = apply_credit_topup(user_id, plan, quota_grant, reason=f'redeem_{code}')
    if not topup_res.get('success'):
        return {'success': False, 'message': topup_res.get('error', 'Failed to apply credit code.')}

    new_limit = topup_res['quota_limit']
    mark_code_used(code, user_id)
    log_event('INFO', f"User {user.get('email') or user_id} redeemed promo code for plan '{plan}' (+{quota_grant} credits)", source='code_service')
    return {
        'success': True,
        'message': f"Code redeemed! +{quota_grant} credits added (total limit: {new_limit}).",
        'plan': plan,
        'credits_added': quota_grant,
        'quota_limit': new_limit
    }

def generate_codes_batch(plan: str, count: int) -> list:
    codes = []
    config = PLAN_CONFIG.get(plan)
    if not config: return []
    target_plan = 'pro120' if plan == 'unlimited' else plan
    for _ in range(count):
        code = create_redemption_code(target_plan, config['quota_grant'])
        codes.append(code)
    return codes
