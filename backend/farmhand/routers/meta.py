"""Service info, health check and admin diagnostics."""
from fastapi import APIRouter, HTTPException, Header, Request
from typing import Optional
from farmhand import core
from farmhand.core import (client_ip, require_admin)

router = APIRouter()

@router.get('/')
async def root():
    return {"service": "Farm Hand API", "ok": True}

@router.get('/health')
async def health():
    """Used by the host's health check: fails if MongoDB is unreachable."""
    try:
        await core.db.command('ping')
    except Exception:
        raise HTTPException(503, 'database unavailable')
    return {"ok": True}

@router.get('/admin/client-ip')
async def admin_client_ip(request: Request, authorization: Optional[str] = Header(None)):
    """After deploying, open this as an admin to check rate limits see your real IP."""
    await require_admin(authorization)
    return {"client_ip": client_ip(request), "x_forwarded_for": request.headers.get('x-forwarded-for'),
            "peer": request.client.host if request.client else None,
            "headers": {k: v for k, v in request.headers.items() if 'ip' in k or 'forward' in k}}

