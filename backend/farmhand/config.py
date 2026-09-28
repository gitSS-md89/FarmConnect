"""All settings come from environment variables (see .env.example)."""
import os
from pathlib import Path
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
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
if IS_PROD and len(JWT_SECRET) < 32:
    raise RuntimeError('JWT_SECRET must be at least 32 characters in production')
JWT_ALGO = 'HS256'
JWT_TTL_DAYS = 7  # shortened from 30

# ---- Payload caps ----
MAX_TEXT = 4000
MAX_NAME = 200
MAX_B64_IMAGE = 2_500_000  # ~1.8 MB decoded

# ---- Images: S3-compatible object storage ----
S3_BUCKET = os.environ.get('S3_BUCKET', '')
S3_ENDPOINT_URL = os.environ.get('S3_ENDPOINT_URL') or None   # R2: https://<account>.r2.cloudflarestorage.com
S3_REGION = os.environ.get('S3_REGION', 'auto')
S3_PUBLIC_BASE_URL = os.environ.get('S3_PUBLIC_BASE_URL', '').rstrip('/')  # e.g. https://images.yourdomain.com

FX_API_URL = os.environ.get('FX_API_URL', 'https://open.er-api.com/v6/latest/USD')

FRONTEND_ORIGINS = [o.strip() for o in os.environ.get('FRONTEND_ORIGINS', '').split(',') if o.strip()] or ["*"]
if IS_PROD and "*" in FRONTEND_ORIGINS:
    # Native apps send no Origin header, so this only affects the web build.
    raise RuntimeError('Set FRONTEND_ORIGINS (comma-separated web origins) in production')
