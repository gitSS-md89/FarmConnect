"""Farms, produce (stock) and buyers/sellers."""
from fastapi import APIRouter, HTTPException, Header
from typing import Optional
from farmhand import core
from farmhand.core import (now_utc, uid, get_current_user, store_image, delete_image)
from farmhand.models import FarmIn, FarmUpdateIn, ProduceIn, SellerIn, SellerCurrencyIn, ProduceUpdateIn, RestockIn
from farmhand.currency import (CURRENCY_SYMBOLS, detect_currency, detect_unit)

router = APIRouter()

@router.post('/farms')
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
    await core.db.farms.insert_one(doc)
    doc.pop('_id', None)
    return doc

@router.patch('/farms/{farm_id}')
async def update_farm(farm_id: str, body: FarmUpdateIn, authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    updates: dict = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None}
    if 'currency' in updates and updates['currency'] not in CURRENCY_SYMBOLS:
        raise HTTPException(400, 'Unsupported currency')
    if not updates:
        raise HTTPException(400, 'No changes provided')
    old_logo = None
    if 'logo' in updates:
        existing = await core.db.farms.find_one({"farm_id": farm_id, "owner_id": user['user_id']}, {"_id": 0, "logo": 1})
        if not existing:
            raise HTTPException(404, 'Farm not found')
        old_logo = existing.get('logo')
        updates['logo'] = await store_image(updates['logo'], f"logos/{user['user_id']}")
    r = await core.db.farms.update_one(
        {"farm_id": farm_id, "owner_id": user['user_id']},
        {"$set": updates},
    )
    if r.matched_count == 0:
        raise HTTPException(404, 'Farm not found')
    if old_logo and old_logo != updates.get('logo'):
        await delete_image(old_logo)
    return await core.db.farms.find_one({"farm_id": farm_id}, {"_id": 0})

@router.get('/farms')
async def list_farms(authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    farms = await core.db.farms.find({"owner_id": user['user_id']}, {"_id": 0}).sort("created_at", -1).to_list(200)
    return farms

@router.delete('/farms/{farm_id}')
async def delete_farm(farm_id: str, authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    farm = await core.db.farms.find_one({"farm_id": farm_id, "owner_id": user['user_id']}, {"_id": 0, "logo": 1})
    r = await core.db.farms.delete_one({"farm_id": farm_id, "owner_id": user['user_id']})
    if r.deleted_count == 0:
        raise HTTPException(404, 'Farm not found')
    await delete_image((farm or {}).get('logo'))
    await core.db.produce.delete_many({"farm_id": farm_id})
    await core.db.sales.delete_many({"farm_id": farm_id})
    await core.db.investments.delete_many({"farm_id": farm_id})
    return {"ok": True}

@router.post('/produce')
async def create_produce(body: ProduceIn, authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    farm = await core.db.farms.find_one({"farm_id": body.farm_id, "owner_id": user['user_id']}, {"_id": 0})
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
    await core.db.produce.insert_one(doc)
    doc.pop('_id', None)
    return doc

@router.get('/produce')
async def list_produce(farm_id: Optional[str] = None, authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    q = {"owner_id": user['user_id']}
    if farm_id:
        q['farm_id'] = farm_id
    items = await core.db.produce.find(q, {"_id": 0}).sort("created_at", -1).to_list(500)
    return items

@router.patch('/produce/{produce_id}')
async def update_produce(produce_id: str, body: ProduceUpdateIn, authorization: Optional[str] = Header(None)):
    """Edit produce details or correct the stock count (FR-08)."""
    user = await get_current_user(authorization)
    updates = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None}
    if not updates:
        raise HTTPException(400, 'No changes provided')
    r = await core.db.produce.update_one({"produce_id": produce_id, "owner_id": user['user_id']}, {"$set": updates})
    if r.matched_count == 0:
        raise HTTPException(404, 'Not found')
    return await core.db.produce.find_one({"produce_id": produce_id}, {"_id": 0})

@router.post('/produce/{produce_id}/restock')
async def restock_produce(produce_id: str, body: RestockIn, authorization: Optional[str] = Header(None)):
    """Add a new harvest/purchase to stock atomically (FR-08)."""
    user = await get_current_user(authorization)
    doc = await core.db.produce.find_one_and_update(
        {"produce_id": produce_id, "owner_id": user['user_id']},
        {"$inc": {"quantity": body.quantity}, "$set": {"last_restocked_at": now_utc()}},
        return_document=True, projection={"_id": 0},
    )
    if not doc:
        raise HTTPException(404, 'Not found')
    return doc

@router.delete('/produce/{produce_id}')
async def delete_produce(produce_id: str, authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    r = await core.db.produce.delete_one({"produce_id": produce_id, "owner_id": user['user_id']})
    if r.deleted_count == 0:
        raise HTTPException(404, 'Not found')
    return {"ok": True}

@router.post('/sellers')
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
    await core.db.sellers.insert_one(doc)
    doc.pop('_id', None)
    return doc

@router.patch('/sellers/{seller_id}/currency')
async def set_seller_currency(seller_id: str, body: SellerCurrencyIn, authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    if body.currency not in CURRENCY_SYMBOLS:
        raise HTTPException(400, 'Unsupported currency')
    r = await core.db.sellers.update_one(
        {"seller_id": seller_id, "owner_id": user['user_id']},
        {"$set": {"currency": body.currency}},
    )
    if r.matched_count == 0:
        raise HTTPException(404, 'Seller not found')
    seller = await core.db.sellers.find_one({"seller_id": seller_id}, {"_id": 0})
    return seller

@router.get('/sellers')
async def list_sellers(authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    items = await core.db.sellers.find({"owner_id": user['user_id']}, {"_id": 0}).sort("created_at", -1).to_list(200)
    return items
