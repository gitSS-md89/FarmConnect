"""Offline test harness: runs the FastAPI app in-process against an in-memory
Mongo (mongomock-motor). No server, network or real database needed.
Run:  cd backend && pytest tests/offline -q
"""
import os
import sys

os.environ.setdefault('MONGO_URL', 'mongodb://localhost:27017')
os.environ.setdefault('DB_NAME', 'farmhand_test')
os.environ.setdefault('JWT_SECRET', 'test-secret-that-is-long-enough-1234567890')
os.environ.setdefault('TRUSTED_PROXY_HOPS', '1')
os.environ.setdefault('FX_LIVE_RATES', 'false')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

import pytest
from mongomock_motor import AsyncMongoMockClient
from fastapi.testclient import TestClient

import server
from farmhand import core


@pytest.fixture()
def db():
    mock = AsyncMongoMockClient(tz_aware=True)
    core.client = mock
    core.db = mock['farmhand_test']
    yield core.db


@pytest.fixture()
def client(db):
    with TestClient(server.app) as c:
        yield c


_counter = {'n': 0}


def _next_ip():
    _counter['n'] += 1
    n = _counter['n']
    return f"10.{(n >> 16) & 255}.{(n >> 8) & 255}.{n & 255}"


@pytest.fixture()
def make_user(client):
    """Register a fresh user and return (headers, user)."""
    def _make(email=None, password='password123', name='Test Farmer'):
        _counter['n'] += 1
        email = email or f"user{_counter['n']}@example.com"
        r = client.post('/api/auth/register', json={'email': email, 'password': password, 'name': name},
                        headers={'X-Forwarded-For': _next_ip()})
        assert r.status_code == 200, r.text
        data = r.json()
        return {'Authorization': f"Bearer {data['token']}"}, data['user']
    return _make


@pytest.fixture()
def farm(client, make_user):
    """A user with one farm, one produce item and one seller."""
    h, user = make_user()
    f = client.post('/api/farms', json={'name': 'Green Acres', 'location': 'Pune, India'}, headers=h).json()
    p = client.post('/api/produce', json={'farm_id': f['farm_id'], 'name': 'Tomato', 'category': 'Vegetables',
                                          'quantity': 100, 'unit': 'kg', 'low_stock_threshold': 10}, headers=h).json()
    s = client.post('/api/sellers', json={'name': 'Local Mandi', 'location': 'Pune, India'}, headers=h).json()
    return {'h': h, 'user': user, 'farm': f, 'produce': p, 'seller': s}


@pytest.fixture(autouse=True)
def frozen_rate_limit_clock(monkeypatch):
    """Fixed-window rate limits reset on window boundaries; pin the clock so tests that
    count requests can't straddle one (e.g. when run at hh:59:59)."""
    from farmhand import core as _core
    import types
    monkeypatch.setattr(_core, 'time', types.SimpleNamespace(time=lambda: 1_800_000_000 + 450.0))
