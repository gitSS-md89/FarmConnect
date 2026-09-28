"""Shared plumbing: database handle, auth, rate limits, images, pagination."""
from fastapi import HTTPException, Header, Request
from fastapi.concurrency import run_in_threadpool
import os
import logging
import uuid
import base64
import time
import bcrypt
import jwt as pyjwt
from typing import Optional
from datetime import datetime, timezone, timedelta
from farmhand import config as cfg
from motor.motor_asyncio import AsyncIOMotorClient

# tz_aware: datetimes come back as UTC-aware, so the API emits "+00:00" and phones show local time correctly
client = AsyncIOMotorClient(cfg.MONGO_URL, tz_aware=True)
db = client[cfg.DB_NAME]

def now_utc() -> datetime:
    return datetime.now(timezone.utc)

def uid(prefix: str = 'id') -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"

def hash_password(pw: str) -> str:
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt()).decode()

def verify_password(pw: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(pw.encode(), hashed.encode())
    except Exception:
        return False

# ---- Client IP (behind a reverse proxy) ----
def client_ip(request: Request) -> str:
    """Real client IP. Behind a proxy, request.client.host is the proxy itself, so
    every user would share one rate-limit bucket. We read X-Forwarded-For and take the
    entry added by our own trusted proxy (cfg.TRUSTED_PROXY_HOPS from the right), which a
    client cannot spoof. Set cfg.TRUSTED_PROXY_HOPS=0 when running without a proxy."""
    if cfg.CLIENT_IP_HEADER:
        v = request.headers.get(cfg.CLIENT_IP_HEADER, '').strip()
        if v:
            return v
    xff = request.headers.get('x-forwarded-for', '')
    if cfg.TRUSTED_PROXY_HOPS > 0 and xff:
        parts = [p.strip() for p in xff.split(',') if p.strip()]
        if parts:
            return parts[max(0, len(parts) - cfg.TRUSTED_PROXY_HOPS)]
    return request.client.host if request.client else 'unknown'

# ---- Rate limiting (fixed window, stored in Mongo so all workers share it) ----
async def rate_limit(key: str, max_calls: int, window_seconds: int):
    """Raise 429 if the key exceeded max_calls within the current window."""
    now = time.time()
    window_start = int(now // window_seconds) * window_seconds
    doc = await db.rate_limits.find_one_and_update(
        {"key": f"{key}:{window_start}"},
        {"$inc": {"count": 1},
         "$setOnInsert": {"expires_at": datetime.fromtimestamp(window_start + window_seconds, timezone.utc)}},
        upsert=True, return_document=True,
    )
    if doc and doc.get('count', 0) > max_calls:
        retry = int(window_start + window_seconds - now) + 1
        raise HTTPException(status_code=429, detail=f"Too many requests. Retry in {retry}s.")

async def daily_quota(user_id: str, feature: str, limit: int):
    """Persistent per-user daily counter; raise 429 when exceeded."""
    today = now_utc().strftime('%Y-%m-%d')
    key = f"{user_id}:{feature}:{today}"
    doc = await db.rate_quotas.find_one_and_update(
        {"key": key},
        {"$inc": {"count": 1}, "$setOnInsert": {"created_at": now_utc()}},
        upsert=True, return_document=True,
    )
    if doc and doc.get('count', 0) > limit:
        raise HTTPException(status_code=429, detail=f"Daily {feature} limit ({limit}) reached. Try again tomorrow.")

def make_jwt(user_id: str, token_version: int) -> str:
    payload = {
        "sub": user_id,
        "tv": token_version,
        "exp": now_utc() + timedelta(days=cfg.JWT_TTL_DAYS),
        "iat": now_utc(),
        "type": "jwt",
    }
    return pyjwt.encode(payload, cfg.JWT_SECRET, algorithm=cfg.JWT_ALGO)

async def get_current_user(authorization: Optional[str] = Header(None)):
    if not authorization or not authorization.lower().startswith('bearer '):
        raise HTTPException(status_code=401, detail='Not authenticated')
    token = authorization.split(' ', 1)[1].strip()
    if not token:
        raise HTTPException(status_code=401, detail='Not authenticated')
    # Try JWT first
    try:
        payload = pyjwt.decode(token, cfg.JWT_SECRET, algorithms=[cfg.JWT_ALGO])
        user = await db.users.find_one({"user_id": payload["sub"]}, {"_id": 0, "password_hash": 0})
        if user:
            expected_tv = int(user.get('token_version', 1))
            claim_tv = int(payload.get('tv', 0))
            if claim_tv != expected_tv:
                raise HTTPException(status_code=401, detail='Token revoked')
            return user
    except HTTPException:
        raise
    except Exception:
        pass
    # Try Emergent session_token
    session = await db.user_sessions.find_one({"session_token": token}, {"_id": 0})
    if session:
        exp = session.get('expires_at')
        if isinstance(exp, datetime):
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
            if exp < now_utc():
                raise HTTPException(status_code=401, detail='Session expired')
        user = await db.users.find_one({"user_id": session["user_id"]}, {"_id": 0, "password_hash": 0})
        if user:
            return user
    raise HTTPException(status_code=401, detail='Invalid token')

def is_admin(user: dict) -> bool:
    return (user.get('email') or '').lower() in cfg.ADMIN_EMAILS

async def require_admin(authorization: Optional[str]) -> dict:
    user = await get_current_user(authorization)
    if not is_admin(user):
        raise HTTPException(404, 'Not found')
    return user


def parse_cursor(before: str) -> datetime:
    # An unencoded '+' in a query string arrives as a space: accept both.
    try:
        dt = datetime.fromisoformat(before.strip().replace(' ', '+').replace('Z', '+00:00'))
    except ValueError:
        raise HTTPException(400, 'Invalid cursor')
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)

def page_query(q: dict, field: str, before: Optional[str]) -> dict:
    if before:
        q[field] = {"$lt": parse_cursor(before)}
    return q

# ---- Images ----
def strip_data_url(b64: str) -> str:
    if b64.startswith('data:'):
        # data:image/jpeg;base64,XXXX
        parts = b64.split(',', 1)
        if len(parts) == 2:
            return parts[1]
    return b64

# Images go to S3-compatible object storage (Cloudflare R2, AWS S3, ...) and only the URL
# is kept in Mongo. Without S3 settings (local dev) we fall back to the old behaviour and
# keep a data: URL, so nothing breaks.

_s3 = None  # boto3 client, created on first use

_IMAGE_TYPES = [(b'\xff\xd8\xff', 'image/jpeg', 'jpg'), (b'\x89PNG', 'image/png', 'png'), (b'RIFF', 'image/webp', 'webp')]

def is_url(v: Optional[str]) -> bool:
    return bool(v) and v.startswith(('http://', 'https://'))

def decode_image(b64: str) -> tuple:
    """Return (bytes, mime, ext) or raise 400 if this is not a JPEG/PNG/WebP image."""
    try:
        raw = base64.b64decode(strip_data_url(b64), validate=False)
    except Exception:
        raise HTTPException(400, 'Invalid image')
    for magic, mime, ext in _IMAGE_TYPES:
        if raw.startswith(magic) and (ext != 'webp' or raw[8:12] == b'WEBP'):
            return raw, mime, ext
    raise HTTPException(400, 'Only JPEG, PNG or WebP images are supported')

def _s3_client():
    global _s3
    if _s3 is None:
        import boto3
        _s3 = boto3.client('s3', endpoint_url=cfg.S3_ENDPOINT_URL, region_name=cfg.S3_REGION,
                           aws_access_key_id=os.environ.get('S3_ACCESS_KEY_ID'),
                           aws_secret_access_key=os.environ.get('S3_SECRET_ACCESS_KEY'))
    return _s3

async def store_image(b64: str, prefix: str) -> str:
    """Validate and store an uploaded image; return the URL to save on the record."""
    if is_url(b64):
        if cfg.S3_PUBLIC_BASE_URL and b64.startswith(cfg.S3_PUBLIC_BASE_URL + '/'):
            return b64  # already one of ours (client echoed it back)
        raise HTTPException(400, 'Invalid image')
    raw, mime, ext = decode_image(b64)
    if not (cfg.S3_BUCKET and cfg.S3_PUBLIC_BASE_URL):
        return f"data:{mime};base64,{base64.b64encode(raw).decode()}"
    key = f"{prefix}/{uuid.uuid4().hex}.{ext}"
    await run_in_threadpool(lambda: _s3_client().put_object(
        Bucket=cfg.S3_BUCKET, Key=key, Body=raw, ContentType=mime, CacheControl='public, max-age=31536000, immutable'))
    return f"{cfg.S3_PUBLIC_BASE_URL}/{key}"

async def delete_image(url: Optional[str]):
    """Best-effort removal of an image we stored earlier."""
    if not (url and cfg.S3_BUCKET and cfg.S3_PUBLIC_BASE_URL and url.startswith(cfg.S3_PUBLIC_BASE_URL + '/')):
        return
    key = url[len(cfg.S3_PUBLIC_BASE_URL) + 1:]
    try:
        await run_in_threadpool(lambda: _s3_client().delete_object(Bucket=cfg.S3_BUCKET, Key=key))
    except Exception:
        logging.warning('could not delete image %s', key)
