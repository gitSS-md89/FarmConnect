from fastapi import FastAPI, APIRouter, HTTPException, Header, Request
from fastapi.concurrency import run_in_threadpool
from dotenv import load_dotenv
from starlette.middleware.cors import CORSMiddleware
from motor.motor_asyncio import AsyncIOMotorClient
import os
import logging
import uuid
import asyncio
import re
import base64
import httpx
import bcrypt
import jwt as pyjwt
from pathlib import Path
from pydantic import BaseModel, Field, EmailStr
from typing import List, Optional, Literal
from datetime import datetime, timezone, timedelta

import time

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / '.env')

# ---- Config ----
MONGO_URL = os.environ['MONGO_URL']
DB_NAME = os.environ['DB_NAME']
JWT_SECRET = os.environ['JWT_SECRET']  # required — fail closed if missing
EMERGENT_LLM_KEY = os.environ.get('EMERGENT_LLM_KEY', '')  # legacy, optional
GEMINI_API_KEY = os.environ.get('GEMINI_API_KEY', '')
GEMINI_MODEL = os.environ.get('GEMINI_MODEL', 'gemini-flash-latest')
GOOGLE_CLIENT_IDS = {c.strip() for c in os.environ.get('GOOGLE_CLIENT_IDS', '').split(',') if c.strip()}
EMERGENT_AUTH_ENABLED = os.environ.get('EMERGENT_AUTH_ENABLED', 'false').lower() == 'true'
MARKETPLACE_ENABLED = os.environ.get('MARKETPLACE_ENABLED', 'false').lower() == 'true'
ADMIN_EMAILS = {e.strip().lower() for e in os.environ.get('ADMIN_EMAILS', '').split(',') if e.strip()}
RESEND_API_KEY = os.environ.get('RESEND_API_KEY', '')
EMAIL_FROM = os.environ.get('EMAIL_FROM', 'Farm Hand <no-reply@example.com>')
APP_ENV = os.environ.get('APP_ENV', 'development').lower()
IS_PROD = APP_ENV == 'production'
TRUSTED_PROXY_HOPS = int(os.environ.get('TRUSTED_PROXY_HOPS', '1'))
# If your host/CDN sets a single trusted client-IP header (Cloudflare: cf-connecting-ip,
# Render/Akamai: true-client-ip), name it here and it takes precedence over X-Forwarded-For.
CLIENT_IP_HEADER = os.environ.get('CLIENT_IP_HEADER', '').strip().lower()
SENTRY_DSN = os.environ.get('SENTRY_DSN', '')
FX_ENABLED = os.environ.get('FX_LIVE_RATES', 'true').lower() == 'true'
if SENTRY_DSN:
    import sentry_sdk
    sentry_sdk.init(dsn=SENTRY_DSN, environment=APP_ENV, send_default_pii=False,
                    traces_sample_rate=float(os.environ.get('SENTRY_TRACES_SAMPLE_RATE', '0.1')))
if IS_PROD and len(JWT_SECRET) < 32:
    raise RuntimeError('JWT_SECRET must be at least 32 characters in production')
JWT_ALGO = 'HS256'
JWT_TTL_DAYS = 7  # shortened from 30

# ---- Payload caps ----
MAX_TEXT = 4000
MAX_NAME = 200
MAX_B64_IMAGE = 2_500_000  # ~1.8 MB decoded

# tz_aware: datetimes come back as UTC-aware, so the API emits "+00:00" and phones show local time correctly
client = AsyncIOMotorClient(MONGO_URL, tz_aware=True)
db = client[DB_NAME]

app = FastAPI(title='Farm Hand API')
api_router = APIRouter(prefix="/api")

# ==================== Helpers ====================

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
    entry added by our own trusted proxy (TRUSTED_PROXY_HOPS from the right), which a
    client cannot spoof. Set TRUSTED_PROXY_HOPS=0 when running without a proxy."""
    if CLIENT_IP_HEADER:
        v = request.headers.get(CLIENT_IP_HEADER, '').strip()
        if v:
            return v
    xff = request.headers.get('x-forwarded-for', '')
    if TRUSTED_PROXY_HOPS > 0 and xff:
        parts = [p.strip() for p in xff.split(',') if p.strip()]
        if parts:
            return parts[max(0, len(parts) - TRUSTED_PROXY_HOPS)]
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
        "exp": now_utc() + timedelta(days=JWT_TTL_DAYS),
        "iat": now_utc(),
        "type": "jwt",
    }
    return pyjwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGO)

async def get_current_user(authorization: Optional[str] = Header(None)):
    if not authorization or not authorization.lower().startswith('bearer '):
        raise HTTPException(status_code=401, detail='Not authenticated')
    token = authorization.split(' ', 1)[1].strip()
    if not token:
        raise HTTPException(status_code=401, detail='Not authenticated')
    # Try JWT first
    try:
        payload = pyjwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGO])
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

# ==================== Models ====================

class RegisterIn(BaseModel):
    email: EmailStr
    password: str = Field(..., min_length=8, max_length=128)
    name: str = Field(..., min_length=1, max_length=MAX_NAME)

class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(..., min_length=1, max_length=128)

class AuthOut(BaseModel):
    token: str
    user: dict

class GoogleIdTokenIn(BaseModel):
    id_token: str = Field(..., min_length=10, max_length=4096)

class GoogleSessionIn(BaseModel):
    session_id: str = Field(..., min_length=1, max_length=1024)

class FarmIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=MAX_NAME)
    location: Optional[str] = Field(None, max_length=MAX_NAME)
    size_acres: Optional[float] = Field(None, ge=0)
    description: Optional[str] = Field(None, max_length=MAX_TEXT)
    currency: Optional[str] = Field(None, max_length=8)
    default_unit: Optional[str] = Field(None, max_length=24)

class FarmUpdateIn(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=MAX_NAME)
    location: Optional[str] = Field(None, max_length=MAX_NAME)
    size_acres: Optional[float] = Field(None, ge=0)
    description: Optional[str] = Field(None, max_length=MAX_TEXT)
    currency: Optional[str] = Field(None, max_length=8)
    default_unit: Optional[str] = Field(None, max_length=24)
    logo: Optional[str] = Field(None, max_length=MAX_B64_IMAGE)

class UserSettingsIn(BaseModel):
    primary_currency: Optional[str] = Field(None, max_length=8)
    picture: Optional[str] = Field(None, max_length=MAX_B64_IMAGE)
    background_image: Optional[str] = Field(None, max_length=MAX_B64_IMAGE)

class ProduceIn(BaseModel):
    farm_id: str = Field(..., max_length=64)
    name: str = Field(..., min_length=1, max_length=MAX_NAME)
    category: str = Field(..., min_length=1, max_length=64)
    quantity: float = Field(..., ge=0)
    unit: Optional[str] = Field(None, max_length=24)
    low_stock_threshold: Optional[float] = Field(0, ge=0)
    notes: Optional[str] = Field(None, max_length=MAX_TEXT)

class SellerIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=MAX_NAME)
    contact: Optional[str] = Field(None, max_length=MAX_NAME)
    location: Optional[str] = Field(None, max_length=MAX_NAME)
    currency: Optional[str] = Field(None, max_length=8)

class SellerCurrencyIn(BaseModel):
    currency: str = Field(..., max_length=8)

class SaleIn(BaseModel):
    farm_id: str = Field(..., max_length=64)
    produce_id: str = Field(..., max_length=64)
    seller_id: str = Field(..., max_length=64)
    quantity: float
    rate: float  # per unit
    notes: Optional[str] = Field(None, max_length=MAX_TEXT)

class SaleUpdateIn(BaseModel):
    quantity: Optional[float] = Field(None, gt=0)
    rate: Optional[float] = Field(None, gt=0)
    notes: Optional[str] = Field(None, max_length=MAX_TEXT)

class VoidIn(BaseModel):
    reason: Optional[str] = Field(None, max_length=200)

class ProduceUpdateIn(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=MAX_NAME)
    category: Optional[str] = Field(None, min_length=1, max_length=64)
    quantity: Optional[float] = Field(None, ge=0)          # set stock to an exact count
    unit: Optional[str] = Field(None, min_length=1, max_length=24)
    low_stock_threshold: Optional[float] = Field(None, ge=0)
    notes: Optional[str] = Field(None, max_length=MAX_TEXT)

class RestockIn(BaseModel):
    quantity: float = Field(..., gt=0)
    note: Optional[str] = Field(None, max_length=200)

class InvestmentIn(BaseModel):
    farm_id: str = Field(..., max_length=64)
    category: str = Field(..., min_length=1, max_length=64)
    amount: float = Field(..., gt=0)
    currency: Optional[str] = Field(None, max_length=8)
    description: Optional[str] = Field(None, max_length=MAX_TEXT)

class PostIn(BaseModel):
    content: str = Field(..., min_length=1, max_length=MAX_TEXT)
    image_base64: Optional[str] = Field(None, max_length=MAX_B64_IMAGE)

class ForgotPasswordIn(BaseModel):
    email: EmailStr

class ResetPasswordIn(BaseModel):
    email: EmailStr
    code: str = Field(..., min_length=6, max_length=6)
    new_password: str = Field(..., min_length=8, max_length=128)

class ChangePasswordIn(BaseModel):
    current_password: str = Field(..., min_length=1, max_length=128)
    new_password: str = Field(..., min_length=8, max_length=128)

class DeleteAccountIn(BaseModel):
    password: Optional[str] = Field(None, max_length=128)  # required for email accounts
    confirm: str = Field(..., max_length=16)               # must be "DELETE"

class ReportIn(BaseModel):
    reason: str = Field(..., min_length=1, max_length=64)
    details: Optional[str] = Field(None, max_length=1000)

class ChatIn(BaseModel):
    session_id: Optional[str] = Field(None, max_length=128)
    message: str = Field(..., min_length=1, max_length=MAX_TEXT)
    image_base64: Optional[str] = Field(None, max_length=MAX_B64_IMAGE)

# ==================== Images ====================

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

S3_BUCKET = os.environ.get('S3_BUCKET', '')
S3_ENDPOINT_URL = os.environ.get('S3_ENDPOINT_URL') or None   # R2: https://<account>.r2.cloudflarestorage.com
S3_REGION = os.environ.get('S3_REGION', 'auto')
S3_PUBLIC_BASE_URL = os.environ.get('S3_PUBLIC_BASE_URL', '').rstrip('/')  # e.g. https://images.yourdomain.com
_s3 = None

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
        _s3 = boto3.client('s3', endpoint_url=S3_ENDPOINT_URL, region_name=S3_REGION,
                           aws_access_key_id=os.environ.get('S3_ACCESS_KEY_ID'),
                           aws_secret_access_key=os.environ.get('S3_SECRET_ACCESS_KEY'))
    return _s3

async def store_image(b64: str, prefix: str) -> str:
    """Validate and store an uploaded image; return the URL to save on the record."""
    if is_url(b64):
        if S3_PUBLIC_BASE_URL and b64.startswith(S3_PUBLIC_BASE_URL + '/'):
            return b64  # already one of ours (client echoed it back)
        raise HTTPException(400, 'Invalid image')
    raw, mime, ext = decode_image(b64)
    if not (S3_BUCKET and S3_PUBLIC_BASE_URL):
        return f"data:{mime};base64,{base64.b64encode(raw).decode()}"
    key = f"{prefix}/{uuid.uuid4().hex}.{ext}"
    await run_in_threadpool(lambda: _s3_client().put_object(
        Bucket=S3_BUCKET, Key=key, Body=raw, ContentType=mime, CacheControl='public, max-age=31536000, immutable'))
    return f"{S3_PUBLIC_BASE_URL}/{key}"

async def delete_image(url: Optional[str]):
    """Best-effort removal of an image we stored earlier."""
    if not (url and S3_BUCKET and S3_PUBLIC_BASE_URL and url.startswith(S3_PUBLIC_BASE_URL + '/')):
        return
    key = url[len(S3_PUBLIC_BASE_URL) + 1:]
    try:
        await run_in_threadpool(lambda: _s3_client().delete_object(Bucket=S3_BUCKET, Key=key))
    except Exception:
        logging.warning('could not delete image %s', key)

# ==================== Currency ====================

# ISO code → symbol
CURRENCY_SYMBOLS = {
    "USD": "$", "INR": "₹", "EUR": "€", "GBP": "£", "JPY": "¥",
    "CNY": "¥", "AUD": "A$", "CAD": "C$", "SGD": "S$", "AED": "AED ",
    "BRL": "R$", "ZAR": "R", "MXN": "MX$", "NGN": "₦", "KES": "KSh",
    "PKR": "₨", "BDT": "৳", "LKR": "Rs", "NPR": "₨", "IDR": "Rp",
    "MYR": "RM", "THB": "฿", "PHP": "₱", "VND": "₫", "CHF": "CHF ",
    "SEK": "kr", "NOK": "kr", "DKK": "kr", "PLN": "zł", "TRY": "₺",
    "RUB": "₽", "SAR": "SAR ", "EGP": "E£", "GHS": "GH₵",
}

# location keyword → currency
LOCATION_TO_CURRENCY = [
    (["india", "delhi", "mumbai", "bangalore", "bengaluru", "kolkata", "chennai", "hyderabad",
      "pune", "ahmedabad", "punjab", "haryana", "kerala", "karnataka", "maharashtra", "gujarat",
      "rajasthan", "uttar pradesh", "up", "bihar", "west bengal", "tamil nadu", "andhra"], "INR"),
    (["usa", "united states", "america", "us ", "u.s.", "new york", "california", "texas",
      "florida", "washington", "chicago", "boston", "seattle", "los angeles"], "USD"),
    (["uk", "united kingdom", "england", "britain", "london", "manchester", "scotland", "wales"], "GBP"),
    (["euro", "germany", "france", "spain", "italy", "netherlands", "belgium", "portugal",
      "ireland", "austria", "greece", "finland", "berlin", "paris", "madrid", "rome"], "EUR"),
    (["japan", "tokyo", "osaka"], "JPY"),
    (["china", "shanghai", "beijing", "shenzhen", "guangzhou"], "CNY"),
    (["australia", "sydney", "melbourne", "brisbane"], "AUD"),
    (["canada", "toronto", "vancouver", "montreal", "ottawa"], "CAD"),
    (["singapore"], "SGD"),
    (["uae", "dubai", "abu dhabi", "emirates"], "AED"),
    (["brazil", "sao paulo", "rio"], "BRL"),
    (["south africa", "johannesburg", "cape town"], "ZAR"),
    (["mexico", "mexico city"], "MXN"),
    (["nigeria", "lagos", "abuja"], "NGN"),
    (["kenya", "nairobi"], "KES"),
    (["pakistan", "karachi", "lahore", "islamabad"], "PKR"),
    (["bangladesh", "dhaka"], "BDT"),
    (["sri lanka", "colombo"], "LKR"),
    (["nepal", "kathmandu"], "NPR"),
    (["indonesia", "jakarta"], "IDR"),
    (["malaysia", "kuala lumpur"], "MYR"),
    (["thailand", "bangkok"], "THB"),
    (["philippines", "manila"], "PHP"),
    (["vietnam", "hanoi", "ho chi minh"], "VND"),
    (["switzerland", "zurich", "geneva"], "CHF"),
    (["sweden", "stockholm"], "SEK"),
    (["norway", "oslo"], "NOK"),
    (["denmark", "copenhagen"], "DKK"),
    (["poland", "warsaw"], "PLN"),
    (["turkey", "istanbul", "ankara"], "TRY"),
    (["russia", "moscow"], "RUB"),
    (["saudi", "riyadh", "jeddah"], "SAR"),
    (["egypt", "cairo"], "EGP"),
    (["ghana", "accra"], "GHS"),
]

_CURRENCY_PATTERNS = [
    (re.compile(r"(?<![a-z])" + re.escape(kw.strip()) + r"(?![a-z])"), code)
    for keywords, code in LOCATION_TO_CURRENCY
    for kw in keywords
]

def detect_currency(location: Optional[str]) -> Optional[str]:
    """Match whole words only, and prefer the right-most match, since locations
    are usually written "City, Region, Country" (e.g. "New South Wales, Australia")."""
    if not location:
        return None
    low = location.lower()
    best = None  # (end_pos, length, code)
    for pat, code in _CURRENCY_PATTERNS:
        for m in pat.finditer(low):
            cand = (m.end(), m.end() - m.start(), code)
            if best is None or cand[:2] > best[:2]:
                best = cand
    return best[2] if best else None

# Approximate FX rates: base = USD. Rate = how many <CUR> per 1 USD.
FX_RATES_PER_USD = {
    "USD": 1.0, "INR": 83.0, "EUR": 0.92, "GBP": 0.78, "JPY": 150.0,
    "CNY": 7.2, "AUD": 1.53, "CAD": 1.35, "SGD": 1.34, "AED": 3.67,
    "BRL": 5.0, "ZAR": 18.5, "MXN": 17.0, "NGN": 1500.0, "KES": 130.0,
    "PKR": 280.0, "BDT": 110.0, "LKR": 300.0, "NPR": 133.0, "IDR": 15700.0,
    "MYR": 4.7, "THB": 35.0, "PHP": 56.0, "VND": 24500.0, "CHF": 0.88,
    "SEK": 10.5, "NOK": 10.7, "DKK": 6.85, "PLN": 4.0, "TRY": 32.0,
    "RUB": 90.0, "SAR": 3.75, "EGP": 48.0, "GHS": 12.0,
}

def convert_amount(amount: float, from_cur: Optional[str], to_cur: Optional[str]) -> float:
    if not amount:
        return 0.0
    f = (from_cur or "USD").upper()
    t = (to_cur or "USD").upper()
    if f == t:
        return round(amount, 2)
    fr = FX_RATES_PER_USD.get(f)
    tr = FX_RATES_PER_USD.get(t)
    if fr is None or tr is None:
        return round(amount, 2)
    usd = amount / fr
    return round(usd * tr, 2)

# Default units mapping. kg is nearly universal for agriculture.
UNIT_BY_CURRENCY = {
    "USD": "lb",   # US commonly uses pounds for produce retail
}
def detect_unit(location: Optional[str], currency: Optional[str]) -> str:
    # Prefer explicit US lb if in US; otherwise metric kg
    if currency and currency in UNIT_BY_CURRENCY:
        return UNIT_BY_CURRENCY[currency]
    return "kg"

@api_router.get('/currencies')
async def list_currencies():
    return [{"code": c, "symbol": s} for c, s in CURRENCY_SYMBOLS.items()]

# ---- Live exchange rates (FR-23) ----
# Daily rates from a free public feed, shared across workers through Mongo. The built-in
# table above is the fallback when the feed is unreachable.
FX_API_URL = os.environ.get('FX_API_URL', 'https://open.er-api.com/v6/latest/USD')
FX_MAX_AGE = timedelta(hours=12)
FX_STATE: dict = {"as_of": None, "source": "built-in", "checked_at": None, "task": None}

def _apply_rates(rates: dict, as_of, source: str) -> int:
    n = 0
    for code in list(FX_RATES_PER_USD):
        v = rates.get(code)
        if isinstance(v, (int, float)) and v > 0:
            FX_RATES_PER_USD[code] = float(v)
            n += 1
    FX_STATE.update(as_of=as_of, source=source)
    return n

async def _refresh_fx():
    try:
        cached = await db.fx_rates.find_one({"_id": "USD"})
        fetched_at = cached.get('fetched_at') if cached else None
        if fetched_at is not None and fetched_at.tzinfo is None:
            fetched_at = fetched_at.replace(tzinfo=timezone.utc)
        if cached and fetched_at and now_utc() - fetched_at < FX_MAX_AGE:
            _apply_rates(cached['rates'], cached.get('as_of'), cached.get('source', 'cache'))
            return
        async with httpx.AsyncClient(timeout=8) as hc:
            r = await hc.get(FX_API_URL)
        data = r.json()
        rates = data.get('rates') or {}
        if r.status_code != 200 or data.get('result', 'success') != 'success' or not rates:
            raise RuntimeError(f'fx feed returned {r.status_code}')
        as_of = data.get('time_last_update_utc') or now_utc().isoformat()
        if _apply_rates(rates, as_of, FX_API_URL.split('/')[2]):
            await db.fx_rates.replace_one({"_id": "USD"}, {"_id": "USD", "rates": rates, "as_of": as_of,
                                                           "source": FX_STATE['source'], "fetched_at": now_utc()}, upsert=True)
    except Exception:
        logging.warning('could not refresh exchange rates; using %s rates', FX_STATE['source'])

async def refresh_fx_rates_if_stale():
    """Start a background refresh at most every 30 minutes per worker; never blocks the request."""
    checked = FX_STATE.get('checked_at')
    if checked and now_utc() - checked < timedelta(minutes=30):
        return
    FX_STATE['checked_at'] = now_utc()
    if FX_ENABLED:
        FX_STATE['task'] = asyncio.create_task(_refresh_fx())

@api_router.get('/fx/rates')
async def fx_rates():
    await refresh_fx_rates_if_stale()
    return {"base": "USD", "rates": FX_RATES_PER_USD, "as_of": FX_STATE['as_of'], "source": FX_STATE['source'],
            "note": "Reference rates for converting totals; not for trading."}

# ==================== Startup ====================

@app.on_event("startup")
async def startup():
    await db.users.create_index("email", unique=True)
    await db.users.create_index("user_id", unique=True)
    await db.user_sessions.create_index("session_token", unique=True)
    await db.user_sessions.create_index("expires_at", expireAfterSeconds=0)
    await db.farms.create_index([("owner_id", 1), ("farm_id", 1)])
    await db.produce.create_index("farm_id")
    await db.sales.create_index([("farm_id", 1), ("sold_at", -1)])
    await db.investments.create_index([("farm_id", 1), ("invested_at", -1)])
    await db.rate_quotas.create_index("key", unique=True)
    await db.rate_quotas.create_index("created_at", expireAfterSeconds=48 * 3600)
    await db.rate_limits.create_index("key", unique=True)
    await db.rate_limits.create_index("expires_at", expireAfterSeconds=0)
    await db.password_resets.create_index("email", unique=True)
    await db.password_resets.create_index("expires_at", expireAfterSeconds=0)
    await db.reports.create_index([("post_id", 1), ("reporter_id", 1)], unique=True)
    await db.reports.create_index([("status", 1), ("created_at", -1)])
    # Owner-scoped list queries (previously full collection scans)
    await db.produce.create_index([("owner_id", 1), ("created_at", -1)])
    await db.sellers.create_index([("owner_id", 1), ("created_at", -1)])
    await db.sales.create_index([("owner_id", 1), ("sold_at", -1)])
    await db.investments.create_index([("owner_id", 1), ("invested_at", -1)])
    await db.chat_messages.create_index([("user_id", 1), ("session_id", 1), ("created_at", 1)])
    await db.posts.create_index([("created_at", -1)])
    # Migration: ensure every existing user has token_version
    await db.users.update_many(
        {"token_version": {"$exists": False}},
        {"$set": {"token_version": 1}},
    )

# ==================== Auth ====================

@api_router.post('/auth/register', response_model=AuthOut)
async def register(request: Request, body: RegisterIn):
    ip = client_ip(request)
    # Mobile carriers put many users behind one IP (CGNAT), so the per-IP cap is generous.
    await rate_limit(f"register:{ip}", max_calls=20, window_seconds=3600)
    existing = await db.users.find_one({"email": body.email.lower()})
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
    await db.users.insert_one(doc)
    token = make_jwt(user_id, 1)
    user = {k: v for k, v in doc.items() if k not in ('password_hash', '_id')}
    return {"token": token, "user": user}

@api_router.post('/auth/login', response_model=AuthOut)
async def login(request: Request, body: LoginIn):
    ip = client_ip(request)
    email_key = body.email.lower()
    await rate_limit(f"login:{ip}", max_calls=30, window_seconds=900)           # 30 attempts / 15 min per IP
    await rate_limit(f"login-email:{email_key}", max_calls=8, window_seconds=900)  # 8 per email / 15 min
    user = await db.users.find_one({"email": email_key}, {"_id": 0})
    if not user or not user.get('password_hash') or not verify_password(body.password, user['password_hash']):
        raise HTTPException(401, 'Invalid email or password')
    tv = int(user.get('token_version', 1))
    token = make_jwt(user['user_id'], tv)
    user_out = {k: v for k, v in user.items() if k != 'password_hash'}
    return {"token": token, "user": user_out}

async def upsert_google_user(email: str, name: str, picture: Optional[str]) -> dict:
    """Find or create the user for a verified Google email. Keeps a custom avatar."""
    existing = await db.users.find_one({"email": email}, {"_id": 0})
    if existing:
        if existing.get('deleted_at'):
            raise HTTPException(401, 'This account was deleted')
        updates = {}
        if not existing.get('picture') and picture:
            updates['picture'] = picture
        if not existing.get('name'):
            updates['name'] = name
        if updates:
            await db.users.update_one({"user_id": existing['user_id']}, {"$set": updates})
        return await db.users.find_one({"user_id": existing['user_id']}, {"_id": 0, "password_hash": 0})
    doc = {
        "user_id": uid('u'), "email": email, "name": name, "picture": picture,
        "provider": "google", "password_hash": None, "primary_currency": "USD", "token_version": 1,
        "subscription": {"active": False, "plan": None, "renews_at": None}, "created_at": now_utc(),
    }
    await db.users.insert_one(doc)
    doc.pop('_id', None)
    doc.pop('password_hash', None)
    return doc

def verify_google_id_token(token: str) -> dict:
    """Verify a Google ID token's signature, expiry and audience (sync; run in a thread)."""
    from google.oauth2 import id_token as g_id_token
    from google.auth.transport import requests as g_requests
    info = g_id_token.verify_oauth2_token(token, g_requests.Request())
    if info.get('aud') not in GOOGLE_CLIENT_IDS:
        raise ValueError('wrong audience')
    return info

@api_router.post('/auth/google', response_model=AuthOut)
async def google_login(request: Request, body: GoogleIdTokenIn):
    """Sign in with a Google ID token obtained on the device (expo-auth-session)."""
    await rate_limit(f"google:{client_ip(request)}", max_calls=30, window_seconds=900)
    if not GOOGLE_CLIENT_IDS:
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

@api_router.post('/auth/google/session', response_model=AuthOut)
async def google_session(body: GoogleSessionIn):
    """Legacy Emergent-managed Google sign-in. Off unless EMERGENT_AUTH_ENABLED=true."""
    if not EMERGENT_AUTH_ENABLED:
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
    existing = await db.users.find_one({"email": email}, {"_id": 0})
    if existing:
        user_id = existing['user_id']
        await db.users.update_one({"user_id": user_id}, {"$set": {"name": name, "picture": picture}})
    else:
        user_id = uid('u')
        await db.users.insert_one({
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
    await db.user_sessions.insert_one({
        "session_token": session_token,
        "user_id": user_id,
        "expires_at": now_utc() + timedelta(days=7),
        "created_at": now_utc(),
    })
    user = await db.users.find_one({"user_id": user_id}, {"_id": 0, "password_hash": 0})
    return {"token": session_token, "user": user}

@api_router.get('/me')
async def get_me(authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    return user

@api_router.post('/auth/logout')
async def logout(authorization: Optional[str] = Header(None)):
    if not authorization or not authorization.lower().startswith('bearer '):
        return {"ok": True}
    token = authorization.split(' ', 1)[1].strip()
    # Try to identify user via JWT; if valid, bump token_version to revoke all JWTs
    try:
        payload = pyjwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGO])
        await db.users.update_one({"user_id": payload.get("sub")}, {"$inc": {"token_version": 1}})
    except Exception:
        pass
    # Also drop the Emergent OAuth session if this was a session_token
    await db.user_sessions.delete_one({"session_token": token})
    return {"ok": True}

# ==================== Password reset & account ====================

RESET_CODE_TTL_MIN = 30
RESET_MAX_ATTEMPTS = 5

def _code_hash(email: str, code: str) -> str:
    import hmac, hashlib
    return hmac.new(JWT_SECRET.encode(), f"{email}:{code}".encode(), hashlib.sha256).hexdigest()

async def send_email(to: str, subject: str, text: str):
    """Send a plain-text email through Resend. Without a key (dev), log it instead."""
    if not RESEND_API_KEY:
        if IS_PROD:
            logging.error('RESEND_API_KEY is not set; could not email %s', to)
        else:
            logging.info('EMAIL (dev, not sent) to=%s subject=%s\n%s', to, subject, text)
        return
    async with httpx.AsyncClient(timeout=15) as hc:
        r = await hc.post('https://api.resend.com/emails',
                          headers={'Authorization': f'Bearer {RESEND_API_KEY}'},
                          json={'from': EMAIL_FROM, 'to': [to], 'subject': subject, 'text': text})
    if r.status_code >= 300:
        logging.error('email send failed: %s %s', r.status_code, r.text[:200])

@api_router.post('/auth/password/forgot')
async def forgot_password(request: Request, body: ForgotPasswordIn):
    """Email a 6-digit reset code. Always answers the same way, so it can't reveal who has an account."""
    email = body.email.lower()
    await rate_limit(f"forgot-ip:{client_ip(request)}", max_calls=20, window_seconds=3600)
    await rate_limit(f"forgot:{email}", max_calls=3, window_seconds=3600)
    user = await db.users.find_one({"email": email}, {"_id": 0, "user_id": 1, "name": 1})
    if user:
        import secrets
        code = f"{secrets.randbelow(1_000_000):06d}"
        await db.password_resets.replace_one(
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

@api_router.post('/auth/password/reset', response_model=AuthOut)
async def reset_password(request: Request, body: ResetPasswordIn):
    email = body.email.lower()
    await rate_limit(f"reset-ip:{client_ip(request)}", max_calls=30, window_seconds=900)
    rec = await db.password_resets.find_one({"email": email})
    exp = rec.get('expires_at') if rec else None
    if exp is not None and exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    if not rec or exp < now_utc() or rec.get('attempts', 0) >= RESET_MAX_ATTEMPTS:
        raise HTTPException(400, 'This code is invalid or expired. Request a new one.')
    import hmac
    if not hmac.compare_digest(rec['code_hash'], _code_hash(email, body.code)):
        await db.password_resets.update_one({"email": email}, {"$inc": {"attempts": 1}})
        raise HTTPException(400, 'This code is invalid or expired. Request a new one.')
    await db.password_resets.delete_one({"email": email})
    # New password, and sign out every existing session.
    user = await db.users.find_one_and_update(
        {"email": email},
        {"$set": {"password_hash": hash_password(body.new_password)}, "$inc": {"token_version": 1}},
        return_document=True, projection={"_id": 0},
    )
    if not user:
        raise HTTPException(400, 'This code is invalid or expired. Request a new one.')
    await db.user_sessions.delete_many({"user_id": user['user_id']})
    user.pop('password_hash', None)
    return {"token": make_jwt(user['user_id'], int(user.get('token_version', 1))), "user": user}

@api_router.post('/auth/password/change', response_model=AuthOut)
async def change_password(body: ChangePasswordIn, authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    await rate_limit(f"pwchange:{user['user_id']}", max_calls=8, window_seconds=900)
    full = await db.users.find_one({"user_id": user['user_id']}, {"_id": 0, "password_hash": 1})
    if not full.get('password_hash') or not verify_password(body.current_password, full['password_hash']):
        raise HTTPException(400, 'Current password is incorrect')
    fresh = await db.users.find_one_and_update(
        {"user_id": user['user_id']},
        {"$set": {"password_hash": hash_password(body.new_password)}, "$inc": {"token_version": 1}},
        return_document=True, projection={"_id": 0, "password_hash": 0},
    )
    return {"token": make_jwt(fresh['user_id'], int(fresh.get('token_version', 1))), "user": fresh}

@api_router.delete('/users/me')
async def delete_account(body: DeleteAccountIn, authorization: Optional[str] = Header(None)):
    """Permanently delete the account and everything it owns (App Store / Play requirement)."""
    user = await get_current_user(authorization)
    if body.confirm != 'DELETE':
        raise HTTPException(400, 'Type DELETE to confirm')
    full = await db.users.find_one({"user_id": user['user_id']}, {"_id": 0})
    if full.get('password_hash'):
        await rate_limit(f"delete:{user['user_id']}", max_calls=5, window_seconds=900)
        if not body.password or not verify_password(body.password, full['password_hash']):
            raise HTTPException(400, 'Password is incorrect')
    owner = user['user_id']
    images = [full.get('picture'), full.get('background_image')]
    images += [f.get('logo') for f in await db.farms.find({"owner_id": owner}, {"_id": 0, "logo": 1}).to_list(1000)]
    images += [p.get('image_url') for p in await db.posts.find({"user_id": owner}, {"_id": 0, "image_url": 1}).to_list(10000)]
    my_posts = [p['post_id'] for p in await db.posts.find({"user_id": owner}, {"_id": 0, "post_id": 1}).to_list(10000)]
    for coll in ('farms', 'produce', 'sellers', 'sales', 'investments'):
        await db[coll].delete_many({"owner_id": owner})
    await db.chat_messages.delete_many({"user_id": owner})
    await db.posts.delete_many({"user_id": owner})
    await db.reports.delete_many({"$or": [{"reporter_id": owner}, {"post_id": {"$in": my_posts}}]})
    await db.posts.update_many({"liked_by": owner}, {"$pull": {"liked_by": owner}, "$inc": {"likes": -1}})
    await db.users.update_many({"blocked_users": owner}, {"$pull": {"blocked_users": owner}})
    await db.user_sessions.delete_many({"user_id": owner})
    await db.password_resets.delete_many({"email": full.get('email')})
    await db.rate_quotas.delete_many({"key": {"$regex": f"^{re.escape(owner)}:"}})
    await db.users.delete_one({"user_id": owner})
    for url in images:
        await delete_image(url)
    return {"ok": True}

@api_router.patch('/users/me/settings')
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
    await db.users.update_one({"user_id": user['user_id']}, {"$set": updates})
    for old in old_images:
        if old not in updates.values():
            await delete_image(old)
    fresh = await db.users.find_one({"user_id": user['user_id']}, {"_id": 0, "password_hash": 0})
    return fresh

# ==================== Farms ====================

@api_router.post('/farms')
async def create_farm(body: FarmIn, authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    farm_id = uid('f')
    currency = body.currency or detect_currency(body.location) or user.get('primary_currency', 'USD')
    default_unit = body.default_unit or detect_unit(body.location, currency)
    doc = {
        "farm_id": farm_id,
        "owner_id": user['user_id'],
        "name": body.name,
        "location": body.location,
        "size_acres": body.size_acres,
        "description": body.description,
        "currency": currency,
        "default_unit": default_unit,
        "created_at": now_utc(),
    }
    await db.farms.insert_one(doc)
    doc.pop('_id', None)
    return doc

@api_router.patch('/farms/{farm_id}')
async def update_farm(farm_id: str, body: FarmUpdateIn, authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    updates: dict = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None}
    if 'currency' in updates and updates['currency'] not in CURRENCY_SYMBOLS:
        raise HTTPException(400, 'Unsupported currency')
    if not updates:
        raise HTTPException(400, 'No changes provided')
    old_logo = None
    if 'logo' in updates:
        existing = await db.farms.find_one({"farm_id": farm_id, "owner_id": user['user_id']}, {"_id": 0, "logo": 1})
        if not existing:
            raise HTTPException(404, 'Farm not found')
        old_logo = existing.get('logo')
        updates['logo'] = await store_image(updates['logo'], f"logos/{user['user_id']}")
    r = await db.farms.update_one(
        {"farm_id": farm_id, "owner_id": user['user_id']},
        {"$set": updates},
    )
    if r.matched_count == 0:
        raise HTTPException(404, 'Farm not found')
    if old_logo and old_logo != updates.get('logo'):
        await delete_image(old_logo)
    return await db.farms.find_one({"farm_id": farm_id}, {"_id": 0})

@api_router.get('/farms')
async def list_farms(authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    farms = await db.farms.find({"owner_id": user['user_id']}, {"_id": 0}).sort("created_at", -1).to_list(200)
    return farms

@api_router.delete('/farms/{farm_id}')
async def delete_farm(farm_id: str, authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    farm = await db.farms.find_one({"farm_id": farm_id, "owner_id": user['user_id']}, {"_id": 0, "logo": 1})
    r = await db.farms.delete_one({"farm_id": farm_id, "owner_id": user['user_id']})
    if r.deleted_count == 0:
        raise HTTPException(404, 'Farm not found')
    await delete_image((farm or {}).get('logo'))
    await db.produce.delete_many({"farm_id": farm_id})
    await db.sales.delete_many({"farm_id": farm_id})
    await db.investments.delete_many({"farm_id": farm_id})
    return {"ok": True}

# ==================== Produce ====================

@api_router.post('/produce')
async def create_produce(body: ProduceIn, authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    farm = await db.farms.find_one({"farm_id": body.farm_id, "owner_id": user['user_id']}, {"_id": 0})
    if not farm:
        raise HTTPException(404, 'Farm not found')
    unit = body.unit or farm.get('default_unit', 'kg')
    doc = {
        "produce_id": uid('p'),
        "farm_id": body.farm_id,
        "owner_id": user['user_id'],
        "name": body.name,
        "category": body.category,
        "quantity": body.quantity,
        "unit": unit,
        "low_stock_threshold": float(body.low_stock_threshold or 0),
        "notes": body.notes,
        "created_at": now_utc(),
    }
    await db.produce.insert_one(doc)
    doc.pop('_id', None)
    return doc

@api_router.get('/produce')
async def list_produce(farm_id: Optional[str] = None, authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    q = {"owner_id": user['user_id']}
    if farm_id:
        q['farm_id'] = farm_id
    items = await db.produce.find(q, {"_id": 0}).sort("created_at", -1).to_list(500)
    return items

@api_router.patch('/produce/{produce_id}')
async def update_produce(produce_id: str, body: ProduceUpdateIn, authorization: Optional[str] = Header(None)):
    """Edit produce details or correct the stock count (FR-08)."""
    user = await get_current_user(authorization)
    updates = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None}
    if not updates:
        raise HTTPException(400, 'No changes provided')
    r = await db.produce.update_one({"produce_id": produce_id, "owner_id": user['user_id']}, {"$set": updates})
    if r.matched_count == 0:
        raise HTTPException(404, 'Not found')
    return await db.produce.find_one({"produce_id": produce_id}, {"_id": 0})

@api_router.post('/produce/{produce_id}/restock')
async def restock_produce(produce_id: str, body: RestockIn, authorization: Optional[str] = Header(None)):
    """Add a new harvest/purchase to stock atomically (FR-08)."""
    user = await get_current_user(authorization)
    doc = await db.produce.find_one_and_update(
        {"produce_id": produce_id, "owner_id": user['user_id']},
        {"$inc": {"quantity": body.quantity}, "$set": {"last_restocked_at": now_utc()}},
        return_document=True, projection={"_id": 0},
    )
    if not doc:
        raise HTTPException(404, 'Not found')
    return doc

@api_router.delete('/produce/{produce_id}')
async def delete_produce(produce_id: str, authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    r = await db.produce.delete_one({"produce_id": produce_id, "owner_id": user['user_id']})
    if r.deleted_count == 0:
        raise HTTPException(404, 'Not found')
    return {"ok": True}

# ==================== Sellers ====================

@api_router.post('/sellers')
async def create_seller(body: SellerIn, authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    if body.currency and body.currency not in CURRENCY_SYMBOLS:
        raise HTTPException(400, 'Unsupported currency')
    currency = (body.currency or detect_currency(body.location))
    doc = {
        "seller_id": uid('s'),
        "owner_id": user['user_id'],
        "name": body.name,
        "contact": body.contact,
        "location": body.location,
        "currency": currency,
        "currency_detected": detect_currency(body.location),
        "created_at": now_utc(),
    }
    await db.sellers.insert_one(doc)
    doc.pop('_id', None)
    return doc

@api_router.patch('/sellers/{seller_id}/currency')
async def set_seller_currency(seller_id: str, body: SellerCurrencyIn, authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    if body.currency not in CURRENCY_SYMBOLS:
        raise HTTPException(400, 'Unsupported currency')
    r = await db.sellers.update_one(
        {"seller_id": seller_id, "owner_id": user['user_id']},
        {"$set": {"currency": body.currency}},
    )
    if r.matched_count == 0:
        raise HTTPException(404, 'Seller not found')
    seller = await db.sellers.find_one({"seller_id": seller_id}, {"_id": 0})
    return seller

@api_router.get('/sellers')
async def list_sellers(authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    items = await db.sellers.find({"owner_id": user['user_id']}, {"_id": 0}).sort("created_at", -1).to_list(200)
    return items

# ==================== Sales ====================

@api_router.post('/sales')
async def create_sale(body: SaleIn, authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    if body.quantity <= 0:
        raise HTTPException(400, 'Quantity must be positive')
    if body.rate <= 0:
        raise HTTPException(400, 'Rate must be positive')
    # Fetch produce for stock check + ownership
    prod = await db.produce.find_one(
        {"produce_id": body.produce_id, "owner_id": user['user_id'], "farm_id": body.farm_id},
        {"_id": 0},
    )
    if not prod:
        raise HTTPException(404, 'Produce not found for this farm')
    available = float(prod.get('quantity', 0) or 0)
    if body.quantity > available:
        raise HTTPException(400, f"Not enough stock. Available: {available:g} {prod.get('unit','')}, requested: {body.quantity:g}")
    seller = await db.sellers.find_one(
        {"seller_id": body.seller_id, "owner_id": user['user_id']},
        {"_id": 0},
    )
    if not seller:
        raise HTTPException(404, 'Seller not found')
    if not seller.get('currency'):
        raise HTTPException(400, 'Seller currency not set. Set seller currency first.')
    currency = seller['currency']

    # Atomically decrement stock (guard against race)
    r = await db.produce.update_one(
        {"produce_id": body.produce_id, "quantity": {"$gte": body.quantity}},
        {"$inc": {"quantity": -body.quantity}},
    )
    if r.modified_count == 0:
        raise HTTPException(409, 'Stock changed. Please retry.')

    doc = {
        "sale_id": uid('sl'),
        "owner_id": user['user_id'],
        "farm_id": body.farm_id,
        "produce_id": body.produce_id,
        "produce_name": prod.get('name'),
        "produce_unit": prod.get('unit'),
        "produce_category": prod.get('category'),   # kept even if the produce is deleted later (BUG-11)
        "seller_id": body.seller_id,
        "seller_name": seller.get('name'),
        "quantity": body.quantity,
        "rate": body.rate,
        "total": round(body.quantity * body.rate, 2),
        "currency": currency,
        "notes": body.notes,
        "voided": False,
        "sold_at": now_utc(),
    }
    try:
        await db.sales.insert_one(doc)
    except Exception:
        # Don't lose stock if the sale could not be saved.
        await db.produce.update_one({"produce_id": body.produce_id}, {"$inc": {"quantity": body.quantity}})
        raise
    doc.pop('_id', None)
    return doc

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

@api_router.get('/sales')
async def list_sales(farm_id: Optional[str] = None, include_voided: bool = True, limit: int = 500,
                     before: Optional[str] = None, authorization: Optional[str] = Header(None)):
    """Newest first. Page with `limit` and `before` (sold_at of the last item)."""
    user = await get_current_user(authorization)
    q: dict = {"owner_id": user['user_id']}
    if farm_id:
        q['farm_id'] = farm_id
    if not include_voided:
        q['voided'] = {"$ne": True}
    limit = max(1, min(limit, 1000))
    items = await db.sales.find(page_query(q, 'sold_at', before), {"_id": 0}).sort("sold_at", -1).limit(limit).to_list(limit)
    return items

@api_router.patch('/sales/{sale_id}')
async def update_sale(sale_id: str, body: SaleUpdateIn, authorization: Optional[str] = Header(None)):
    """Correct a sale's quantity, rate or notes; stock is adjusted by the difference (FR-11)."""
    user = await get_current_user(authorization)
    sale = await db.sales.find_one({"sale_id": sale_id, "owner_id": user['user_id']}, {"_id": 0})
    if not sale:
        raise HTTPException(404, 'Sale not found')
    if sale.get('voided'):
        raise HTTPException(400, 'This sale was voided')
    updates = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None}
    if not updates:
        raise HTTPException(400, 'No changes provided')
    delta = float(updates.get('quantity', sale['quantity'])) - float(sale['quantity'])
    if delta:
        prod_q = {"produce_id": sale['produce_id'], "owner_id": user['user_id']}
        if delta > 0:
            prod_q["quantity"] = {"$gte": delta}
        r = await db.produce.update_one(prod_q, {"$inc": {"quantity": -delta}})
        if r.matched_count == 0:
            exists = await db.produce.find_one({"produce_id": sale['produce_id']}, {"_id": 0, "quantity": 1})
            if exists and delta > 0:
                raise HTTPException(400, f"Not enough stock. Available: {float(exists.get('quantity', 0)):g}")
            # produce was deleted: allow editing the record without touching stock
    qty = float(updates.get('quantity', sale['quantity']))
    rate = float(updates.get('rate', sale['rate']))
    updates['total'] = round(qty * rate, 2)
    updates['edited_at'] = now_utc()
    await db.sales.update_one({"sale_id": sale_id}, {"$set": updates})
    return await db.sales.find_one({"sale_id": sale_id}, {"_id": 0})

@api_router.post('/sales/{sale_id}/void')
async def void_sale(sale_id: str, body: Optional[VoidIn] = None, authorization: Optional[str] = Header(None)):
    """Cancel a sale and put its quantity back in stock (FR-11). The record is kept, marked voided."""
    user = await get_current_user(authorization)
    sale = await db.sales.find_one_and_update(
        {"sale_id": sale_id, "owner_id": user['user_id'], "voided": {"$ne": True}},
        {"$set": {"voided": True, "voided_at": now_utc(), "void_reason": (body.reason if body else None)}},
        projection={"_id": 0},
    )
    if not sale:
        if await db.sales.find_one({"sale_id": sale_id, "owner_id": user['user_id']}, {"_id": 1}):
            raise HTTPException(400, 'This sale was already voided')
        raise HTTPException(404, 'Sale not found')
    r = await db.produce.update_one({"produce_id": sale['produce_id'], "owner_id": user['user_id']},
                                    {"$inc": {"quantity": sale['quantity']}})
    return {"ok": True, "stock_restored": r.matched_count > 0}

# ==================== Investments ====================

@api_router.post('/investments')
async def create_investment(body: InvestmentIn, authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    farm = await db.farms.find_one({"farm_id": body.farm_id, "owner_id": user['user_id']}, {"_id": 0})
    if not farm:
        raise HTTPException(404, 'Farm not found')
    currency = body.currency or farm.get('currency') or user.get('primary_currency', 'USD')
    if currency not in CURRENCY_SYMBOLS:
        raise HTTPException(400, 'Unsupported currency')
    doc = {
        "investment_id": uid('i'),
        "owner_id": user['user_id'],
        "farm_id": body.farm_id,
        "category": body.category,
        "amount": body.amount,
        "currency": currency,
        "description": body.description,
        "invested_at": now_utc(),
    }
    await db.investments.insert_one(doc)
    doc.pop('_id', None)
    return doc

@api_router.get('/investments')
async def list_investments(farm_id: Optional[str] = None, limit: int = 500, before: Optional[str] = None,
                           authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    q: dict = {"owner_id": user['user_id']}
    if farm_id:
        q['farm_id'] = farm_id
    limit = max(1, min(limit, 1000))
    items = await db.investments.find(page_query(q, 'invested_at', before), {"_id": 0}).sort("invested_at", -1).limit(limit).to_list(limit)
    return items

@api_router.delete('/investments/{investment_id}')
async def delete_investment(investment_id: str, authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    r = await db.investments.delete_one({"investment_id": investment_id, "owner_id": user['user_id']})
    if r.deleted_count == 0:
        raise HTTPException(404, 'Not found')
    return {"ok": True}

# ==================== Dashboard ====================

def _by_unit(items, qty_key='quantity', unit_key='unit') -> dict:
    out: dict = {}
    for it in items:
        u = it.get(unit_key) or 'units'
        out[u] = round(out.get(u, 0) + float(it.get(qty_key) or 0), 3)
    return out

@api_router.get('/dashboard')
async def dashboard(period: Literal['daily', 'weekly', 'monthly'] = 'monthly', farm_id: Optional[str] = None,
                    authorization: Optional[str] = Header(None)):
    """Totals for the period in the user's primary currency. Optional farm_id filter (FR-15)."""
    user = await get_current_user(authorization)
    await refresh_fx_rates_if_stale()
    now = now_utc()
    start = now - {'daily': timedelta(days=1), 'weekly': timedelta(days=7)}.get(period, timedelta(days=30))

    owner = user['user_id']
    target = user.get('primary_currency', 'USD')
    base = {"owner_id": owner}
    if farm_id:
        base["farm_id"] = farm_id

    sales = await db.sales.find({**base, "sold_at": {"$gte": start}, "voided": {"$ne": True}}, {"_id": 0}).to_list(5000)
    invests = await db.investments.find({**base, "invested_at": {"$gte": start}}, {"_id": 0}).to_list(5000)
    produce = await db.produce.find(base, {"_id": 0}).to_list(2000)

    total_revenue = sum(convert_amount(s.get('total', 0), s.get('currency', 'USD'), target) for s in sales)
    total_investment = sum(convert_amount(i.get('amount', 0), i.get('currency', 'USD'), target) for i in invests)
    profit = round(total_revenue - total_investment, 2)

    # Quantities only add up within the same unit (BUG-09)
    sold_by_unit = _by_unit(sales, unit_key='produce_unit')
    stock_by_unit = _by_unit(produce)
    revenue_by_unit: dict = {}
    for s in sales:
        u = s.get('produce_unit') or 'units'
        revenue_by_unit[u] = revenue_by_unit.get(u, 0) + convert_amount(s.get('total', 0), s.get('currency', 'USD'), target)
    avg_rate_by_unit = {u: round(revenue_by_unit[u] / q, 2) for u, q in sold_by_unit.items() if q > 0}
    single = len(sold_by_unit) <= 1 and len(stock_by_unit) <= 1  # legacy scalar fields only when meaningful

    by_category: dict = {}
    produce_by_id = {p.get('produce_id'): p for p in produce}
    for s in sales:
        prod = produce_by_id.get(s.get('produce_id'))
        cat = s.get('produce_category') or (prod.get('category') if prod else None) or 'Other'
        conv = convert_amount(s.get('total', 0), s.get('currency', 'USD'), target)
        by_category[cat] = round(by_category.get(cat, 0) + conv, 2)

    invest_by_cat: dict = {}
    for i in invests:
        c = i.get('category', 'Other')
        conv = convert_amount(i.get('amount', 0), i.get('currency', 'USD'), target)
        invest_by_cat[c] = round(invest_by_cat.get(c, 0) + conv, 2)

    revenue_by_currency: dict = {}
    for s in sales:
        cur = s.get('currency') or 'USD'
        revenue_by_currency[cur] = round(revenue_by_currency.get(cur, 0) + s.get('total', 0), 2)

    low_stock = [
        {
            "produce_id": p.get('produce_id'),
            "name": p.get('name'),
            "quantity": p.get('quantity'),
            "unit": p.get('unit'),
            "threshold": p.get('low_stock_threshold', 0),
            "farm_id": p.get('farm_id'),
        }
        for p in produce
        if float(p.get('low_stock_threshold') or 0) > 0
        and float(p.get('quantity') or 0) <= float(p.get('low_stock_threshold') or 0)
    ]

    return {
        "period": period,
        "farm_id": farm_id,
        "primary_currency": target,
        "primary_symbol": CURRENCY_SYMBOLS.get(target, '$'),
        "total_revenue": round(total_revenue, 2),
        "total_investment": round(total_investment, 2),
        "profit": profit,
        "quantity_sold_by_unit": sold_by_unit,
        "quantity_stock_by_unit": stock_by_unit,
        "avg_rate_by_unit": avg_rate_by_unit,
        # Deprecated scalar fields: null when several units are mixed
        "total_quantity_sold": (sum(sold_by_unit.values()) if single else None),
        "total_quantity_stock": (sum(stock_by_unit.values()) if single else None),
        "avg_rate": (next(iter(avg_rate_by_unit.values()), 0) if single else None),
        "sales_by_category": by_category,
        "investment_by_category": invest_by_cat,
        "revenue_by_currency": revenue_by_currency,
        "low_stock_alerts": low_stock,
        "sales_count": len(sales),
        "produce_count": len(produce),
        "fx_as_of": FX_STATE.get('as_of'),
    }

# ==================== Export (FR-24) ====================

def _csv(rows: List[dict], cols: List[str]) -> str:
    import csv
    import io
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols, extrasaction='ignore')
    w.writeheader()
    for r in rows:
        # Neutralise spreadsheet formula injection in user-entered text
        w.writerow({k: ("'" + v if isinstance(v, str) and v[:1] in '=+-@' else v) for k, v in r.items()})
    return buf.getvalue()

@api_router.get('/export/{kind}.csv')
async def export_csv(kind: Literal['sales', 'investments', 'produce'], farm_id: Optional[str] = None,
                     authorization: Optional[str] = Header(None)):
    from fastapi.responses import Response
    user = await get_current_user(authorization)
    await rate_limit(f"export:{user['user_id']}", max_calls=30, window_seconds=3600)
    q: dict = {"owner_id": user['user_id']}
    if farm_id:
        q['farm_id'] = farm_id
    farms = {f['farm_id']: f.get('name') for f in await db.farms.find({"owner_id": user['user_id']}, {"_id": 0, "farm_id": 1, "name": 1}).to_list(1000)}
    if kind == 'sales':
        rows = await db.sales.find(q, {"_id": 0}).sort("sold_at", -1).to_list(100000)
        cols = ['sold_at', 'farm', 'produce_name', 'produce_category', 'quantity', 'produce_unit', 'rate', 'total',
                'currency', 'seller_name', 'notes', 'voided']
    elif kind == 'investments':
        rows = await db.investments.find(q, {"_id": 0}).sort("invested_at", -1).to_list(100000)
        cols = ['invested_at', 'farm', 'category', 'amount', 'currency', 'description']
    else:
        rows = await db.produce.find(q, {"_id": 0}).sort("created_at", -1).to_list(100000)
        cols = ['farm', 'name', 'category', 'quantity', 'unit', 'low_stock_threshold', 'notes']
    for r in rows:
        r['farm'] = farms.get(r.get('farm_id'), '')
        for k in ('sold_at', 'invested_at'):
            if isinstance(r.get(k), datetime):
                r[k] = r[k].strftime('%Y-%m-%d %H:%M')
    fname = f"farmhand-{kind}-{now_utc().strftime('%Y%m%d')}.csv"
    return Response(_csv(rows, cols), media_type='text/csv; charset=utf-8',
                    headers={'Content-Disposition': f'attachment; filename="{fname}"'})

# ==================== AI Assistant ====================

SYSTEM_PROMPT = (
    "You are Farm Hand AI — an expert agriculture assistant for smallholder and commercial farmers. "
    "You help with: crop planning, disease detection from photos, prevention & treatment tips, "
    "profit/investment analysis, market suggestions, product/input recommendations, and general "
    "farm-friend community advice. Be concise, actionable, and grounded. If a photo of a plant, leaf, "
    "produce, or soil is shared, identify likely issues (disease, pest, deficiency), confidence, "
    "prevention, and treatment. If farm data (revenue, investment, produce) is shared, analyze "
    "profitability and give clear next steps. Use short paragraphs and bullet lists."
)


def image_mime(b64: str) -> str:
    if b64.startswith('data:') and ';' in b64:
        return b64[5:b64.index(';')]
    head = base64.b64decode(strip_data_url(b64)[:16] + '==', validate=False)[:4]
    if head.startswith(b'\x89PNG'):
        return 'image/png'
    if head.startswith(b'RIFF'):
        return 'image/webp'
    return 'image/jpeg'

CHAT_HISTORY_TURNS = 20  # messages of earlier conversation sent back to the model

async def llm_reply(system: str, history: List[dict], text: str, image_b64: Optional[str]) -> str:
    """Send the conversation to Gemini and return the reply text.
    history: earlier messages [{role: 'user'|'assistant', content: str}], oldest first."""
    if GEMINI_API_KEY:
        from google import genai
        from google.genai import types
        global _genai_client
        if _genai_client is None:
            _genai_client = genai.Client(api_key=GEMINI_API_KEY)
        contents = [
            types.Content(role='model' if m['role'] == 'assistant' else 'user',
                          parts=[types.Part.from_text(text=m['content'])])
            for m in history
        ]
        parts = [types.Part.from_text(text=text)]
        if image_b64:
            parts.insert(0, types.Part.from_bytes(data=base64.b64decode(strip_data_url(image_b64)),
                                                  mime_type=image_mime(image_b64)))
        contents.append(types.Content(role='user', parts=parts))
        resp = await _genai_client.aio.models.generate_content(
            model=GEMINI_MODEL, contents=contents,
            config=types.GenerateContentConfig(system_instruction=system, max_output_tokens=2048),
        )
        return (resp.text or '').strip()
    if EMERGENT_LLM_KEY:
        # Legacy path: Emergent's LlmChat keeps history only in-process, so we replay it ourselves.
        from emergentintegrations.llm.chat import LlmChat, UserMessage, ImageContent
        chat = LlmChat(api_key=EMERGENT_LLM_KEY, session_id=uid('chat'), system_message=system
                       ).with_model("gemini", GEMINI_MODEL)
        transcript = "\n".join(f"{'Farmer' if m['role'] == 'user' else 'You'}: {m['content']}" for m in history)
        full = (f"Earlier in this conversation:\n{transcript}\n\n" if transcript else '') + text
        files = [ImageContent(image_base64=strip_data_url(image_b64))] if image_b64 else None
        msg = UserMessage(text=full, file_contents=files) if files else UserMessage(text=full)
        return str(await chat.send_message(msg))
    raise RuntimeError('No LLM key configured')

_genai_client = None

async def farm_context(user: dict) -> str:
    owner = user['user_id']
    farms = await db.farms.find({"owner_id": owner}, {"_id": 0}).to_list(20)
    produce = await db.produce.find({"owner_id": owner}, {"_id": 0}).to_list(50)
    recent_sales = await db.sales.find({"owner_id": owner, "voided": {"$ne": True}}, {"_id": 0}).sort("sold_at", -1).to_list(10)
    recent_invest = await db.investments.find({"owner_id": owner}, {"_id": 0}).sort("invested_at", -1).to_list(10)
    target = user.get('primary_currency', 'USD')
    sym = CURRENCY_SYMBOLS.get(target, target + ' ')
    rev = sum(convert_amount(s.get('total', 0), s.get('currency', 'USD'), target) for s in recent_sales)
    inv = sum(convert_amount(i.get('amount', 0), i.get('currency', 'USD'), target) for i in recent_invest)
    stock = ", ".join(f"{p.get('name','?')} {p.get('quantity',0):g} {p.get('unit','')}".strip() for p in produce[:20])
    return (
        f"[Farmer: {user.get('name','')}]"
        f"\nFarms ({len(farms)}): " + ", ".join(f"{f.get('name','?')} ({f.get('location') or 'location unknown'})" for f in farms) +
        f"\nProduce in stock ({len(produce)}): {stock or 'none'}" +
        f"\nRecent sales revenue (last 10 sales): {sym}{rev:.2f}" +
        f"\nRecent investments (last 10): {sym}{inv:.2f}"
    )

@api_router.post('/assistant/chat')
async def assistant_chat(body: ChatIn, authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    if not (GEMINI_API_KEY or EMERGENT_LLM_KEY):
        raise HTTPException(503, 'The AI assistant is not configured yet.')

    # Rate limit: 10 messages / minute, 100 / day
    await rate_limit(f"chat:{user['user_id']}", max_calls=10, window_seconds=60)
    await daily_quota(user['user_id'], 'assistant_chat', 100)

    session_id = body.session_id or uid('chat')
    earlier = await db.chat_messages.find(
        {"session_id": session_id, "user_id": user['user_id']}, {"_id": 0, "role": 1, "content": 1}
    ).sort("created_at", -1).to_list(CHAT_HISTORY_TURNS)
    earlier.reverse()

    try:
        system = SYSTEM_PROMPT + "\n\nCurrent farm data for this farmer:\n" + await farm_context(user)
        reply_text = None
        last_err: Optional[Exception] = None
        for _attempt in range(2):  # single retry for transient LLM errors
            try:
                reply_text = await llm_reply(system, earlier, body.message, body.image_base64)
                if reply_text:
                    break
            except Exception as inner:
                last_err = inner
        if not reply_text:
            raise last_err or RuntimeError('Empty LLM reply')
    except Exception:
        logging.exception('assistant error')
        raise HTTPException(502, 'The AI assistant is unavailable right now. Please try again.')

    # Save both turns only after success, so a failed call leaves no dangling message.
    t = now_utc()
    await db.chat_messages.insert_many([
        {"session_id": session_id, "user_id": user['user_id'], "role": "user", "content": body.message,
         "has_image": bool(body.image_base64), "created_at": t},
        {"session_id": session_id, "user_id": user['user_id'], "role": "assistant", "content": reply_text,
         "has_image": False, "created_at": t + timedelta(milliseconds=1)},
    ])
    return {"session_id": session_id, "reply": reply_text}

@api_router.get('/assistant/history')
async def assistant_history(session_id: str, authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    msgs = await db.chat_messages.find(
        {"session_id": session_id, "user_id": user['user_id']}, {"_id": 0}
    ).sort("created_at", 1).to_list(200)
    return msgs

@api_router.get('/assistant/sessions')
async def assistant_sessions(authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    pipeline = [
        {"$match": {"user_id": user['user_id']}},
        {"$sort": {"created_at": -1}},
        {"$group": {
            "_id": "$session_id",
            "last": {"$first": "$content"},
            "last_at": {"$first": "$created_at"},
        }},
        {"$sort": {"last_at": -1}},
        {"$limit": 30},
    ]
    out = []
    async for row in db.chat_messages.aggregate(pipeline):
        out.append({"session_id": row["_id"], "last": row.get("last", "")[:120], "last_at": row.get("last_at")})
    return out

# ==================== Community ====================

REPORTS_TO_AUTO_HIDE = 3  # distinct reporters before a post is hidden pending review

def is_admin(user: dict) -> bool:
    return (user.get('email') or '').lower() in ADMIN_EMAILS

@api_router.post('/community/posts')
async def create_post(body: PostIn, authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    await rate_limit(f"post:{user['user_id']}", max_calls=10, window_seconds=3600)
    image_url = await store_image(body.image_base64, f"posts/{user['user_id']}") if body.image_base64 else None
    doc = {
        "post_id": uid('po'),
        "user_id": user['user_id'],
        "user_name": user.get('name', 'Farmer'),
        "user_picture": user.get('picture') if is_url(user.get('picture')) else None,
        "content": body.content,
        "image_url": image_url,
        "likes": 0,
        "liked_by": [],
        "hidden": False,
        "created_at": now_utc(),
    }
    await db.posts.insert_one(doc)
    doc.pop('_id', None)
    doc.pop('liked_by', None)
    doc['liked_by_me'] = False
    return doc

@api_router.get('/community/posts')
async def list_posts(before: Optional[str] = None, limit: int = 20, authorization: Optional[str] = Header(None)):
    """Newest first. Pass `before` (created_at of the last post) for the next page."""
    user = await get_current_user(authorization)
    limit = max(1, min(limit, 50))
    blocked = user.get('blocked_users') or []
    q: dict = {"hidden": {"$ne": True}}
    if blocked:
        q["user_id"] = {"$nin": blocked}
    if before:
        q["created_at"] = {"$lt": parse_cursor(before)}
    posts = await db.posts.find(q, {"_id": 0, "image_base64": 0}).sort("created_at", -1).limit(limit).to_list(limit)
    for p in posts:
        p['liked_by_me'] = user['user_id'] in (p.pop('liked_by', None) or [])
        p['is_mine'] = p.get('user_id') == user['user_id']
    return posts

@api_router.post('/community/posts/{post_id}/like')
async def like_post(post_id: str, authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    r = await db.posts.update_one(
        {"post_id": post_id, "liked_by": {"$ne": user['user_id']}},
        {"$addToSet": {"liked_by": user['user_id']}, "$inc": {"likes": 1}},
    )
    if r.matched_count == 0:
        if not await db.posts.find_one({"post_id": post_id}, {"_id": 1}):
            raise HTTPException(404, 'Post not found')
        return {"ok": True, "already_liked": True}
    return {"ok": True, "already_liked": False}

@api_router.delete('/community/posts/{post_id}')
async def delete_post(post_id: str, authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    q = {"post_id": post_id} if is_admin(user) else {"post_id": post_id, "user_id": user['user_id']}
    post = await db.posts.find_one(q, {"_id": 0, "image_url": 1})
    if not post:
        raise HTTPException(404, 'Post not found')
    await db.posts.delete_one(q)
    await delete_image(post.get('image_url'))
    await db.reports.delete_many({"post_id": post_id})
    return {"ok": True}

@api_router.post('/community/posts/{post_id}/report')
async def report_post(post_id: str, body: ReportIn, authorization: Optional[str] = Header(None)):
    """Report objectionable content. Posts reported by several people are hidden until reviewed."""
    user = await get_current_user(authorization)
    await rate_limit(f"report:{user['user_id']}", max_calls=20, window_seconds=3600)
    post = await db.posts.find_one({"post_id": post_id}, {"_id": 0, "user_id": 1})
    if not post:
        raise HTTPException(404, 'Post not found')
    if post['user_id'] == user['user_id']:
        raise HTTPException(400, 'You cannot report your own post')
    await db.reports.update_one(
        {"post_id": post_id, "reporter_id": user['user_id']},
        {"$setOnInsert": {"report_id": uid('rp'), "post_id": post_id, "reporter_id": user['user_id'],
                          "author_id": post['user_id'], "reason": body.reason, "details": body.details,
                          "status": "open", "created_at": now_utc()}},
        upsert=True,
    )
    n = await db.reports.count_documents({"post_id": post_id, "status": "open"})
    if n >= REPORTS_TO_AUTO_HIDE:
        await db.posts.update_one({"post_id": post_id}, {"$set": {"hidden": True, "hidden_reason": "reports"}})
    return {"ok": True}

@api_router.post('/community/users/{user_id}/block')
async def block_user(user_id: str, authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    if user_id == user['user_id']:
        raise HTTPException(400, 'You cannot block yourself')
    await db.users.update_one({"user_id": user['user_id']}, {"$addToSet": {"blocked_users": user_id}})
    return {"ok": True}

@api_router.delete('/community/users/{user_id}/block')
async def unblock_user(user_id: str, authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    await db.users.update_one({"user_id": user['user_id']}, {"$pull": {"blocked_users": user_id}})
    return {"ok": True}

@api_router.get('/community/blocked')
async def list_blocked(authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    ids = user.get('blocked_users') or []
    users = await db.users.find({"user_id": {"$in": ids}}, {"_id": 0, "user_id": 1, "name": 1}).to_list(500)
    return users

# ---- Moderation (admins listed in ADMIN_EMAILS) ----

async def require_admin(authorization: Optional[str]) -> dict:
    user = await get_current_user(authorization)
    if not is_admin(user):
        raise HTTPException(404, 'Not found')
    return user

@api_router.get('/admin/reports')
async def admin_reports(status: Literal['open', 'resolved'] = 'open', authorization: Optional[str] = Header(None)):
    await require_admin(authorization)
    reports = await db.reports.find({"status": status}, {"_id": 0}).sort("created_at", -1).to_list(200)
    post_ids = list({r['post_id'] for r in reports})
    posts = {p['post_id']: p for p in await db.posts.find(
        {"post_id": {"$in": post_ids}}, {"_id": 0, "liked_by": 0, "image_base64": 0}).to_list(len(post_ids) or 1)}
    for r in reports:
        r['post'] = posts.get(r['post_id'])
    return reports

@api_router.post('/admin/posts/{post_id}/{action}')
async def admin_post_action(post_id: str, action: Literal['hide', 'restore'], authorization: Optional[str] = Header(None)):
    await require_admin(authorization)
    r = await db.posts.update_one({"post_id": post_id}, {"$set": {"hidden": action == 'hide', "hidden_reason": "admin" if action == 'hide' else None}})
    if r.matched_count == 0:
        raise HTTPException(404, 'Post not found')
    await db.reports.update_many({"post_id": post_id, "status": "open"},
                                 {"$set": {"status": "resolved", "resolution": action, "resolved_at": now_utc()}})
    return {"ok": True}

# ==================== Marketplace ====================
# Listings and payments are not real yet. Until MARKETPLACE_ENABLED=true the app shows
# "Coming soon" and subscribing is refused, so nobody can get premium for free.

MARKET_LISTINGS = [
    {"id": "m1", "name": "AgriBazaar", "category": "Wholesale", "reach": "Nation-wide", "commission": "3%", "image": "https://images.pexels.com/photos/5425794/pexels-photo-5425794.jpeg"},
    {"id": "m2", "name": "FarmToCity", "category": "Direct-to-consumer", "reach": "Metro", "commission": "8%", "image": "https://images.unsplash.com/photo-1494187570835-b188e7f0f26e"},
    {"id": "m3", "name": "GreenGrocer Co-op", "category": "Local", "reach": "Regional", "commission": "5%", "image": "https://images.pexels.com/photos/5425794/pexels-photo-5425794.jpeg"},
    {"id": "m4", "name": "OrganicHub Export", "category": "Export", "reach": "International", "commission": "12%", "image": "https://images.unsplash.com/photo-1494187570835-b188e7f0f26e"},
]

@api_router.get('/market/listings')
async def market_listings(authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    sub = user.get('subscription', {}) or {}
    if not MARKETPLACE_ENABLED:
        return {"listings": [], "subscription": sub, "coming_soon": True}
    return {"listings": MARKET_LISTINGS, "subscription": sub, "coming_soon": False}

@api_router.post('/market/subscribe')
async def subscribe(authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    if not MARKETPLACE_ENABLED:
        raise HTTPException(403, 'The marketplace is coming soon.')
    await db.users.update_one(
        {"user_id": user['user_id']},
        {"$set": {"subscription": {"active": True, "plan": "premium", "renews_at": (now_utc() + timedelta(days=30)).isoformat()}}}
    )
    return {"ok": True, "active": True}

@api_router.post('/market/unsubscribe')
async def unsubscribe(authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    await db.users.update_one(
        {"user_id": user['user_id']},
        {"$set": {"subscription": {"active": False, "plan": None, "renews_at": None}}}
    )
    return {"ok": True, "active": False}

# ==================== Root ====================

@api_router.get('/')
async def root():
    return {"service": "Farm Hand API", "ok": True}

@api_router.get('/health')
async def health():
    """Used by the host's health check: fails if MongoDB is unreachable."""
    try:
        await db.command('ping')
    except Exception:
        raise HTTPException(503, 'database unavailable')
    return {"ok": True}

@api_router.get('/admin/client-ip')
async def admin_client_ip(request: Request, authorization: Optional[str] = Header(None)):
    """After deploying, open this as an admin to check rate limits see your real IP."""
    await require_admin(authorization)
    return {"client_ip": client_ip(request), "x_forwarded_for": request.headers.get('x-forwarded-for'),
            "peer": request.client.host if request.client else None,
            "headers": {k: v for k, v in request.headers.items() if 'ip' in k or 'forward' in k}}

app.include_router(api_router)

# CORS: since the client uses bearer tokens (no cookies), allow_credentials must be False
# so wildcard origins remain safe. Set FRONTEND_ORIGINS env (comma-separated) to lock down further.
_allowed_origins_env = os.environ.get('FRONTEND_ORIGINS', '').strip()
_allowed_origins = [o.strip() for o in _allowed_origins_env.split(',') if o.strip()] if _allowed_origins_env else ["*"]
if IS_PROD and "*" in _allowed_origins:
    # Native apps send no Origin header, so this only affects the web build.
    raise RuntimeError('Set FRONTEND_ORIGINS (comma-separated web origins) in production')
app.add_middleware(
    CORSMiddleware,
    allow_credentials=False,
    allow_origins=_allowed_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')

@app.on_event("shutdown")
async def shutdown_db_client():
    client.close()
