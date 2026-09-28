"""Sales, expenses, dashboard and CSV export."""
from fastapi import APIRouter, HTTPException, Header
from typing import List, Optional, Literal
from datetime import datetime, timedelta
from farmhand import core
from farmhand.core import (now_utc, uid, rate_limit, get_current_user, page_query)
from farmhand.models import SaleIn, SaleUpdateIn, VoidIn, InvestmentIn
from farmhand.currency import (CURRENCY_SYMBOLS, FX_STATE, convert_amount, refresh_fx_rates_if_stale)

router = APIRouter()

@router.post('/sales')
async def create_sale(body: SaleIn, authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    if body.quantity <= 0:
        raise HTTPException(400, 'Quantity must be positive')
    if body.rate <= 0:
        raise HTTPException(400, 'Rate must be positive')
    # Fetch produce for stock check + ownership
    prod = await core.db.produce.find_one(
        {"produce_id": body.produce_id, "owner_id": user['user_id'], "farm_id": body.farm_id},
        {"_id": 0},
    )
    if not prod:
        raise HTTPException(404, 'Produce not found for this farm')
    available = float(prod.get('quantity', 0) or 0)
    if body.quantity > available:
        raise HTTPException(400, f"Not enough stock. Available: {available:g} {prod.get('unit','')}, requested: {body.quantity:g}")
    seller = await core.db.sellers.find_one(
        {"seller_id": body.seller_id, "owner_id": user['user_id']},
        {"_id": 0},
    )
    if not seller:
        raise HTTPException(404, 'Seller not found')
    if not seller.get('currency'):
        raise HTTPException(400, 'Seller currency not set. Set seller currency first.')
    currency = seller['currency']

    # Atomically decrement stock (guard against race)
    r = await core.db.produce.update_one(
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
        await core.db.sales.insert_one(doc)
    except Exception:
        # Don't lose stock if the sale could not be saved.
        await core.db.produce.update_one({"produce_id": body.produce_id}, {"$inc": {"quantity": body.quantity}})
        raise
    doc.pop('_id', None)
    return doc


@router.get('/sales')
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
    items = await core.db.sales.find(page_query(q, 'sold_at', before), {"_id": 0}).sort("sold_at", -1).limit(limit).to_list(limit)
    return items

@router.patch('/sales/{sale_id}')
async def update_sale(sale_id: str, body: SaleUpdateIn, authorization: Optional[str] = Header(None)):
    """Correct a sale's quantity, rate or notes; stock is adjusted by the difference (FR-11)."""
    user = await get_current_user(authorization)
    sale = await core.db.sales.find_one({"sale_id": sale_id, "owner_id": user['user_id']}, {"_id": 0})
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
        r = await core.db.produce.update_one(prod_q, {"$inc": {"quantity": -delta}})
        if r.matched_count == 0:
            exists = await core.db.produce.find_one({"produce_id": sale['produce_id']}, {"_id": 0, "quantity": 1})
            if exists and delta > 0:
                raise HTTPException(400, f"Not enough stock. Available: {float(exists.get('quantity', 0)):g}")
            # produce was deleted: allow editing the record without touching stock
    qty = float(updates.get('quantity', sale['quantity']))
    rate = float(updates.get('rate', sale['rate']))
    updates['total'] = round(qty * rate, 2)
    updates['edited_at'] = now_utc()
    await core.db.sales.update_one({"sale_id": sale_id}, {"$set": updates})
    return await core.db.sales.find_one({"sale_id": sale_id}, {"_id": 0})

@router.post('/sales/{sale_id}/void')
async def void_sale(sale_id: str, body: Optional[VoidIn] = None, authorization: Optional[str] = Header(None)):
    """Cancel a sale and put its quantity back in stock (FR-11). The record is kept, marked voided."""
    user = await get_current_user(authorization)
    sale = await core.db.sales.find_one_and_update(
        {"sale_id": sale_id, "owner_id": user['user_id'], "voided": {"$ne": True}},
        {"$set": {"voided": True, "voided_at": now_utc(), "void_reason": (body.reason if body else None)}},
        projection={"_id": 0},
    )
    if not sale:
        if await core.db.sales.find_one({"sale_id": sale_id, "owner_id": user['user_id']}, {"_id": 1}):
            raise HTTPException(400, 'This sale was already voided')
        raise HTTPException(404, 'Sale not found')
    r = await core.db.produce.update_one({"produce_id": sale['produce_id'], "owner_id": user['user_id']},
                                    {"$inc": {"quantity": sale['quantity']}})
    return {"ok": True, "stock_restored": r.matched_count > 0}

@router.post('/investments')
async def create_investment(body: InvestmentIn, authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    farm = await core.db.farms.find_one({"farm_id": body.farm_id, "owner_id": user['user_id']}, {"_id": 0})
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
    await core.db.investments.insert_one(doc)
    doc.pop('_id', None)
    return doc

@router.get('/investments')
async def list_investments(farm_id: Optional[str] = None, limit: int = 500, before: Optional[str] = None,
                           authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    q: dict = {"owner_id": user['user_id']}
    if farm_id:
        q['farm_id'] = farm_id
    limit = max(1, min(limit, 1000))
    items = await core.db.investments.find(page_query(q, 'invested_at', before), {"_id": 0}).sort("invested_at", -1).limit(limit).to_list(limit)
    return items

@router.delete('/investments/{investment_id}')
async def delete_investment(investment_id: str, authorization: Optional[str] = Header(None)):
    user = await get_current_user(authorization)
    r = await core.db.investments.delete_one({"investment_id": investment_id, "owner_id": user['user_id']})
    if r.deleted_count == 0:
        raise HTTPException(404, 'Not found')
    return {"ok": True}

def _by_unit(items, qty_key='quantity', unit_key='unit') -> dict:
    out: dict = {}
    for it in items:
        u = it.get(unit_key) or 'units'
        out[u] = round(out.get(u, 0) + float(it.get(qty_key) or 0), 3)
    return out

@router.get('/dashboard')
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

    sales = await core.db.sales.find({**base, "sold_at": {"$gte": start}, "voided": {"$ne": True}}, {"_id": 0}).to_list(5000)
    invests = await core.db.investments.find({**base, "invested_at": {"$gte": start}}, {"_id": 0}).to_list(5000)
    produce = await core.db.produce.find(base, {"_id": 0}).to_list(2000)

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

@router.get('/export/{kind}.csv')
async def export_csv(kind: Literal['sales', 'investments', 'produce'], farm_id: Optional[str] = None,
                     authorization: Optional[str] = Header(None)):
    from fastapi.responses import Response
    user = await get_current_user(authorization)
    await rate_limit(f"export:{user['user_id']}", max_calls=30, window_seconds=3600)
    q: dict = {"owner_id": user['user_id']}
    if farm_id:
        q['farm_id'] = farm_id
    farms = {f['farm_id']: f.get('name') for f in await core.db.farms.find({"owner_id": user['user_id']}, {"_id": 0, "farm_id": 1, "name": 1}).to_list(1000)}
    if kind == 'sales':
        rows = await core.db.sales.find(q, {"_id": 0}).sort("sold_at", -1).to_list(100000)
        cols = ['sold_at', 'farm', 'produce_name', 'produce_category', 'quantity', 'produce_unit', 'rate', 'total',
                'currency', 'seller_name', 'notes', 'voided']
    elif kind == 'investments':
        rows = await core.db.investments.find(q, {"_id": 0}).sort("invested_at", -1).to_list(100000)
        cols = ['invested_at', 'farm', 'category', 'amount', 'currency', 'description']
    else:
        rows = await core.db.produce.find(q, {"_id": 0}).sort("created_at", -1).to_list(100000)
        cols = ['farm', 'name', 'category', 'quantity', 'unit', 'low_stock_threshold', 'notes']
    for r in rows:
        r['farm'] = farms.get(r.get('farm_id'), '')
        for k in ('sold_at', 'invested_at'):
            if isinstance(r.get(k), datetime):
                r[k] = r[k].strftime('%Y-%m-%d %H:%M')
    fname = f"farmhand-{kind}-{now_utc().strftime('%Y%m%d')}.csv"
    return Response(_csv(rows, cols), media_type='text/csv; charset=utf-8',
                    headers={'Content-Disposition': f'attachment; filename="{fname}"'})
