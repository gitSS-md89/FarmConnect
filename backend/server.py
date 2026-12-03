"""Farm Hand API entry point: `uvicorn server:app` / `gunicorn server:app -k uvicorn.workers.UvicornWorker`.

The code lives in the farmhand package:
  farmhand/config.py    settings from environment variables
  farmhand/core.py      database, auth, rate limits, images, pagination
  farmhand/models.py    request bodies
  farmhand/currency.py  currencies and exchange rates
  farmhand/routers/     auth, farms, records, assistant, community, meta
"""
import logging
import os
from fastapi import FastAPI
from starlette.middleware.cors import CORSMiddleware

from farmhand import config as cfg
from farmhand import core
from farmhand import currency
from farmhand.routers import auth, farms, records, assistant, community, meta

if cfg.SENTRY_DSN:
    import sentry_sdk
    sentry_sdk.init(dsn=cfg.SENTRY_DSN, environment=cfg.APP_ENV, send_default_pii=False,
                    traces_sample_rate=float(os.environ.get('SENTRY_TRACES_SAMPLE_RATE', '0.1')))

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')

app = FastAPI(title='Farm Hand API')
for module in (auth, farms, records, assistant, community, meta, currency):
    app.include_router(module.router, prefix='/api')

# CORS: the client uses bearer tokens (no cookies), so allow_credentials stays False.
app.add_middleware(
    CORSMiddleware,
    allow_credentials=False,
    allow_origins=cfg.FRONTEND_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.on_event("startup")
async def startup():
    await core.db.users.create_index("email", unique=True)
    await core.db.users.create_index("user_id", unique=True)
    await core.db.user_sessions.create_index("session_token", unique=True)
    await core.db.user_sessions.create_index("expires_at", expireAfterSeconds=0)
    await core.db.farms.create_index([("owner_id", 1), ("farm_id", 1)])
    await core.db.produce.create_index("farm_id")
    await core.db.sales.create_index([("farm_id", 1), ("sold_at", -1)])
    await core.db.investments.create_index([("farm_id", 1), ("invested_at", -1)])
    await core.db.rate_quotas.create_index("key", unique=True)
    await core.db.rate_quotas.create_index("created_at", expireAfterSeconds=48 * 3600)
    await core.db.rate_limits.create_index("key", unique=True)
    await core.db.rate_limits.create_index("expires_at", expireAfterSeconds=0)
    await core.db.password_resets.create_index("email", unique=True)
    await core.db.password_resets.create_index("expires_at", expireAfterSeconds=0)
    await core.db.reports.create_index([("post_id", 1), ("reporter_id", 1)], unique=True)
    await core.db.reports.create_index([("status", 1), ("created_at", -1)])
    # Owner-scoped list queries (previously full collection scans)
    await core.db.produce.create_index([("owner_id", 1), ("created_at", -1)])
    await core.db.sellers.create_index([("owner_id", 1), ("created_at", -1)])
    await core.db.sales.create_index([("owner_id", 1), ("sold_at", -1)])
    await core.db.investments.create_index([("owner_id", 1), ("invested_at", -1)])
    await core.db.chat_messages.create_index([("user_id", 1), ("session_id", 1), ("created_at", 1)])
    await core.db.posts.create_index([("created_at", -1)])
    # Migration: ensure every existing user has token_version
    await core.db.users.update_many(
        {"token_version": {"$exists": False}},
        {"$set": {"token_version": 1}},
    )


@app.on_event("shutdown")
async def shutdown_db_client():
    core.client.close()
