"""Currencies, location-based detection and exchange rates (live with built-in fallback)."""
from fastapi import APIRouter
import logging
import asyncio
import re
import httpx
from typing import Optional
from datetime import timezone, timedelta
from farmhand import config as cfg
from farmhand import core
from farmhand.core import now_utc

router = APIRouter()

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

@router.get('/currencies')
async def list_currencies():
    return [{"code": c, "symbol": s} for c, s in CURRENCY_SYMBOLS.items()]

# ---- Live exchange rates (FR-23) ----
# Daily rates from a free public feed, shared across workers through Mongo. The built-in
# table above is the fallback when the feed is unreachable.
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
        cached = await core.db.fx_rates.find_one({"_id": "USD"})
        fetched_at = cached.get('fetched_at') if cached else None
        if fetched_at is not None and fetched_at.tzinfo is None:
            fetched_at = fetched_at.replace(tzinfo=timezone.utc)
        if cached and fetched_at and now_utc() - fetched_at < FX_MAX_AGE:
            _apply_rates(cached['rates'], cached.get('as_of'), cached.get('source', 'cache'))
            return
        async with httpx.AsyncClient(timeout=8) as hc:
            r = await hc.get(cfg.FX_API_URL)
        data = r.json()
        rates = data.get('rates') or {}
        if r.status_code != 200 or data.get('result', 'success') != 'success' or not rates:
            raise RuntimeError(f'fx feed returned {r.status_code}')
        as_of = data.get('time_last_update_utc') or now_utc().isoformat()
        if _apply_rates(rates, as_of, cfg.FX_API_URL.split('/')[2]):
            await core.db.fx_rates.replace_one({"_id": "USD"}, {"_id": "USD", "rates": rates, "as_of": as_of,
                                                           "source": FX_STATE['source'], "fetched_at": now_utc()}, upsert=True)
    except Exception:
        logging.warning('could not refresh exchange rates; using %s rates', FX_STATE['source'])

async def refresh_fx_rates_if_stale():
    """Start a background refresh at most every 30 minutes per worker; never blocks the request."""
    checked = FX_STATE.get('checked_at')
    if checked and now_utc() - checked < timedelta(minutes=30):
        return
    FX_STATE['checked_at'] = now_utc()
    if cfg.FX_ENABLED:
        FX_STATE['task'] = asyncio.create_task(_refresh_fx())

@router.get('/fx/rates')
async def fx_rates():
    await refresh_fx_rates_if_stale()
    return {"base": "USD", "rates": FX_RATES_PER_USD, "as_of": FX_STATE['as_of'], "source": FX_STATE['source'],
            "note": "Reference rates for converting totals; not for trading."}
