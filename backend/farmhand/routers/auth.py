"""Sign-up, login, Google sign-in, password reset, account settings and deletion."""
from fastapi import APIRouter, HTTPException, Header, Request
from fastapi.concurrency import run_in_threadpool
import logging
import re
import httpx
import jwt as pyjwt
from typing import Optional
from datetime import timezone, timedelta
from farmhand import config as cfg
from farmhand import core
from farmhand.core import (now_utc, uid, hash_password, verify_password, client_ip, rate_limit, make_jwt,
                           get_current_user, store_image, delete_image)
from farmhand.models import RegisterIn, LoginIn, AuthOut, GoogleIdTokenIn, GoogleSessionIn, UserSettingsIn, ForgotPasswordIn, ResetPasswordIn, ChangePasswordIn, DeleteAccountIn
from farmhand.currency import CURRENCY_SYMBOLS

router = APIRouter()

@router.post('/auth/register', response_model=AuthOut)
async def register(request: Request, body: RegisterIn):
    ip = client_ip(request)
    # Mobile carriers put many users behind one IP (CGNAT), so the per-IP cap is generous.
    await rate_limit(f"register:{ip}", max_calls=20, window_seconds=3600)
    existing = await core.db.users.find_one({"email": body.email.lower()})
    if existing:
        raise HTTPException(400, 'Registration failed')  # neutral (no enum leak)
    user_id = uid('u')
    doc = {
        "user_id": user_id,
        "email": body.email.lower(),
        "name": body.name,
        "password_hash": hash_password(body.password),
        "provider": "email",
        "picture": None,
        "primary_currency": "USD",
        "token_version": 1,
        "subscription": {"active": False, "plan": None, "renews_at": None},
        "created_at": now_utc(),
    }
    await core.db.users.insert_one(doc)
    token = make_jwt(user_id, 1)
    user = {k: v for k, v in doc.items() if k not in ('password_hash', '_id')}
    return {"token": token, "user": user}

@router.post('/auth/login', response_model=AuthOut)
async def login(request: Request, body: LoginIn):
    ip = client_ip(request)
    email_key = body.email.lower()
    await rate_limit(f"login:{ip}", max_calls=30, window_seconds=900)           # 30 attempts / 15 min per IP
    await rate_limit(f"login-email:{email_key}", max_calls=8, window_seconds=900)  # 8 per email / 15 min
    user = await core.db.users.find_one({"email": email_key}, {"_id": 0})
    if not user or not user.get('password_hash') or not verify_password(body.password, user['password_hash']):
        raise HTTPException(401, 'Invalid email or password')
    tv = int(user.get('token_version', 1))
    token = make_jwt(user['user_id'], tv)
    user_out = {k: v for k, v in user.items() if k != 'password_hash'}
    return {"token": token, "user": user_out}

async def upsert_google_user(email: str, name: str, picture: Optional[str]) -> dict:
    """Find or create the user for a verified Google email. Keeps a custom avatar."""
    existing = await core.db.users.find_one({"email": email}, {"_id": 0})
    if existing:
        if existing.get('deleted_at'):
            raise HTTPException(401, 'This account was deleted')
        updates = {}
        if not existing.get('picture') and picture:
            updates['picture'] = picture
        if not existing.get('name'):
            updates['name'] = name
        if updates:
            await core.db.users.update_one({"user_id": existing['user_id']}, {"$set": updates})
        return await core.db.users.find_one({"user_id": existing['user_id']}, {"_id": 0, "password_hash": 0})
    doc = {
        "user_id": uid('u'), "email": email, "name": name, "picture": picture,
        "provider": "google", "password_hash": None, "primary_currency": "USD", "token_version": 1,
        "subscription": {"active": False, "plan": None, "renews_at": None}, "created_at": now_utc(),
    }
    await core.db.users.insert_one(doc)
    doc.pop('_id', None)
    doc.pop('password_hash', None)
    return doc

def verify_google_id_token(token: str) -> dict:
    """Verify a Google ID token's signature, expiry and audience (sync; run in a thread)."""
    from google.oauth2 import id_token as g_id_token
    from google.auth.transport import requests as g_requests
    info = g_id_token.verify_oauth2_token(token, g_requests.Request())
    if info.get('aud') not in cfg.GOOGLE_CLIENT_IDS:
        raise ValueError('wrong audience')
    return info

@router.post('/auth/google', response_model=AuthOut)
async def google_login(request: Request, body: GoogleIdTokenIn):
    """Sign in with a Google ID token obtained on the device (expo-auth-session)."""
    await rate_limit(f"google:{client_ip(request)}", max_calls=30, window_seconds=900)
    if not cfg.GOOGLE_CLIENT_IDS:
        raise HTTPException(503, 'Google sign-in is not configured')
    try:
        info = await run_in_threadpool(verify_google_id_token, body.id_token)
    except Exception:
        raise HTTPException(401, 'Invalid Google sign-in')
    email = (info.get('email') or '').lower()
    if not email or not info.get('email_verified'):
        raise HTTPException(401, 'Google account email is not verified')
    user = await upsert_google_user(email, info.get('name') or 'Farmer', info.get('picture'))
    token = make_jwt(user['user_id'], int(user.get('token_version', 1)))
    return {"token": token, "user": user}

@router.post('/auth/google/session', response_model=AuthOut)
async def google_session(body: GoogleSessionIn):
    """Legacy Emergent-managed Google sign-in. Off unless cfg.EMERGENT_AUTH_ENABLED=true."""
    if not cfg.EMERGENT_AUTH_ENABLED:
        raise HTTPException(410, 'Please update the app to sign in with Google')
    async with httpx.AsyncClient(timeout=15) as hc:
        r = await hc.get(
            'https://demobackend.emergentagent.com/auth/v1/env/oauth/session-data',
            headers={'X-Session-ID': body.session_id},
        )
    if r.status_code != 200:
        raise HTTPException(401, 'Invalid session')
    data = r.json()
    email = data.get('email', '').lower()
    name = data.get('name', 'User')
    picture = data.get('picture')
    session_token = data.get('session_token')
    if not email or not session_token:
        raise HTTPException(401, 'Invalid session data')
    existing = await core.db.users.find_one({"email": email}, {"_id": 0})
    if existing:
        user_id = existing['user_id']
        await core.db.users.update_one({"user_id": user_id}, {"$set": {"name": name, "picture": picture}})
    else:
        user_id = uid('u')
        await core.db.users.insert_one({
            "user_id": user_id,
            "email": email,
            "name": name,
            "picture": picture,
            "provider": "google",
            "password_hash": None,
            "primary_currency": "USD",
            "token_version": 1,
            "subscription": {"active": False, "plan": None, "renews_at": None},
            "created_at": now_utc(),
        })
    # Store session
    await core.db.user_sessions.insert_one({
        "session_token": session_token,
        "user_id": user_id,
        "expires_at": now_utc() + timedelta(days=7),
        "created_at": now_utc(),
    })
    user = await core.db.users.find_one({"user_id": user_id}, {"_id": 0, "password_hash": 0})
    return {"token": session_token, "user": user}

@router.get('/me')
async def get_me(authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    return user

@router.post('/auth/logout')
async def logout(authorization: Optional[str] = Header(None)):
    if not authorization or not authorization.lower().startswith('bearer '):
        return {"ok": True}
    token = authorization.split(' ', 1)[1].strip()
    # Try to identify user via JWT; if valid, bump token_version to revoke all JWTs
    try:
        payload = pyjwt.decode(token, cfg.JWT_SECRET, algorithms=[cfg.JWT_ALGO])
        await core.db.users.update_one({"user_id": payload.get("sub")}, {"$inc": {"token_version": 1}})
    except Exception:
        pass
    # Also drop the Emergent OAuth session if this was a session_token
    await core.db.user_sessions.delete_one({"session_token": token})
    return {"ok": True}

RESET_CODE_TTL_MIN = 30
RESET_MAX_ATTEMPTS = 5

def _code_hash(email: str, code: str) -> str:
    import hmac, hashlib
    return hmac.new(cfg.JWT_SECRET.encode(), f"{email}:{code}".encode(), hashlib.sha256).hexdigest()

async def send_email(to: str, subject: str, text: str):
    """Send a plain-text email through Resend. Without a key (dev), log it instead."""
    if not cfg.RESEND_API_KEY:
        if cfg.IS_PROD:
            logging.error('cfg.RESEND_API_KEY is not set; could not email %s', to)
        else:
            logging.info('EMAIL (dev, not sent) to=%s subject=%s\n%s', to, subject, text)
        return
    async with httpx.AsyncClient(timeout=15) as hc:
        r = await hc.post('https://api.resend.com/emails',
                          headers={'Authorization': f'Bearer {cfg.RESEND_API_KEY}'},
                          json={'from': cfg.EMAIL_FROM, 'to': [to], 'subject': subject, 'text': text})
    if r.status_code >= 300:
        logging.error('email send failed: %s %s', r.status_code, r.text[:200])

@router.post('/auth/password/forgot')
async def forgot_password(request: Request, body: ForgotPasswordIn):
    """Email a 6-digit reset code. Always answers the same way, so it can't reveal who has an account."""
    email = body.email.lower()
    await rate_limit(f"forgot-ip:{client_ip(request)}", max_calls=20, window_seconds=3600)
    await rate_limit(f"forgot:{email}", max_calls=3, window_seconds=3600)
    user = await core.db.users.find_one({"email": email}, {"_id": 0, "user_id": 1, "name": 1})
    if user:
        import secrets
        code = f"{secrets.randbelow(1_000_000):06d}"
        await core.db.password_resets.replace_one(
            {"email": email},
            {"email": email, "code_hash": _code_hash(email, code), "attempts": 0,
             "expires_at": now_utc() + timedelta(minutes=RESET_CODE_TTL_MIN)},
            upsert=True,
        )
        await send_email(email, 'Your Farm Hand password reset code',
                         f"Hi {user.get('name') or 'there'},\n\nYour Farm Hand reset code is {code}. "
                         f"It expires in {RESET_CODE_TTL_MIN} minutes.\n\n"
                         "If you didn't ask for this, you can ignore this email.")
    return {"ok": True, "message": "If an account exists for that email, a reset code has been sent."}

@router.post('/auth/password/reset', response_model=AuthOut)
async def reset_password(request: Request, body: ResetPasswordIn):
    email = body.email.lower()
    await rate_limit(f"reset-ip:{client_ip(request)}", max_calls=30, window_seconds=900)
    rec = await core.db.password_resets.find_one({"email": email})
    exp = rec.get('expires_at') if rec else None
    if exp is not None and exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    if not rec or exp < now_utc() or rec.get('attempts', 0) >= RESET_MAX_ATTEMPTS:
        raise HTTPException(400, 'This code is invalid or expired. Request a new one.')
    import hmac
    if not hmac.compare_digest(rec['code_hash'], _code_hash(email, body.code)):
        await core.db.password_resets.update_one({"email": email}, {"$inc": {"attempts": 1}})
        raise HTTPException(400, 'This code is invalid or expired. Request a new one.')
    await core.db.password_resets.delete_one({"email": email})
    # New password, and sign out every existing session.
    user = await core.db.users.find_one_and_update(
        {"email": email},
        {"$set": {"password_hash": hash_password(body.new_password)}, "$inc": {"token_version": 1}},
        return_document=True, projection={"_id": 0},
    )
    if not user:
        raise HTTPException(400, 'This code is invalid or expired. Request a new one.')
    await core.db.user_sessions.delete_many({"user_id": user['user_id']})
    user.pop('password_hash', None)
    return {"token": make_jwt(user['user_id'], int(user.get('token_version', 1))), "user": user}

@router.post('/auth/password/change', response_model=AuthOut)
async def change_password(body: ChangePasswordIn, authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    await rate_limit(f"pwchange:{user['user_id']}", max_calls=8, window_seconds=900)
    full = await core.db.users.find_one({"user_id": user['user_id']}, {"_id": 0, "password_hash": 1})
    if not full.get('password_hash') or not verify_password(body.current_password, full['password_hash']):
        raise HTTPException(400, 'Current password is incorrect')
    fresh = await core.db.users.find_one_and_update(
        {"user_id": user['user_id']},
        {"$set": {"password_hash": hash_password(body.new_password)}, "$inc": {"token_version": 1}},
        return_document=True, projection={"_id": 0, "password_hash": 0},
    )
    return {"token": make_jwt(fresh['user_id'], int(fresh.get('token_version', 1))), "user": fresh}

@router.delete('/users/me')
async def delete_account(body: DeleteAccountIn, authorization: Optional[str] = Header(None)):
    """Permanently delete the account and everything it owns (App Store / Play requirement)."""
    user = await get_current_user(authorization)
    if body.confirm != 'DELETE':
        raise HTTPException(400, 'Type DELETE to confirm')
    full = await core.db.users.find_one({"user_id": user['user_id']}, {"_id": 0})
    if full.get('password_hash'):
        await rate_limit(f"delete:{user['user_id']}", max_calls=5, window_seconds=900)
        if not body.password or not verify_password(body.password, full['password_hash']):
            raise HTTPException(400, 'Password is incorrect')
    owner = user['user_id']
    images = [full.get('picture'), full.get('background_image')]
    images += [f.get('logo') for f in await core.db.farms.find({"owner_id": owner}, {"_id": 0, "logo": 1}).to_list(1000)]
    images += [p.get('image_url') for p in await core.db.posts.find({"user_id": owner}, {"_id": 0, "image_url": 1}).to_list(10000)]
    my_posts = [p['post_id'] for p in await core.db.posts.find({"user_id": owner}, {"_id": 0, "post_id": 1}).to_list(10000)]
    for coll in ('farms', 'produce', 'sellers', 'sales', 'investments'):
        await core.db[coll].delete_many({"owner_id": owner})
    await core.db.chat_messages.delete_many({"user_id": owner})
    await core.db.posts.delete_many({"user_id": owner})
    await core.db.reports.delete_many({"$or": [{"reporter_id": owner}, {"post_id": {"$in": my_posts}}]})
    await core.db.posts.update_many({"liked_by": owner}, {"$pull": {"liked_by": owner}, "$inc": {"likes": -1}})
    await core.db.users.update_many({"blocked_users": owner}, {"$pull": {"blocked_users": owner}})
    await core.db.user_sessions.delete_many({"user_id": owner})
    await core.db.password_resets.delete_many({"email": full.get('email')})
    await core.db.rate_quotas.delete_many({"key": {"$regex": f"^{re.escape(owner)}:"}})
    await core.db.users.delete_one({"user_id": owner})
    for url in images:
        await delete_image(url)
    return {"ok": True}

@router.patch('/users/me/settings')
async def update_user_settings(body: UserSettingsIn, authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    updates: dict = {}
    if body.primary_currency is not None:
        if body.primary_currency not in CURRENCY_SYMBOLS:
            raise HTTPException(400, 'Unsupported currency')
        updates['primary_currency'] = body.primary_currency
    old_images = []
    if body.picture is not None:
        # Empty string clears the avatar
        updates['picture'] = await store_image(body.picture, f"avatars/{user['user_id']}") if body.picture else None
        old_images.append(user.get('picture'))
    if body.background_image is not None:
        updates['background_image'] = (await store_image(body.background_image, f"backgrounds/{user['user_id']}")
                                       if body.background_image else None)
        old_images.append(user.get('background_image'))
    if not updates:
        raise HTTPException(400, 'No changes provided')
    await core.db.users.update_one({"user_id": user['user_id']}, {"$set": updates})
    for old in old_images:
        if old not in updates.values():
            await delete_image(old)
    fresh = await core.db.users.find_one({"user_id": user['user_id']}, {"_id": 0, "password_hash": 0})
    return fresh
