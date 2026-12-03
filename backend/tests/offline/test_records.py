import asyncio
from farmhand import currency
from farmhand.routers import records


def sell(client, farm, qty, rate=10):
    return client.post('/api/sales', json={'farm_id': farm['farm']['farm_id'], 'produce_id': farm['produce']['produce_id'],
                                           'seller_id': farm['seller']['seller_id'], 'quantity': qty, 'rate': rate}, headers=farm['h'])


def stock(client, farm):
    items = client.get('/api/produce', headers=farm['h']).json()
    return next(p for p in items if p['produce_id'] == farm['produce']['produce_id'])['quantity']


def test_restock_and_edit_produce(client, farm):
    pid, h = farm['produce']['produce_id'], farm['h']
    assert client.post(f'/api/produce/{pid}/restock', json={'quantity': 25}, headers=h).json()['quantity'] == 125
    assert client.post(f'/api/produce/{pid}/restock', json={'quantity': -5}, headers=h).status_code == 422
    r = client.patch(f'/api/produce/{pid}', json={'quantity': 90, 'low_stock_threshold': 5, 'name': 'Roma tomato'}, headers=h).json()
    assert r['quantity'] == 90 and r['name'] == 'Roma tomato'


def test_oversell_blocked_and_void_restores_stock(client, farm):
    assert sell(client, farm, 150).status_code == 400
    sale = sell(client, farm, 40).json()
    assert stock(client, farm) == 60
    assert client.post(f"/api/sales/{sale['sale_id']}/void", json={'reason': 'buyer cancelled'}, headers=farm['h']).json()['stock_restored']
    assert stock(client, farm) == 100
    assert client.post(f"/api/sales/{sale['sale_id']}/void", headers=farm['h']).status_code == 400   # only once
    d = client.get('/api/dashboard', headers=farm['h']).json()
    assert d['sales_count'] == 0 and d['total_revenue'] == 0


def test_edit_sale_adjusts_stock(client, farm):
    sale = sell(client, farm, 30, rate=10).json()
    r = client.patch(f"/api/sales/{sale['sale_id']}", json={'quantity': 50, 'rate': 12}, headers=farm['h']).json()
    assert r['total'] == 600 and stock(client, farm) == 50
    client.patch(f"/api/sales/{sale['sale_id']}", json={'quantity': 10}, headers=farm['h'])
    assert stock(client, farm) == 90
    assert client.patch(f"/api/sales/{sale['sale_id']}", json={'quantity': 500}, headers=farm['h']).status_code == 400


def test_dashboard_units_category_and_farm_filter(client, farm):
    h = farm['h']
    client.patch('/api/users/me/settings', json={'primary_currency': 'INR'}, headers=h)  # seller is in INR
    lb = client.post('/api/produce', json={'farm_id': farm['farm']['farm_id'], 'name': 'Apples', 'category': 'Fruit',
                                           'quantity': 50, 'unit': 'lb'}, headers=h).json()
    sell(client, farm, 10, rate=5)
    client.post('/api/sales', json={'farm_id': farm['farm']['farm_id'], 'produce_id': lb['produce_id'],
                                    'seller_id': farm['seller']['seller_id'], 'quantity': 5, 'rate': 2}, headers=h)
    # Deleting produce keeps the sale's category (BUG-11)
    client.delete(f"/api/produce/{lb['produce_id']}", headers=h)
    d = client.get('/api/dashboard', headers=h).json()
    assert d['quantity_sold_by_unit'] == {'kg': 10, 'lb': 5}
    assert d['total_quantity_sold'] is None                         # no kg + lb sums (BUG-09)
    assert d['avg_rate_by_unit'] == {'kg': 5.0, 'lb': 2.0}
    assert set(d['sales_by_category']) == {'Vegetables', 'Fruit'}
    other = client.post('/api/farms', json={'name': 'Second'}, headers=h).json()
    assert client.get(f"/api/dashboard?farm_id={other['farm_id']}", headers=h).json()['sales_count'] == 0


def test_csv_export(client, farm):
    client.post('/api/sellers', json={'name': '=HYPERLINK("x")', 'currency': 'INR'}, headers=farm['h'])
    sell(client, farm, 5, rate=20)
    r = client.get('/api/export/sales.csv', headers=farm['h'])
    assert r.status_code == 200 and r.headers['content-type'].startswith('text/csv')
    lines = r.text.strip().splitlines()
    assert lines[0].startswith('sold_at,farm,produce_name') and 'Green Acres' in lines[1] and ',100.0,' in lines[1]
    assert client.get('/api/export/secrets.csv', headers=farm['h']).status_code == 422


def test_csv_formula_injection_neutralised():
    out = records._csv([{'a': '=cmd()', 'b': 'ok'}], ['a', 'b'])
    assert "'=cmd()" in out


def test_sales_pagination(client, farm):
    for _ in range(5):
        sell(client, farm, 1)
    page = client.get('/api/sales?limit=3', headers=farm['h']).json()
    assert len(page) == 3
    rest = client.get(f"/api/sales?limit=3&before={page[-1]['sold_at']}", headers=farm['h']).json()
    assert len(rest) == 2


def test_live_fx_rates_applied_and_cached(db, monkeypatch):
    class Resp:
        status_code = 200
        def json(self): return {'result': 'success', 'time_last_update_utc': 'today', 'rates': {'INR': 90.0, 'EUR': 0.9, 'XXX': 5}}

    class FakeClient:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): pass
        async def get(self, url): return Resp()
    monkeypatch.setattr(currency.httpx, 'AsyncClient', FakeClient)
    monkeypatch.setitem(currency.FX_RATES_PER_USD, 'INR', 83.0)
    loop = asyncio.new_event_loop()
    loop.run_until_complete(currency._refresh_fx())
    assert currency.FX_RATES_PER_USD['INR'] == 90.0 and 'XXX' not in currency.FX_RATES_PER_USD
    assert currency.convert_amount(90, 'INR', 'USD') == 1.0
    assert loop.run_until_complete(db.fx_rates.find_one({'_id': 'USD'}))['rates']['INR'] == 90.0
    currency.FX_RATES_PER_USD['INR'] = 83.0
    currency.FX_RATES_PER_USD['EUR'] = 0.92


def test_timestamps_are_utc_aware(client, farm):
    sale = sell(client, farm, 1).json()
    listed = client.get('/api/sales', headers=farm['h']).json()[0]
    assert listed['sold_at'].endswith('+00:00') or listed['sold_at'].endswith('Z')
    assert sale['sale_id'] == listed['sale_id']
