"""Community feed, moderation and the (not yet live) marketplace."""
from fastapi import APIRouter, HTTPException, Header
from typing import Optional, Literal
from datetime import timedelta
from farmhand import config as cfg
from farmhand import core
from farmhand.core import (now_utc, uid, rate_limit, get_current_user, is_admin, require_admin, parse_cursor,
                           is_url, store_image, delete_image)
from farmhand.models import PostIn, ReportIn

router = APIRouter()

REPORTS_TO_AUTO_HIDE = 3  # distinct reporters before a post is hidden pending review

@router.post('/community/posts')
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
    await core.db.posts.insert_one(doc)
    doc.pop('_id', None)
    doc.pop('liked_by', None)
    doc['liked_by_me'] = False
    return doc

@router.get('/community/posts')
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
    posts = await core.db.posts.find(q, {"_id": 0, "image_base64": 0}).sort("created_at", -1).limit(limit).to_list(limit)
    for p in posts:
        p['liked_by_me'] = user['user_id'] in (p.pop('liked_by', None) or [])
        p['is_mine'] = p.get('user_id') == user['user_id']
    return posts

@router.post('/community/posts/{post_id}/like')
async def like_post(post_id: str, authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    r = await core.db.posts.update_one(
        {"post_id": post_id, "liked_by": {"$ne": user['user_id']}},
        {"$addToSet": {"liked_by": user['user_id']}, "$inc": {"likes": 1}},
    )
    if r.matched_count == 0:
        if not await core.db.posts.find_one({"post_id": post_id}, {"_id": 1}):
            raise HTTPException(404, 'Post not found')
        return {"ok": True, "already_liked": True}
    return {"ok": True, "already_liked": False}

@router.delete('/community/posts/{post_id}')
async def delete_post(post_id: str, authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    q = {"post_id": post_id} if is_admin(user) else {"post_id": post_id, "user_id": user['user_id']}
    post = await core.db.posts.find_one(q, {"_id": 0, "image_url": 1})
    if not post:
        raise HTTPException(404, 'Post not found')
    await core.db.posts.delete_one(q)
    await delete_image(post.get('image_url'))
    await core.db.reports.delete_many({"post_id": post_id})
    return {"ok": True}

@router.post('/community/posts/{post_id}/report')
async def report_post(post_id: str, body: ReportIn, authorization: Optional[str] = Header(None)):
    """Report objectionable content. Posts reported by several people are hidden until reviewed."""
    user = await get_current_user(authorization)
    await rate_limit(f"report:{user['user_id']}", max_calls=20, window_seconds=3600)
    post = await core.db.posts.find_one({"post_id": post_id}, {"_id": 0, "user_id": 1})
    if not post:
        raise HTTPException(404, 'Post not found')
    if post['user_id'] == user['user_id']:
        raise HTTPException(400, 'You cannot report your own post')
    await core.db.reports.update_one(
        {"post_id": post_id, "reporter_id": user['user_id']},
        {"$setOnInsert": {"report_id": uid('rp'), "post_id": post_id, "reporter_id": user['user_id'],
                          "author_id": post['user_id'], "reason": body.reason, "details": body.details,
                          "status": "open", "created_at": now_utc()}},
        upsert=True,
    )
    n = await core.db.reports.count_documents({"post_id": post_id, "status": "open"})
    if n >= REPORTS_TO_AUTO_HIDE:
        await core.db.posts.update_one({"post_id": post_id}, {"$set": {"hidden": True, "hidden_reason": "reports"}})
    return {"ok": True}

@router.post('/community/users/{user_id}/block')
async def block_user(user_id: str, authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    if user_id == user['user_id']:
        raise HTTPException(400, 'You cannot block yourself')
    await core.db.users.update_one({"user_id": user['user_id']}, {"$addToSet": {"blocked_users": user_id}})
    return {"ok": True}

@router.delete('/community/users/{user_id}/block')
async def unblock_user(user_id: str, authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    await core.db.users.update_one({"user_id": user['user_id']}, {"$pull": {"blocked_users": user_id}})
    return {"ok": True}

@router.get('/community/blocked')
async def list_blocked(authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    ids = user.get('blocked_users') or []
    users = await core.db.users.find({"user_id": {"$in": ids}}, {"_id": 0, "user_id": 1, "name": 1}).to_list(500)
    return users

# ---- Moderation (admins listed in cfg.ADMIN_EMAILS) ----

@router.get('/admin/reports')
async def admin_reports(status: Literal['open', 'resolved'] = 'open', authorization: Optional[str] = Header(None)):
    await require_admin(authorization)
    reports = await core.db.reports.find({"status": status}, {"_id": 0}).sort("created_at", -1).to_list(200)
    post_ids = list({r['post_id'] for r in reports})
    posts = {p['post_id']: p for p in await core.db.posts.find(
        {"post_id": {"$in": post_ids}}, {"_id": 0, "liked_by": 0, "image_base64": 0}).to_list(len(post_ids) or 1)}
    for r in reports:
        r['post'] = posts.get(r['post_id'])
    return reports

@router.post('/admin/posts/{post_id}/{action}')
async def admin_post_action(post_id: str, action: Literal['hide', 'restore'], authorization: Optional[str] = Header(None)):
    await require_admin(authorization)
    r = await core.db.posts.update_one({"post_id": post_id}, {"$set": {"hidden": action == 'hide', "hidden_reason": "admin" if action == 'hide' else None}})
    if r.matched_count == 0:
        raise HTTPException(404, 'Post not found')
    await core.db.reports.update_many({"post_id": post_id, "status": "open"},
                                 {"$set": {"status": "resolved", "resolution": action, "resolved_at": now_utc()}})
    return {"ok": True}

# Listings and payments are not real yet. Until cfg.MARKETPLACE_ENABLED=true the app shows
# "Coming soon" and subscribing is refused, so nobody can get premium for free.

MARKET_LISTINGS = [
    {"id": "m1", "name": "AgriBazaar", "category": "Wholesale", "reach": "Nation-wide", "commission": "3%", "image": "https://images.pexels.com/photos/5425794/pexels-photo-5425794.jpeg"},
    {"id": "m2", "name": "FarmToCity", "category": "Direct-to-consumer", "reach": "Metro", "commission": "8%", "image": "https://images.unsplash.com/photo-1494187570835-b188e7f0f26e"},
    {"id": "m3", "name": "GreenGrocer Co-op", "category": "Local", "reach": "Regional", "commission": "5%", "image": "https://images.pexels.com/photos/5425794/pexels-photo-5425794.jpeg"},
    {"id": "m4", "name": "OrganicHub Export", "category": "Export", "reach": "International", "commission": "12%", "image": "https://images.unsplash.com/photo-1494187570835-b188e7f0f26e"},
]

@router.get('/market/listings')
async def market_listings(authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    sub = user.get('subscription', {}) or {}
    if not cfg.MARKETPLACE_ENABLED:
        return {"listings": [], "subscription": sub, "coming_soon": True}
    return {"listings": MARKET_LISTINGS, "subscription": sub, "coming_soon": False}

@router.post('/market/subscribe')
async def subscribe(authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    if not cfg.MARKETPLACE_ENABLED:
        raise HTTPException(403, 'The marketplace is coming soon.')
    await core.db.users.update_one(
        {"user_id": user['user_id']},
        {"$set": {"subscription": {"active": True, "plan": "premium", "renews_at": (now_utc() + timedelta(days=30)).isoformat()}}}
    )
    return {"ok": True, "active": True}

@router.post('/market/unsubscribe')
async def unsubscribe(authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    await core.db.users.update_one(
        {"user_id": user['user_id']},
        {"$set": {"subscription": {"active": False, "plan": None, "renews_at": None}}}
    )
    return {"ok": True, "active": False}
