"""Offline unit tests (no server needed): run with `pytest tests/test_unit_currency.py`."""
import os, sys
os.environ.setdefault('MONGO_URL', 'mongodb://localhost:27017')
os.environ.setdefault('DB_NAME', 'test')
os.environ.setdefault('JWT_SECRET', 'test')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import pytest
from farmhand.currency import detect_currency, convert_amount

@pytest.mark.parametrize("loc,expected", [
    ("Cupertino, California", "USD"),        # used to match "up" -> INR
    ("New South Wales, Australia", "AUD"),   # used to match "wales" -> GBP
    ("Jerome, Idaho", None),                 # used to match "rome" -> EUR
    ("Houston, US", "USD"),
    ("Pune, Maharashtra", "INR"),
    ("Nairobi", "KES"),
    ("", None),
    (None, None),
])
def test_detect_currency(loc, expected):
    assert detect_currency(loc) == expected

def test_convert_roundtrip():
    assert convert_amount(83, "INR", "USD") == 1.0
    assert convert_amount(10, "USD", "USD") == 10
