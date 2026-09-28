from farmhand import core


def test_client_ip_uses_trusted_proxy_entry():
    class R:
        def __init__(self, xff, host='10.0.0.1'):
            self.headers = {'x-forwarded-for': xff} if xff else {}
            self.client = type('C', (), {'host': host})()
    # One trusted hop: the proxy appended the real client IP as the last entry.
    assert core.client_ip(R('1.1.1.1')) == '1.1.1.1'
    # A spoofed left-most value is ignored.
    assert core.client_ip(R('6.6.6.6, 2.2.2.2')) == '2.2.2.2'
    assert core.client_ip(R('')) == '10.0.0.1'


def test_register_rate_limit_is_per_client_ip(client):
    for i in range(20):
        r = client.post('/api/auth/register', json={'email': f'a{i}@x.com', 'password': 'password123', 'name': 'A'},
                        headers={'X-Forwarded-For': '9.9.9.9'})
        assert r.status_code == 200, r.text
    r = client.post('/api/auth/register', json={'email': 'a99@x.com', 'password': 'password123', 'name': 'A'},
                    headers={'X-Forwarded-For': '9.9.9.9'})
    assert r.status_code == 429
    # A different user behind the same proxy is not affected.
    r = client.post('/api/auth/register', json={'email': 'b1@x.com', 'password': 'password123', 'name': 'B'},
                    headers={'X-Forwarded-For': '8.8.8.8'})
    assert r.status_code == 200


def test_login_lockout_per_email(client, make_user):
    make_user(email='lock@x.com')
    codes = [client.post('/api/auth/login', json={'email': 'lock@x.com', 'password': 'wrong'},
                         headers={'X-Forwarded-For': f'7.7.7.{i}'}).status_code for i in range(9)]
    assert codes[:8] == [401] * 8 and codes[8] == 429


def test_negative_values_rejected(client, farm):
    h, f = farm['h'], farm['farm']
    assert client.post('/api/produce', json={'farm_id': f['farm_id'], 'name': 'X', 'category': 'Y', 'quantity': -5},
                       headers=h).status_code == 422
    assert client.post('/api/investments', json={'farm_id': f['farm_id'], 'category': 'Seeds', 'amount': -1},
                       headers=h).status_code == 422


def test_other_users_data_is_invisible(client, farm, make_user):
    h2, _ = make_user()
    assert client.get('/api/farms', headers=h2).json() == []
    r = client.patch(f"/api/farms/{farm['farm']['farm_id']}", json={'name': 'Mine now'}, headers=h2)
    assert r.status_code == 404


def test_logout_revokes_token(client, make_user):
    h, _ = make_user()
    assert client.get('/api/me', headers=h).status_code == 200
    client.post('/api/auth/logout', headers=h)
    assert client.get('/api/me', headers=h).status_code == 401
